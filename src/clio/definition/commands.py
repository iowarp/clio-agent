"""``commands``: functions a person runs by typing their name (:data:`clio.command`)."""

from __future__ import annotations

from typing import Any

from clio.commands import CommandSpec
from clio.definition import PLUGIN
from clio.definition._lists import counted, function_at, merged, parts_of

ATTRIBUTES = {"commands": "functions a person runs by typing a name, such as `/read-log`"}
APPLIES_TO = PLUGIN
HOLDS = (CommandSpec,)


def _name(entry: CommandSpec) -> str:
    return entry.name


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``@command`` function, and no two share a name."""

    parts_of(owner, name, value, CommandSpec, "@command function", _name)


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each command, by its name, title and what it takes."""

    return {
        "parts": [
            {
                "kind": "command",
                "name": command.name,
                "title": command.title,
                "description": command.description,
                **({"arguments": command.arguments} if command.arguments else {}),
                **function_at(owner, command.function),
            }
            for command in merged(owner, name, _name)
        ]
    }


def describe(owner: type) -> str:
    """For the banner."""

    return counted(merged(owner, "commands", _name), "command")
