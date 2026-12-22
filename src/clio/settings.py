"""The settings of a run: their names, their values, and where each value came from.

An agent class says what the agent *is*; settings say how it *runs*. A setting is given
in one of three places, and the nearest one wins::

    class Triage(Standard):
        max_turns = 40                          # 3. the class

    careful = Triage(max_turns=80)              # 2. an instance
    careful.run("...", max_turns=10)            # 1. one run

:func:`resolve` applies that order and records the source of every value. A setting
nobody gave is absent from the result: the server's own value applies.

:data:`SETTINGS` is the registry. It is plain data, so a later capability adds its
setting by adding a row.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Effort(StrEnum):
    """How hard the model thinks before it answers."""

    off = "off"
    minimal = "minimal"
    low = "low"
    medium = "medium"
    high = "high"
    xhigh = "xhigh"
    max = "max"
    ultra = "ultra"


class Mode(StrEnum):
    """What a run may do: ``edit`` works, ``plan`` reads and proposes, changing nothing."""

    edit = "edit"
    plan = "plan"


#: Every setting a class, an instance or a run may give, with its meaning.
SETTINGS: dict[str, str] = {
    "model": "the model the agent runs on",
    "effort": "how hard the model thinks (Effort)",
    "workspace": "the folder the run works in",
    "mode": "edit or plan (Mode)",
    "conversation": "science or coding",
    "max_turns": "the most turns a run may take",
    "max_budget_usd": "the most a run may spend",
    "timeout": "the most seconds a run may take",
    "memory": "whether the run uses long-term memory",
    "context": "how the conversation's context is kept in bounds",
    "title": "the session's title",
    "metadata": "free metadata kept with the session",
    "banner": "whether the start-up banner is printed",
    "on": "where CLIO runs",
}

#: What an agent is. Changing one of these makes a different agent, so only a class can.
DEFINITION: frozenset[str] = frozenset(
    {
        "id",
        "version",
        "name",
        "role",
        "description",
        "flow",
        "plugins",
        "without",
        "requires",
        "prefers",
        "bare",
        "instructions",
        "skills",
        "tools",
        "hooks",
        "mcp",
        "subagents",
    }
)


@dataclass(frozen=True)
class SettingValue:
    """A setting's value and who gave it.

    ``source`` is ``"run"``, ``"instance"``, ``"class:<ClassName>"`` or ``"server"``.
    """

    value: Any
    source: str


def check_settings(class_name: str, names: Iterable[str], *, call: str = "") -> None:
    """Refuse a name that is not a setting.

    Args:
        class_name: The agent class, named in the message.
        names: The keyword names given.
        call: The method they were given to (``"run"``); empty for the constructor.

    Raises:
        TypeError: A name is part of the agent's definition, or is unknown.
    """

    target = f"{class_name}.{call}" if call else class_name
    for name in names:
        if name in SETTINGS:
            continue
        if name in DEFINITION:
            listed = name in ("plugins", "without")
            noun, value = ("set of plugins", "[...]") if listed else (name, "...")
            raise TypeError(
                f"{target}({name}=...) is not possible: "
                f"{'a run' if call else 'an instance'} changes settings only. "
                f"A different {noun} is a new agent: "
                f"class {class_name}2({class_name}): {name} = {value}"
            )
        raise TypeError(
            f"{target}() got an unknown setting {name!r}. Settings: {', '.join(SETTINGS)}."
        )


def resolve(agent: Any, run_settings: Mapping[str, Any] | None = None) -> dict[str, SettingValue]:
    """The value of every setting somebody gave, with its source.

    A setting given as ``None`` counts as given, so a run can lift a class's limit with
    ``timeout=None``.

    Args:
        agent: An ``Agent`` class or instance.
        run_settings: The settings given to this run or session.

    Returns:
        The settings by name, in registry order; one nobody gave is absent.

    Raises:
        TypeError: ``run_settings`` holds a name that is not a setting.
    """

    run = dict(run_settings or {})
    cls = agent if isinstance(agent, type) else type(agent)
    check_settings(cls.__name__, run, call="run")
    instance = {} if isinstance(agent, type) else vars(agent)
    out: dict[str, SettingValue] = {}
    for name in SETTINGS:
        if name in run:
            out[name] = SettingValue(run[name], "run")
            continue
        if name in instance:
            out[name] = SettingValue(instance[name], "instance")
            continue
        for klass in cls.__mro__:
            if name in klass.__dict__:
                out[name] = SettingValue(klass.__dict__[name], f"class:{klass.__name__}")
                break
    return out


__all__ = [
    "DEFINITION",
    "SETTINGS",
    "Effort",
    "Mode",
    "SettingValue",
    "check_settings",
    "resolve",
]
