"""Which model answers a request: the one it was made for, or the one a hook sends it to.

A hook names a model (``provider/model``) or a role of its own plugin. Either is looked up as a
subagent's model is: among the accounts the person connected, within the policy, and asking
before it spends on another account. A model that cannot be used is a typed record
(``hook_route_unavailable``), the person is told, and the request's own model answers.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from clio.hooks.actions import Route
from clio.model import Requires
from clio_agent.hooks import HookFailure
from clio_agent.hooks._outcome import Taken
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.lm.model_said import name_of, notice, where


@dataclass(frozen=True)
class Routed:
    """A model a request is sent to, and its name as ``provider/model``."""

    lm: Any
    ref: str


@dataclass
class Shared:
    """What the views of one model have in common, for as long as a turn has them."""

    routes: dict[tuple[str, str], Routed | str] = field(default_factory=dict)
    #: The model of the request before, as ``provider/model``.
    previous: str = ""


class RouteRefused(Exception):
    """The model a hook chose cannot be used. The message says why."""


def model_ref(lm: Any) -> str:
    """``provider/model`` of ``lm``, as a plugin writes it for ``hook.route``."""

    from clio_agent.gact.fleet.fast_model import caller_account  # noqa: PLC0415

    config = getattr(lm, "_clio_provider_config", None)
    if config is None:
        return str(getattr(lm, "model", "") or "")
    return _qualified(caller_account(lm), str(getattr(config, "model", "") or ""))


def _qualified(account: str, model: str) -> str:
    from clio_agent.gact.fleet.selection import qualify_model_ref  # noqa: PLC0415

    return qualify_model_ref(account, model)


def route_of(lm: Any, taken: Taken) -> Routed | None:
    """The model ``taken`` sends a request of ``lm`` to; ``None`` when it cannot be used.

    A model or a role is looked up once a turn: a person who said no is not asked again.
    """

    assert isinstance(taken.action, Route)
    name = taken.action.model
    if name == model_ref(lm):
        return Routed(lm, name)
    shared = getattr(lm, "_clio_shared", None) or Shared()
    key = (taken.plugin, name)
    found = shared.routes.get(key)
    if found is None:
        try:
            found = _find(name, taken.plugin, lm, where()["session_id"])
        except RouteRefused as refused:
            found = str(refused)
        shared.routes[key] = found
    if isinstance(found, Routed):
        return found
    record_hook_reason(
        HookFailure.hook_route_unavailable, hook_id=taken.hook, model=name, error=found
    )
    notice(
        HookFailure.hook_route_unavailable,
        f"{name_of(taken)} chose {name}, which cannot be used ({found}). {model_ref(lm)} answers.",
        once=f"{taken.hook}:{name}",
    )
    return None


def previous_model() -> str:
    """The model of the conversation's last reply, from its last message."""

    from clio_agent.gact import context  # noqa: PLC0415

    ledger = getattr(getattr(context.active_app(), "state", None), "messages", None)
    rows = ledger.get(context.active_session_id(), []) if ledger is not None else ()
    for row in reversed(rows or ()):
        if getattr(row, "role", "") != "assistant":
            continue
        runtime = (getattr(row, "metadata", None) or {}).get("agent_runtime") or {}
        model = runtime.get("model") or {}
        if model.get("model_id"):
            return f"{model.get('provider_id')}/{model['model_id']}"
    return ""


#: Under this key an entry of the turn's ledger has the model that answered the agent.
_ANSWERED = "clio_answered_by"


def note_answered(reply: Any, target: Any) -> None:
    """Keep on the call's entry of the turn's ledger which model it was."""

    from clio_agent.runtime.turn_lm_ledger import ledger_calls  # noqa: PLC0415

    entry = next(
        (
            e
            for e in reversed(ledger_calls())
            if reply is e.get("outputs") or reply is e["response"]
        ),
        None,
    )
    config = getattr(target, "_clio_provider_config", None)
    if entry is not None and config is not None:
        account, _, model = model_ref(target).partition("/")
        entry[_ANSWERED] = {"provider_id": account, "model_id": model}


def answered_runtime(runtime: Mapping[str, Any], start: int = 0) -> dict[str, Any]:
    """The ``agent_runtime`` of a turn with the model that answered it.

    ``start`` is how many calls the turn's ledger held when it began. Without a hook on a
    model point nothing is noted and ``runtime`` stays as it is.
    """

    from clio_agent.runtime.turn_lm_ledger import ledger_calls  # noqa: PLC0415

    noted = [entry[_ANSWERED] for entry in ledger_calls()[start:] if _ANSWERED in entry]
    model = dict(runtime.get("model") or {})
    if not noted or all(model.get(key) == value for key, value in noted[-1].items()):
        return dict(runtime)
    by_hook = {"provider_source": "hook", "model_source": "hook", "fallback_to_global": False}
    return {**runtime, "model": {**model, **noted[-1], **by_hook}}


