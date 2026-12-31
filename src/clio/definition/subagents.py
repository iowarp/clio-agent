"""``subagents``: subagents of its own (:class:`clio.subagent.Subagent`).

The agent starts one with the delegation tools it already has. A subclass has its parent's
subagents too; one with the id of a parent's replaces it.
"""

from __future__ import annotations

import json
from typing import Any

from clio.definition import BOTH, Owner, Sink, declared, owner_of, refuse
from clio.definition._lists import a_list, at, counted, inside, wrong
from clio.subagent import PromptFile, Subagent
from clio.versions import VersionRangeError, valid_plugin_id

ATTRIBUTES = {"subagents": "subagents of its own (`Subagent`)"}
APPLIES_TO = BOTH
HOLDS = (Subagent,)


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``Subagent`` that the server can use, and no two share an id."""

    where = f"{owner.__name__}.{name}"
    of_plugin = owner_of(owner) is Owner.plugin
    seen: set[str] = set()
    for entry in a_list(owner, name, value, "Subagent"):
        if not isinstance(entry, Subagent):
            raise wrong(owner, name, entry, "which is not a Subagent")
        if of_plugin and isinstance(entry.prompt, PromptFile):
            inside(owner, name, entry.prompt.path)
        if problem := _problem(entry, of_plugin):
            raise refuse(owner, f"{where}: subagent {entry.id!r} {problem}")
        if entry.id in seen:
            raise refuse(owner, f"{where} has two subagents with the id {entry.id!r}")
        seen.add(entry.id)


def content(owner: type, sink: Sink) -> None:
    """Each subagent as data, which the server reads without running anything."""

    for subagent in _subagents(owner).values():
        sink.add(
            f"ai.iowarp.clio/subagents/{subagent.id}.json",
            json.dumps(subagent.describe(), indent=2, sort_keys=True),
        )


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each subagent, with its prompt or the file that holds it."""

    parts = []
    for subagent in _subagents(owner).values():
        row = subagent.describe()
        prompt, own = row.pop("prompt"), row.pop("id")
        parts.append(
            {
                **row,
                "kind": "subagent",
                "name": own,
                "prompt": prompt.get("text", ""),
                "prompt_file": prompt.get("file", ""),
                "derive": row["derive"] or None,
                "effects": row["effects"] or None,
                **at(owner, subagent._place),
            }
        )
    return {"parts": parts}


def describe(owner: type) -> str:
    """For the banner."""

    return counted(_subagents(owner), "subagent")


def _subagents(owner: type) -> dict[str, Subagent]:
    found: dict[str, Subagent] = {}
    for _klass, entries in declared(owner, "subagents"):
        found |= {entry.id: entry for entry in entries}
    return found


def _problem(subagent: Subagent, of_plugin: bool) -> str:
    """What the server would refuse, said where the subagent is written."""

    if not valid_plugin_id(subagent.id.replace("_", "-")):
        return "needs an id of lowercase letters, digits and single hyphens or underscores"
    if isinstance(subagent.prompt, PromptFile):
        if not of_plugin:
            return "needs its prompt as text: a script has no plugin folder to read it from"
    elif not str(subagent.prompt or "").strip():
        return "needs a prompt"
    if (subagent.derive or "") not in ("", "caller") or (subagent.derive and subagent.plugins):
        return "can name plugins or derive=Derive.caller, and nothing else for derive"
    if (subagent.effects or "") not in ("", "read"):
        return f"has effects={subagent.effects!r}; use Effects.read, or leave it out"
    try:
        subagent.describe()
    except (VersionRangeError, TypeError, ValueError) as exc:
        return f"cannot be used: {exc}"
    return ""
