"""Hooks contributed by a session's resolved plugins.

A plugin ships hooks as SDK ``@hook`` functions (``ai.iowarp.clio/hooks/*.py``)
or, when imported from a Claude Code plugin, as ``hooks/hooks.json`` commands. A script's
own hooks run in the script (:mod:`clio_agent.gact.hooks.script_hooks`).
Resolution orders them child to parent and by ``before``/``after``; the
dispatcher runs a session's plugin hooks in that order, ahead of the
user/project/managed ``hooks.json`` entries. Plugin hooks were trusted with
their plugin (the marketplace trust step), so they carry ``trust="trusted"``.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from clio_agent.gact.hooks.adapters import HookAdapter
from clio_agent.gact.hooks.config import HookEntry, HookMatch, HookRun, _compile_anchored
from clio_agent.gact.hooks.events import ANSWER
from clio_agent.gact.hooks.wire import HookDecision, HookEnvelope, HookInfraError
from clio_agent.runtime import trace

_CACHE: dict[str, list[HookEntry]] = {}
_LOCK = threading.Lock()


def _entry(row: dict[str, Any]) -> HookEntry:
    tools = str(row.get("tools") or "")
    if row["kind"] == "script":
        run = HookRun(type="script", command=str(row["offline"]))
    elif row["kind"] == "python":
        run = HookRun(
            type="python", command=str(row["root"]), args=(str(row["module"]), str(row["attr"]))
        )
    else:
        dialect = "claude-code" if row.get("dialect") == "claude-code" else "command"
        run = HookRun(type=dialect, command=str(row["command"]), args=tuple(row.get("args") or ()))
    return HookEntry(
        id=str(row["id"]),
        on=frozenset({str(row["event"])}),
        match=HookMatch(tool=_compile_anchored(tools, hook_id=str(row["id"])) if tools else None),
        run=run,
        timeout_ms=int(row.get("timeout_ms") or 30000),
        fail_closed=bool(row.get("fail_closed")),
        source=str(row.get("root") or ""),
        scope=f"plugin:{row.get('plugin', '')}",
        trust="trusted",
    )


def plugin_hook_entries(session_id: str) -> list[HookEntry]:
    """The ordered hook entries of ``session_id``'s pinned resolution."""

    if not session_id:
        return []
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    # The dispatcher is process-wide; a session's plugins are the active app's.
    app = _ctx.active_app()
    if app is None or getattr(getattr(app, "state", None), "plugin_service", None) is None:
        return []
    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable as exc:
        trace.event(
            "HOOKS",
            "plugin_hooks_unavailable reason=%s session=%s agent=%s",
            exc.reason,
            session_id,
            exc.ref,
        )
        return []
    with _LOCK:
        cached = _CACHE.get(resolution.digest)
    if cached is not None:
        return cached
    entries = [_entry(row) for row in resolution.hooks]
    with _LOCK:
        _CACHE[resolution.digest] = entries
    return entries


def hook_event(envelope: HookEnvelope) -> dict[str, Any]:
    """The fields of the :class:`clio.HookEvent` an SDK hook gets for ``envelope``."""

    payload = envelope.payload
    if envelope.model_request is not None:
        payload = {**(payload or {}), "request": envelope.model_request.to_json()}
    return {
        "event": envelope.hook_event_name,
        "session_id": envelope.session_id,
        "turn_id": envelope.turn_id,
        "cwd": envelope.cwd,
        "tool_name": envelope.tool_name,
        "tool_input": envelope.tool_input,
        "prompt": envelope.prompt,
        "payload": payload,
        "answer": (payload or {}).get("answer") if envelope.hook_event_name == ANSWER else None,
    }


def decision_from(result: Any, hook_id: str) -> HookDecision:
    """What an SDK hook's return value decides.

    Raises:
        HookInfraError: It is not something a hook may return.
    """

    if result is None:
        return HookDecision(decision="allow", hook_id=hook_id)
    if isinstance(result, HookDecision):
        return result
    if not isinstance(result, dict):
        raise HookInfraError(
            "hook_crashed", f"hook {hook_id!r} returned {type(result).__name__}", hook_id=hook_id
        )
    decision = str(result.get("decision") or "allow")
    if decision not in ("allow", "deny"):
        raise HookInfraError(
            "hook_crashed",
            f"hook {hook_id!r} returned unknown decision {decision!r}",
            hook_id=hook_id,
        )
    check = result.get("check")
    output = result.get("answer") or result.get("output") or ""
    return HookDecision(
        decision=decision,  # type: ignore[arg-type]
        reason=str(result.get("reason") or ""),
        additional_context=str(result.get("additional_context") or ""),
        hook_id=hook_id,
        note=str(result.get("note") or ""),
        check=check if isinstance(check, dict) else None,
        updated_output=output if isinstance(output, str) else json.dumps(output, default=str),
    )


class PythonHookAdapter(HookAdapter):
    """Run an SDK ``@hook`` function in process.

    The function receives a :class:`clio.HookEvent`. It returns
    ``None`` to allow, or a mapping with ``decision``, ``reason`` and
    ``additional_context`` (an ``answer`` hook adds ``note``, ``check`` and
    ``answer``, a ``tool_result`` hook ``output``); raising :class:`PermissionError` denies with its message. Any
    other exception is a typed hook infrastructure failure.
    """

    def invoke(
        self,
        entry: HookEntry,
        envelope: HookEnvelope,
        *,
        cancel_event: "threading.Event | None" = None,
    ) -> HookDecision:
        del cancel_event
        from clio.hooks import HookEvent, HookSpec  # noqa: PLC0415
        from clio_agent.plugins.loader import load_attribute  # noqa: PLC0415

        module, attr = entry.run.args
        try:
            spec = load_attribute(entry.run.command, module, attr)
        except Exception as exc:  # noqa: BLE001 - typed infra failure
            raise HookInfraError(
                "hook_crashed", f"hook {entry.id!r} could not load: {exc}", hook_id=entry.id
            ) from exc
        function = spec.function if isinstance(spec, HookSpec) else spec
        event = HookEvent(**hook_event(envelope))
        try:
            result = function(event)
        except PermissionError as exc:
            return HookDecision(
                decision="deny", reason=str(exc) or "denied by hook", hook_id=entry.id
            )
        except Exception as exc:  # noqa: BLE001 - typed infra failure, never a user rejection
            raise HookInfraError(
                "hook_crashed",
                f"hook {entry.id!r} raised {type(exc).__name__}: {exc}",
                hook_id=entry.id,
            ) from exc
        return decision_from(result, entry.id)
