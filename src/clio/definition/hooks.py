"""``hooks``: functions that CLIO calls as the agent works (:func:`clio.hook`).

A script's hook runs in the script, like the script's tools, and to the agent's loop it is a
hook like an installed plugin's. A subclass has its parent's hooks too, and its own run first;
one with the id of a parent's replaces it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from clio._rules import OWN_EVENTS
from clio.definition import BOTH, Owner, Sink, declared, owner_of, refuse
from clio.definition._lists import a_list, counted, function_at, wrong
from clio.hooks import HookSpec, On, Power

ATTRIBUTES = {"hooks": "functions called as the agent works (`@hook`)"}
APPLIES_TO = BOTH
HOLDS = (HookSpec,)

_CONTEXT = (Power.deny, Power.add)
#: What a hook that does not say ``may`` can do, by its point. The server's table of points
#: gives the same (``clio_agent.hooks._points.released_powers``).
RELEASED_POWERS: dict[On, tuple[Power, ...]] = {
    On.session_start: (Power.add,),
    On.session_fork: (Power.deny,),
    On.prompt_submit: _CONTEXT,
    On.prompt_expansion: _CONTEXT,
    On.turn_start: (Power.add,),
    On.before_model: (Power.deny,),
    On.tool_call: (Power.deny,),
    On.tool_result: (Power.change, Power.add),
    On.step_end: (Power.add,),
    On.tool_batch: (Power.add,),
    On.pre_compact: _CONTEXT,
    On.post_compact: (Power.add,),
    On.subagent_start: _CONTEXT,
    On.subagent_stop: _CONTEXT,
    On.stop: (Power.deny,),
    On.answer: (Power.note, Power.check, Power.revise),
}


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``@hook`` function on an event that can reach a script."""

    where = f"{owner.__name__}.{name}"
    seen: set[str] = set()
    for entry in a_list(owner, name, value, "@hook functions"):
        if not isinstance(entry, HookSpec):
            advice = "which is not a hook: put @hook(On.tool_call) above the function"
            raise wrong(owner, name, entry, advice)
        if owner_of(owner) is Owner.agent and entry.event in OWN_EVENTS:
            raise refuse(
                owner,
                f"{where}: {entry.id!r} is a {entry.event.value!r} hook, and this script makes "
                "and ends the session itself. Do that work before run() or session(), or after it.",
            )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", entry.id):
            raise refuse(
                owner,
                f"{where}: {entry.id!r} is not an id for a hook. Use letters, digits, _ and -, "
                "at most 64: @hook(On.tool_call, id=...)",
            )
        if entry.id in seen:
            raise refuse(owner, f"{where} has two hooks with the id {entry.id!r}")
        seen.add(entry.id)
        try:
            re.compile(entry.tools)
        except re.error as exc:
            raise refuse(
                owner,
                f"{where}: tools={entry.tools!r} of {entry.id!r} is not a regular expression: "
                f"{exc}",
            ) from exc


def content(owner: type, sink: Sink) -> None:
    """Each hook as data; its function stays here."""

    for position, hook in enumerate(_hooks(owner).values()):
        # With no script to ask, a hook that fails closed refuses; any other is skipped,
        # and the skip is recorded with the same reason.
        fail_closed = bool(hook.fail_closed)
        row = {
            "id": hook.id,
            "event": hook.event,
            "tools": hook.tools,
            "before": list(hook.before),
            "after": list(hook.after),
            "fail_closed": fail_closed,
            "offline": "refuse" if fail_closed else "skip",
        }
        # What a hook says beyond that is sent when it says it, never dropped here.
        said = {
            "title": hook.title,
            "may": None if hook.may is None else [power.value for power in hook.may],
            "timeout_s": hook.timeout,
            "purposes": list(hook.purposes),
            "shows": hook.shows.value if hook.shows is not None else None,
        }
        row |= {key: value for key, value in said.items() if value not in (None, "", [])}
        if hook.may == ():
            row["may"] = []
        # Hooks run in the order of their files' names.
        path = f"ai.iowarp.clio/hooks/{position:03d}-{hook.id}.json"
        sink.add(path, json.dumps(row, indent=2))


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each hook in the order they run: where, what it may do, and what it is held to."""

    parts = []
    for hook in _hooks(owner).values():
        tools, pattern = _tools(hook.tools)
        said = hook.may is not None
        powers = hook.may if hook.may is not None else RELEASED_POWERS.get(hook.event, ())
        parts.append(
            {
                "kind": "hook",
                "name": hook.id,
                "title": hook.title,
                "description": hook.description,
                "point": hook.event.value,
                "powers": [power.value for power in powers],
                "declares_powers": said,
                "tools": tools,
                "tool_pattern": pattern,
                "purposes": list(hook.purposes),
                "shows": hook.shows.value if hook.shows is not None else None,
                "fail_closed": bool(hook.fail_closed),
                "timeout_s": hook.timeout,
                "before": list(hook.before),
                "after": list(hook.after),
                **function_at(owner, hook.function),
            }
        )
    return {"parts": parts}


def _tools(pattern: str) -> tuple[list[str], str]:
    """The tools a hook names, or else the regular expression its author wrote: a list of
    tools is kept as the expression that matches exactly them (:mod:`clio.hooks.spec`)."""

    if pattern.startswith("(?:") and pattern.endswith(")"):
        names = [re.sub(r"\\(.)", r"\1", piece) for piece in pattern[3:-1].split("|")]
        if "(?:" + "|".join(map(re.escape, names)) + ")" == pattern:
            return names, ""
    return [], pattern


def describe(owner: type) -> str:
    """For the banner."""

    return counted(_hooks(owner), "hook")


def _hooks(owner: type) -> dict[str, HookSpec]:
    """In the order they run: the nearest class's first, each as its list gives them."""

    found: dict[str, HookSpec] = {}
    for _klass, entries in reversed(declared(owner, "hooks")):
        for entry in entries:
            found.setdefault(entry.id, entry)
    return found
