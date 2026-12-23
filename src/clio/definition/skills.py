"""``skills``: skill folders the script brings (:class:`clio.skill.Skill`).

A subclass has its parent's skills too; one with the name of a parent's replaces it.
"""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

from clio.definition import declared
from clio.skill import Skill

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"skills": "skill folders the script brings itself"}


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is a skill whose ``SKILL.md`` can be used, and no two share a name."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

    where = f"{cls.__name__}.{name}"
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(f"{where} must be a list of skills; got {value!r}")
    seen: dict[str, Skill] = {}
    for entry in value:
        skill = Skill.of(entry)
        if skill is None:
            raise AgentDefinitionError(f"{where} holds {entry!r}, {_advice(entry)}")
        own, _description = skill.read()
        if own in seen:
            raise AgentDefinitionError(
                f"{where} has two skills named {own!r}: {seen[own].folder} and {skill.folder}"
            )
        seen[own] = skill


def content(cls: type, plugin: ScriptPlugin) -> None:
    """Each skill's whole folder, under the skill's own name."""

    for name, skill in _skills(cls).items():
        plugin.add_tree(skill.folder, f"skills/{name}")


def describe(cls: type) -> str:
    """For the banner."""

    count = len(_skills(cls))
    return f"{count} skill{'s' if count != 1 else ''}" if count else ""


def _skills(cls: type) -> dict[str, Skill]:
    found: dict[str, Skill] = {}
    for _klass, entries in declared(cls, "skills"):
        for entry in entries:
            if (skill := Skill.of(entry)) is not None:
                found[skill.read()[0]] = skill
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
