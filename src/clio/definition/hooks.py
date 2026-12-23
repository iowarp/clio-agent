"""``hooks``: functions of the script that CLIO calls as the agent works (:func:`clio.hook`).

A hook runs in the script, like the script's tools, and to the agent's loop it is a hook
like a plugin's. A subclass has its parent's hooks too, and its own run first; one with the
id of a parent's replaces it.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from clio.definition import declared
from clio.hooks import HookSpec

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"hooks": "functions of the script called as the agent works"}


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is a ``@hook`` function on an event that can reach a script."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.script_declarations import OWN_EVENTS  # noqa: PLC0415 - lazy

    where = f"{cls.__name__}.{name}"
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(f"{where} must be a list of @hook functions; got {value!r}")
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, HookSpec):
            raise AgentDefinitionError(
                f'{where} holds {entry!r}, which is not a hook: put @hook("<event>") above the '
                "function"
            )
        if entry.event in OWN_EVENTS:
            raise AgentDefinitionError(
                f"{where}: {entry.id!r} is a {entry.event!r} hook, and this script makes and ends "
                "the session itself. Do that work before run() or session(), or after it."
            )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", entry.id):
            raise AgentDefinitionError(
                f"{where}: {entry.id!r} is not an id for a hook. Use letters, digits, _ and -, "
                'at most 64: @hook("<event>", id=...)'
            )
        if entry.id in seen:
            raise AgentDefinitionError(f"{where} has two hooks with the id {entry.id!r}")
        seen.add(entry.id)
        try:
            re.compile(entry.tools)
        except re.error as exc:
            raise AgentDefinitionError(
                f"{where}: tools={entry.tools!r} of {entry.id!r} is not a regular expression: {exc}"
            ) from exc


def content(cls: type, plugin: ScriptPlugin) -> None:
    """Each hook as data; its function stays here."""

    for position, hook in enumerate(_hooks(cls).values()):
        fail_closed = hook.fail_closed
        # A tool_call hook may be there to refuse something, so it does not let a call
        # through unseen unless it says that it may.
        refuses = hook.event == "tool_call" if fail_closed is None else fail_closed
        row = {
            "id": hook.id,
            "event": hook.event,
            "tools": hook.tools,
            "before": list(hook.before),
            "after": list(hook.after),
            "fail_closed": bool(fail_closed),
            "offline": "refuse" if refuses else "skip",
        }
        # Hooks run in the order of their files' names.
        path = f"ai.iowarp.clio/hooks/{position:03d}-{hook.id}.json"
        plugin.add(path, json.dumps(row, indent=2))


def describe(cls: type) -> str:
    """For the banner."""

    count = len(_hooks(cls))
    return f"{count} hook{'s' if count != 1 else ''}" if count else ""


def _hooks(cls: type) -> dict[str, HookSpec]:
    """In the order they run: the nearest class's first, each as its list gives them."""

    found: dict[str, HookSpec] = {}
    for _klass, entries in reversed(declared(cls, "hooks")):
        for entry in entries:
            found.setdefault(entry.id, entry)
    return found
