"""``subagents``: subagents the script defines (:class:`clio.subagent.Subagent`).

The agent starts one with the delegation tools it already has. A subclass has its parent's
subagents too; one with the id of a parent's replaces it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from clio.definition import declared
from clio.subagent import PromptFile, Subagent
from clio.versions import VersionRangeError, valid_plugin_id

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"subagents": "subagents the script defines"}


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is a ``Subagent`` that the server can use, and no two share an id."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

    where = f"{cls.__name__}.{name}"
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(f"{where} must be a list of Subagent; got {value!r}")
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, Subagent):
            raise AgentDefinitionError(f"{where} holds {entry!r}, which is not a Subagent")
        if problem := _problem(entry):
            raise AgentDefinitionError(f"{where}: subagent {entry.id!r} {problem}")
        if entry.id in seen:
            raise AgentDefinitionError(f"{where} has two subagents with the id {entry.id!r}")
        seen.add(entry.id)


def content(cls: type, plugin: ScriptPlugin) -> None:
    """Each subagent as data, which the server reads without running anything."""

    for subagent in _subagents(cls).values():
        plugin.add(
            f"ai.iowarp.clio/subagents/{subagent.id}.json",
            json.dumps(subagent.describe(), indent=2, sort_keys=True),
        )


def describe(cls: type) -> str:
    """For the banner."""

    count = len(_subagents(cls))
    return f"{count} subagent{'s' if count != 1 else ''}" if count else ""


def _subagents(cls: type) -> dict[str, Subagent]:
    found: dict[str, Subagent] = {}
    for _klass, entries in declared(cls, "subagents"):
        found |= {entry.id: entry for entry in entries}
    return found


def _problem(subagent: Subagent) -> str:
    """What the server would refuse, said where the subagent is written."""

    if not valid_plugin_id(subagent.id):
        return "needs an id of lowercase letters, digits and single hyphens"
    if isinstance(subagent.prompt, PromptFile) or not str(subagent.prompt or "").strip():
        return "needs its prompt as text: a script has no plugin folder to read it from"
    if (subagent.derive or "") not in ("", "caller") or (subagent.derive and subagent.plugins):
        return "can name plugins or derive=Derive.caller, and nothing else for derive"
    if (subagent.effects or "") not in ("", "read"):
        return f"has effects={subagent.effects!r}; use Effects.read, or leave it out"
    try:
        subagent.describe()
    except (VersionRangeError, TypeError, ValueError) as exc:
        return f"cannot be used: {exc}"
    return ""
