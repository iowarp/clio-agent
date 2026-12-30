"""``skills``: skills of its own (:class:`clio.skill.Skill`).

A subclass has its parent's skills too; one with the name of a parent's replaces it.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

from clio._skill_imports import SKILL_FILE
from clio.definition import BOTH, Owner, Sink, declared, owner_of, refuse
from clio.definition._lists import a_list, at, counted, folder, wrong
from clio.errors import PluginDefinitionError, PluginProblem
from clio.skill import Skill

ATTRIBUTES = {"skills": "skills of its own (`Skill`), or an imported skill folder"}
APPLIES_TO = BOTH
HOLDS = (Skill,)


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a skill, and no two share a name. A script's folder is read now; a
    plugin's when it is used, so here only its path is looked at."""

    where = f"{owner.__name__}.{name}"
    of_plugin = owner_of(owner) is Owner.plugin
    seen: dict[str, Skill] = {}
    for entry in a_list(owner, name, value, "skills"):
        skill = Skill.of(entry)
        if skill is None:
            raise wrong(owner, name, entry, _advice(entry))
        if of_plugin and not skill.body:
            skill.path_in(folder(owner))
            continue
        own, _description = skill.read()
        if own in seen:
            raise refuse(owner, f"{where} has two skills named {own!r}: {seen[own]} and {skill}")
        seen[own] = skill


def content(owner: type, sink: Sink) -> None:
    """Each skill's whole folder, under the skill's own name."""

    root = _root(owner)
    for name, skill in _skills(owner).items():
        if skill.body:
            sink.add(f"skills/{name}/{SKILL_FILE}", skill.file())
        else:
            source = skill.folder if root is None else root / skill.path_in(root)
            sink.add_tree(source, f"skills/{name}")


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each skill, with its folder or its text. One that is not there is a finding."""

    root = folder(owner)
    parts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for _klass, entries in declared(owner, name):
        for entry in entries:
            if (skill := Skill.of(entry)) is None:
                continue
            where = at(owner, skill._place)
            try:
                own, description = skill.read(root)
                path = "" if skill.body else skill.path_in(root)
            except PluginDefinitionError as exc:
                code = exc.problem or PluginProblem.plugin_part_missing
                findings.append(
                    {"code": code.value, "message": exc.message, "fix": exc.fix, **where}
                )
                continue
            row = {"kind": "skill", "name": own, "description": description, **where}
            parts = [part for part in parts if part["name"] != own]
            parts.append({**row, "path": path, "text": skill.body})
    return {"parts": parts, "findings": findings}


def describe(owner: type) -> str:
    """For the banner."""

    return counted(_skills(owner), "skill")


def _root(owner: type) -> Path | None:
    """The folder a plugin's skills are in; ``None`` for a script's, which say where they are."""

    return folder(owner) if owner_of(owner) is Owner.plugin else None


def _skills(owner: type) -> dict[str, Skill]:
    root = _root(owner)
    found: dict[str, Skill] = {}
    for _klass, entries in declared(owner, "skills"):
        for entry in entries:
            if (skill := Skill.of(entry)) is not None:
                found[skill.read(root)[0]] = skill
    return found


def _advice(entry: Any) -> str:
    if isinstance(entry, ModuleType) and getattr(entry, "__file__", None):
        return (
            "a Python module: a folder with an __init__.py imports as a package. Name its "
            'folder instead: Skill.dir("...")'
        )
    if isinstance(entry, ModuleType):
        return "a folder without a SKILL.md"
    return 'which is not a skill. Import its folder, or name it: Skill.dir("...")'
