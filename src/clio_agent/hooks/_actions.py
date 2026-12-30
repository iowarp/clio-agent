"""What a hook returned, read into actions; actions as JSON; and how several come together.

How they come together is data here (:data:`PASSES`, :data:`MERGES`). The chain that runs the
hooks applies it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import fields as fields_of
from dataclasses import replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from pydantic import TypeAdapter, ValidationError

from clio.hooks.actions import (
    ACTIONS,
    Action,
    Add,
    Allow,
    Ask,
    Change,
    Check,
    Defer,
    Deny,
    Note,
    Revise,
    Route,
    StandIn,
)
from clio.hooks.events import AfterModelEvent, BeforeModelEvent, HookEvent
from clio.hooks.view import ModelView, ToolCallPart, ViewError
from clio.hooks.words import ChangeField, Power, Unattended
from clio_agent.hooks._events import WireError, adapter
from clio_agent.hooks._points import ReleasedForm, point_of
from clio_agent.hooks._view import changes_from_json, changes_to_json, with_messages


class Pass(StrEnum):
    """When a hook runs, of the two passes over a point."""

    #: First, in order; each hook gets what the one before it left.
    shape = "shape"
    #: Then, on the final event. An administrator's hooks come last, and always run.
    judge = "judge"


#: The pass of the hooks that may do this. A hook in the first pass does not run in the second.
PASSES: Mapping[Power, Pass] = MappingProxyType(
    {
        power: Pass.shape
        if power in {Power.change, Power.answer, Power.route, Power.again}
        else Pass.judge
        for power in Power
    }
)


class Merge(StrEnum):
    """What several hooks doing the same come to."""

    #: Each works on what the one before it left.
    chained = "chained"
    #: The first one ends its pass.
    ends_pass = "ends_pass"
    #: The last one counts. The trace names the ones it took the place of.
    last_wins = "last_wins"
    #: All of them count, in order.
    collected = "collected"
    #: All of them come to one, with their texts together.
    joined = "joined"


#: How the same power of several hooks comes together. An administrator's refusal counts even
#: when another hook answered: :data:`PASSES` has every judge run after the first pass.
MERGES: Mapping[Power, Merge] = MappingProxyType(
    {
        Power.change: Merge.chained,
        Power.answer: Merge.ends_pass,
        Power.route: Merge.last_wins,
        Power.again: Merge.joined,
        Power.deny: Merge.ends_pass,
        #: The person gets one card with every question on it.
        Power.ask: Merge.joined,
        Power.add: Merge.collected,
        Power.note: Merge.collected,
        Power.check: Merge.collected,
        Power.revise: Merge.last_wins,
        Power.compact: Merge.joined,
        Power.finish: Merge.joined,
        Power.follow_up: Merge.collected,
    }
)

#: When one step got both, the first of these counts.
STRONGER: tuple[Power, ...] = (Power.finish, Power.compact, Power.add)


class NotAnAction(ValueError):
    """A hook returned something that is not an action (``hook_result_invalid``)."""


def pass_of(may: Iterable[Power]) -> Pass:
    """The pass a hook with these powers runs in."""

    return Pass.shape if any(PASSES[power] is Pass.shape for power in may) else Pass.judge


def read_returned(event: HookEvent, returned: Any) -> tuple[Action, ...]:
    """The actions in what a hook returned: nothing, one, a list of them, or a released form.

    Whether the point takes them, and whether ``may`` lists them, is not looked at here.

    Raises:
        NotAnAction: It is none of these.
        ViewError: A released ``request_patch`` holds messages that cannot be a request.
    """

    if returned is None:
        return ()
    if isinstance(returned, Action):
        return (_at_point(event, returned),)
    if isinstance(returned, Mapping):
        return _read_released(event, returned)
    if isinstance(returned, list | tuple):
        return tuple(action for item in returned for action in read_returned(event, item))
    raise NotAnAction(f"a hook returned {type(returned).__name__}, which is not an action")


def _at_point(event: HookEvent, action: Action) -> Action:
    """``action``, or what ``hook.deny`` and ``hook.replace`` always meant at this point.

    A refusal of a result that already stands is an objection to it, and a replacement for the
    final answer is a revision of it.
    """

    released = point_of(event.event).released
    if isinstance(action, Deny) and released.get(ReleasedForm.deny) is Add:
        return Add(action.reason, objection=True)
    if (
        isinstance(action, Change)
        and set(action.fields) == {ChangeField.result}
        and released.get(ReleasedForm.output) is Revise
    ):
        return Revise(_as_text(action.fields[ChangeField.result]), action.reason)
    return action


def _as_text(output: Any) -> str:
    return output if isinstance(output, str) else json.dumps(output, default=str)


#: The keys a released mapping may have, with the names ``hooks.json`` commands use.
_CONTEXT = ("additional_context", "additionalContext")
_OUTPUT = ("answer", "output", "updatedToolOutput", "updatedAnswer")
_DECISIONS = frozenset({"allow", "deny", "ask", "defer", "modify", "synthesize"})
#: Keys that say something with one decision only.
_NEEDS = {
    "input": "modify",
    "model_override": "modify",
    "request_patch": "modify",
    "result": "synthesize",
    "llm_response": "synthesize",
}


def _read_released(event: HookEvent, raw: Mapping[str, Any]) -> tuple[Action, ...]:
    """A released mapping as actions.

    The table of points says which form means what where (``HookPoint.released``). A form it
    does not have at this point keeps its plain meaning, and the chain refuses it by name.
    """

    row = point_of(event.event)
    decision = str(raw.get("decision") or "allow").lower()
    if decision not in _DECISIONS:
        raise NotAnAction(f"a hook returned the unknown decision {decision!r}")
    rewrites = isinstance(event, AfterModelEvent) and raw.get("llm_response") is not None
    if rewrites and decision != "deny":  # a reply is rewritten whatever the decision is
        decision = "allow"
    _check_keys(raw, decision, rewrites=rewrites)
    reason = str(raw.get("reason") or "")
    context = "\n".join(str(raw[key]) for key in _CONTEXT if raw.get(key))
    found: list[Action] = []
    if decision == "deny":
        if row.released.get(ReleasedForm.deny) is Add:
            found.append(Add(reason or "denied by hook", objection=True))
        else:
            if row.released.get(ReleasedForm.context) is None:  # said with the refusal, as before
                reason, context = "\n\n".join(filter(None, (reason, context))), ""
            found.append(Deny(reason or "denied by hook"))
    elif decision == "ask":
        question = reason or "A hook asks whether this may go on. Continue?"
        said = str(raw.get("unattended") or Unattended.allow)
        if said not in set(Unattended):
            raise NotAnAction(f"a hook returned unattended={said!r}: {', '.join(Unattended)}")
        found.append(Ask(question, always=bool(raw.get("always")), unattended=Unattended(said)))
    elif decision == "defer":
        found.append(Defer(reason))
    elif decision == "modify":
        found += _modified(event, raw)
    elif decision == "synthesize":
        found.append(_synthesized(raw))
    elif rewrites:
        found.append(Change({ChangeField.text: _reply_text(raw["llm_response"])}))
    if output := next((raw[key] for key in _OUTPUT if raw.get(key)), None):
        if row.released.get(ReleasedForm.output) is Revise:
            found.append(Revise(_as_text(output), reason))
        else:
            found.append(Change({ChangeField.result: output}, reason=reason))
    if context:
        found.append(Add(context))
    if raw.get("note"):
        found.append(Note(str(raw["note"])))
    check = raw.get("check")
    if isinstance(check, Mapping):
        found.append(Check(bool(check.get("passed")), str(check.get("text") or "")))
    return tuple(found) or (Allow(),)


def _check_keys(raw: Mapping[str, Any], decision: str, *, rewrites: bool) -> None:
    for key, needed in _NEEDS.items():
        if raw.get(key) is None or decision == needed or (key == "llm_response" and rewrites):
            continue
        raise NotAnAction(f"a hook returned {key} with {decision!r}; it goes with {needed!r}")


def _modified(event: HookEvent, raw: Mapping[str, Any]) -> list[Action]:
    found: list[Action] = []
    changed: dict[ChangeField, Any] = {}
    if isinstance(raw.get("input"), Mapping):
        changed[ChangeField.arguments] = dict(raw["input"])
    if raw.get("model_override"):
        found.append(Route(str(raw["model_override"])))
    patch = raw.get("request_patch")
    if isinstance(patch, Mapping):
        if isinstance(patch.get("params"), Mapping):
            changed[ChangeField.params] = dict(patch["params"])
        if patch.get("messages") is not None:
            if not isinstance(event, BeforeModelEvent):
                raise NotAnAction("request_patch is for a request to a model")
            changed[ChangeField.view] = with_messages(event.view, patch["messages"])
    if changed:
        found.append(Change(changed))
    if not found:
        raise NotAnAction("a hook returned modify without what to change: input or request_patch")
    return found


def _synthesized(raw: Mapping[str, Any]) -> Action:
    if raw.get("llm_response") is not None:
        return StandIn(_reply_text(raw["llm_response"]))
    if "result" not in raw:
        raise NotAnAction("a hook returned synthesize without a result or an llm_response")
    return StandIn(raw["result"])


def _reply_text(value: Any) -> str:
    """The text of a released ``llm_response``: text, one output, or a list of them."""

    first = value[0] if isinstance(value, list | tuple) and value else value
    if isinstance(first, Mapping):
        return str(first.get("text") or first.get("content") or "")
    return "" if first is None else str(first)


def changed(event: HookEvent, change: Change) -> HookEvent:
    """``event`` with ``change`` made: what the next hook of the chain gets.

    The parameters of a request are added to those it has; every other field takes the place
    of the old one.

    Raises:
        ValueError: The point does not take one of the fields, or not this value
            (``hook_change_invalid``).
    """

    row = point_of(event.event)
    new: dict[str, Any] = {}
    for name, value in change.fields.items():
        attribute = row.changes.get(name)
        if attribute is None:
            raise ValueError(f"{row.point} cannot change {name}")
        new[attribute] = _checked(event, name, value)
    return replace(event, **new)


_WANTED: Mapping[ChangeField, tuple[type[Any], str]] = {
    ChangeField.arguments: (Mapping, "a mapping"),
    ChangeField.params: (Mapping, "a mapping"),
    ChangeField.text: (str, "text"),
    ChangeField.task: (str, "text"),
    ChangeField.focus: (str, "text"),
    ChangeField.summary: (str, "text"),
    ChangeField.failed: (bool, "True or False"),
    ChangeField.view: (ModelView, "a view made from ev.view"),
    ChangeField.tools: (tuple, "a list of names"),
    ChangeField.calls: (tuple, "a list of call ids"),
    ChangeField.keep: (tuple, "a list of record ids"),
}


def _checked(event: HookEvent, name: ChangeField, value: Any) -> Any:
    wanted = _WANTED.get(name)
    if wanted is not None and not isinstance(value, wanted[0]):
        raise ValueError(f"{name} must be {wanted[1]}, not {type(value).__name__}")
    if name is ChangeField.view and isinstance(event, BeforeModelEvent):
        value.changes_since(event.view)
    elif name is ChangeField.params and isinstance(event, BeforeModelEvent):
        return {**event.params, **value}
    elif name is ChangeField.calls and isinstance(event, AfterModelEvent):
        return _kept(event.calls, value)
    elif name is ChangeField.tools and (more := set(value) - set(getattr(event, "tools", ()))):
        raise ValueError(f"the turn has no tool {', '.join(sorted(more))}, so it cannot keep it")
    return value


def _kept(calls: tuple[ToolCallPart, ...], ids: tuple[str, ...]) -> tuple[ToolCallPart, ...]:
    if unknown := set(ids) - {call.call_id for call in calls}:
        raise ValueError(f"the reply has no call {', '.join(sorted(unknown))}")
    return tuple(call for call in calls if call.call_id in ids)


# --------------------------------------------------------------------------- #
# JSON
# --------------------------------------------------------------------------- #

_DATA: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])
_WORDS = {action: word for word, action in ACTIONS.items()}


def actions_to_json(event: HookEvent, actions: Iterable[Action]) -> list[dict[str, Any]]:
    """Actions as JSON data. A view is its operations since the view of ``event``.

    Raises:
        ViewError: A view was not made from the one the hook was given.
    """

    return [_action_to_json(event, action) for action in actions]


def _action_to_json(event: HookEvent, action: Action) -> dict[str, Any]:
    if isinstance(action, Change):
        given: dict[str, Any] = {str(key): value for key, value in action.fields.items()}
        view = given.pop("view", None)
        data = _DATA.dump_python(given, mode="json", fallback=str)
        if view is not None:
            if not isinstance(view, ModelView) or not isinstance(event, BeforeModelEvent):
                raise ViewError("view must be made from ev.view of a before_model hook")
            data["view"] = changes_to_json(view.changes_since(event.view))
        why = {"reason": action.reason} if action.reason else {}
        return {"action": _WORDS[Change], "fields": data, **why}
    data = adapter(type(action)).dump_python(action, mode="json", fallback=str)
    return {"action": _WORDS[type(action)], **data}


def actions_from_json(event: HookEvent, data: Any) -> tuple[Action, ...]:
    """The actions :func:`actions_to_json` wrote about the same ``event``.

    Raises:
        WireError: They are not actions.
        ViewError: The operations of a view do not fit the view of ``event``.
    """

    if not isinstance(data, list):
        raise WireError("the actions of a hook are a list")
    return tuple(_action_from_json(event, row) for row in data)


def _action_from_json(event: HookEvent, row: Any) -> Action:
    kind = ACTIONS.get(str(row.get("action"))) if isinstance(row, Mapping) else None
    if kind is None:
        raise WireError(f"this is not an action of a hook: {row!r}")
    values = {field.name: row[field.name] for field in fields_of(kind) if field.name in row}
    if kind is not Change:
        try:
            return adapter(kind).validate_python(values)
        except ValidationError as exc:
            raise WireError(f"this is not an action of a hook: {exc}") from exc
    try:
        given = {ChangeField(key): value for key, value in dict(values["fields"]).items()}
    except (KeyError, TypeError, ValueError) as exc:
        raise WireError(f"this is not a change of a hook: {exc}") from exc
    for name in (ChangeField.tools, ChangeField.calls, ChangeField.keep):
        if name in given:
            given[name] = tuple(given[name])
    if ChangeField.view in given:
        if not isinstance(event, BeforeModelEvent):
            raise WireError("a view belongs to a request to a model")
        given[ChangeField.view] = event.view.apply(changes_from_json(given[ChangeField.view]))
    return Change(given, reason=str(values.get("reason") or ""))


__all__ = [
    "MERGES",
    "PASSES",
    "STRONGER",
    "Merge",
    "NotAnAction",
    "Pass",
    "actions_from_json",
    "actions_to_json",
    "changed",
    "pass_of",
    "read_returned",
]