def _find(name: str, plugin: str, lm: Any, session_id: str) -> Routed:
    """The model of a name or of a role of ``plugin``, ready to be asked.

    Raises:
        RouteRefused: The person cannot use it, or said no to what it costs.
    """

    from clio_agent.config import create_lm  # noqa: PLC0415
    from clio_agent.gact.context import active_app  # noqa: PLC0415
    from clio_agent.gact.fleet.child_model import (  # noqa: PLC0415
        caller_model,
        fleet_entries,
        warm_model_catalog,
    )
    from clio_agent.gact.fleet.guard import guard_spending  # noqa: PLC0415
    from clio_agent.gact.fleet.selection import choose_model  # noqa: PLC0415
    from clio_agent.gact.fleet_settings import route_config  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415
    from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

    app = active_app()
    session = app.state.sessions.get(session_id) if app is not None and session_id else None
    if app is None or session is None:
        raise RouteRefused("a request is sent to another model only inside a conversation")
    role, prefers, setting = _role(app, session_id, plugin, name)
    try:
        loop = app.state.conversations._loop
        if loop is not None and not isinstance(getattr(app.state, "provider_catalog", None), dict):
            asyncio.run_coroutine_threadsafe(warm_model_catalog(app), loop).result()
        choice = choose_model(
            fleet_entries(app, needed=True),
            explicit="" if role else name,
            prefers_chain=prefers,
            requires=Requires(),
            attribution={},
            inherited=caller_model(app, session),
            setting=setting,
            session_id=session_id,
            app=app,
        )
        account, model = choice.ran.get("provider_id", ""), choice.ran.get("model_id", "")
        if not account or not model:
            raise RouteRefused("no model is set for this conversation")
        ref = _qualified(account, model)
        if ref == model_ref(lm):
            return Routed(lm, ref)
        refused = run_in_new_loop(guard_spending(app, session_id, choice.to_dict()))
        if refused is not None:
            raise RouteRefused(str(refused["error"]))
        return Routed(create_lm(route_config(account, model)), ref)
    except (RouteRefused, _TurnCancelled):
        raise
    except Exception as exc:  # any fault of finding or making it: the request's own answers
        raise RouteRefused(str(exc) or type(exc).__name__) from exc


def _role(
    app: Any, session_id: str, plugin: str, name: str
) -> tuple[bool, list[dict[str, Any]], dict[str, str] | None]:
    """Whether ``name`` is a role of ``plugin``, what it suggests, and what the person chose."""

    if not plugin:
        return False, [], None
    from clio_agent.plugin_host._declared import installed  # noqa: PLC0415
    from clio_agent.plugin_host.settings import role_model  # noqa: PLC0415
    from clio_agent.plugins.declaration import RolePart  # noqa: PLC0415

    own = installed(app, session_id, plugin)
    parts = own.declaration.of(RolePart) if own is not None else ()
    part = next((part for part in parts if part.name == name), None)
    if part is None:
        return False, [], None
    prefers = [{**part.prefers, "source": plugin}] if part.prefers else []
    return True, prefers, role_model(plugin, name)


# --------------------------------------------------------------------------- #
# the same request for another model
# --------------------------------------------------------------------------- #


def for_target(request: Any, source: Any, target: Any) -> Any:
    """The typed ``request`` of ``source`` as ``target`` takes it.

    The settings that are the source model's own give way to the target's; one that the request
    states for itself stays. Pictures go where the target's API takes them, and the proofs of
    another provider's thoughts, which only that provider reads, are left out.
    """

    from clio_agent.gact.agents.clio_react import _with_cache_key  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react_media import request_messages  # noqa: PLC0415
    from clio_agent.gact.fleet.fast_model import caller_account  # noqa: PLC0415
    from clio_agent.lm.append_only_wire import head_of, with_head  # noqa: PLC0415
    from clio_agent.lm.request_builder import sendable_lm_kwargs  # noqa: PLC0415
    from clio_agent.lm.request_config import config_from_lm_kwargs  # noqa: PLC0415

    own = config_from_lm_kwargs(sendable_lm_kwargs(source))
    config = config_from_lm_kwargs(sendable_lm_kwargs(target))
    stated = {
        item.name: getattr(request.config, item.name)
        for item in dataclasses.fields(request.config)
        if item.name not in ("cache", "extensions")
        and getattr(request.config, item.name) != getattr(own, item.name)
    }
    head = head_of(request.config) if getattr(target, "_clio_append_only", False) else None
    messages = list(request.messages)
    if caller_account(source) != caller_account(target):
        messages = [without_thoughts(message) for message in messages]
    placement = str(getattr(target, "_clio_tool_result_media", "native"))
    return dataclasses.replace(
        request,
        model=target.model,
        messages=tuple(request_messages(messages, target, placement)),
        config=with_head(_with_cache_key(dataclasses.replace(config, **stated), target), head),
    )


def without_thoughts(message: Any) -> Any:
    """``message`` without what the model thought, when it says or does anything besides."""

    kept = tuple(part for part in message.parts if part.type != "thinking")
    if not kept or len(kept) == len(message.parts):
        return message
    return dataclasses.replace(message, parts=kept, continuation=())


__all__ = [
    "Routed",
    "Shared",
    "answered_runtime",
    "for_target",
    "model_ref",
    "note_answered",
    "previous_model",
    "route_of",
    "without_thoughts",
]
