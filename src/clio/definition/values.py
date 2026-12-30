"""``roles`` and ``settings``: the models a plugin's code calls and the values it reads, which
the person chooses (:class:`clio.Role`, :class:`clio.Setting`)."""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN, declared, refuse
from clio.definition._lists import at, merged, parts_of, wrong
from clio.role import Role
from clio.setting import NAME, Setting

ATTRIBUTES = {
    "roles": 'the models its code calls, by name: `{"summary": Role("Writes the summary")}`',
    "settings": "values the person can set (`Setting`)",
}
APPLIES_TO = PLUGIN
HOLDS = (Role, Setting)


def _name(entry: Setting) -> str:
    return entry.name


def check(owner: type, name: str, value: Any) -> None:
    """``roles`` maps names to ``Role``; ``settings`` lists ``Setting``."""

    if name == "settings":
        parts_of(owner, name, value, Setting, "Setting", _name)
        return
    where = f"{owner.__name__}.{name}"
    if not isinstance(value, dict):
        raise refuse(
            owner,
            f"{where} maps a name to each Role; got {value!r}.",
            fix='Write roles = {"summary": Role("Writes the summary")}.',
        )
    for role, entry in value.items():
        if not isinstance(role, str) or not NAME.fullmatch(role):
            raise refuse(
                owner,
                f"{where}: {role!r} is not a name. Use letters, digits, _ and -, starting with a "
                "letter, at most 64",
            )
        if not isinstance(entry, Role):
            raise wrong(owner, name, entry, "which is not a Role")


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each role or setting."""

    if name == "settings":
        return {
            "parts": [
                {
                    "kind": "setting",
                    "name": setting.name,
                    "title": setting.title.strip(),
                    "description": setting.description.strip(),
                    "default": setting.default,
                    **at(owner, setting._place),
                }
                for setting in merged(owner, name, _name)
            ]
        }
    roles: dict[str, Role] = {}
    for _klass, given in declared(owner, name):
        roles |= given
    return {
        "parts": [
            {
                "kind": "role",
                "name": role,
                "title": entry.title.strip(),
                "description": entry.description.strip(),
                "role": entry.kind.value,
                "prefers": entry.prefers.to_dict() if entry.prefers is not None else {},
                **at(owner, entry._place),
            }
            for role, entry in roles.items()
        ]
    }
