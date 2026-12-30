"""The settings of a run: their names, their values, and where each value came from.

An agent class says what the agent *is*; settings say how it *runs*. A setting is given
in one of three places, and the nearest one wins::

    class Triage(StandardAgent):
        max_turns = 40                          # 3. the class

    careful = Triage(max_turns=80)              # 2. an instance
    careful.run("...", max_turns=10)            # 1. one run

:func:`resolve` applies that order and records the source of every value. A setting
nobody gave is absent from the result: the server's own value applies.

:data:`SETTINGS` lists every setting: the ones the run itself is made of
(:data:`BUILT_IN`) and the ones the modules of :mod:`clio.run_settings` declare. A new
setting is a new module there; nothing here changes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import Any

from clio.definition import Owner, attributes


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


class Approval(StrEnum):
    """What an attended run asks its script about."""

    #: Every call that is not a read.
    ask = "ask"
    #: Edits to files are made without asking.
    auto_edits = "auto-edits"
    #: A reviewing model decides, and asks only when it is unsure.
    ai_review = "ai-review"


class UnattendedTrust(StrEnum):
    """What becomes of a question of trust when nobody is there to answer it.

    Such a question is about a plugin: whether it may be used, a host it did not declare, what
    one of its behaviors asks. In a script's run it is also about reading CLIO's own files.
    Nobody is there in a script's run, and in a conversation whose approval mode accepts
    everything.
    """

    #: It goes on, and the run's record says what was accepted.
    accept = "accept"
    #: It does not go on; the agent reads why.
    refuse = "refuse"
    #: The run waits at the question until a person answers it in CLIO.
    ask = "ask"


#: The settings :mod:`clio.running` handles itself: which server, model and folder a run
#: has, how long it may take, and whether it says so.
BUILT_IN: dict[str, str] = {
    "model": "the model the agent runs on",
    "workspace": "the folder the run works in",
    "timeout": "the most seconds a run may take",
    "banner": "whether the start-up banner is printed",
    "on": "where CLIO runs",
}

#: Settings for which ``None`` means "not given" and the next layer applies, so
#: ``run(..., model=args.model)`` keeps the class's model when the option was left out.
_NONE_IS_UNSET = frozenset({"model", "workspace", "banner", "on"})


@cache
def known_settings() -> dict[str, str]:
    """Every setting a class, an instance or a run may give, with its meaning.

    Also importable as ``SETTINGS``. Built on first use, so defining an agent does not
    load what runs one.
    """

    from clio.run_settings import modules  # noqa: PLC0415 - its modules import this one

    known = dict(BUILT_IN)
    for module in modules():
        known |= module.SETTINGS
    return known


def __getattr__(name: str) -> dict[str, str]:
    if name == "SETTINGS":
        return known_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: What an agent is. Changing one of these makes a different agent, so only a class can.
#: :mod:`clio.definition` adds the attributes its modules register.
DEFINITION = frozenset(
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
    }
)


def _is_definition(name: str) -> bool:
    return name in DEFINITION or name in attributes(Owner.agent)


@dataclass(frozen=True)
class SettingValue:
    """A setting's value and who gave it.

    ``source`` is ``"run"``, ``"instance"``, ``"class:<ClassName>"``, ``"session"`` for
    what the session has without this script having given it (a person set it in the app, or
    an earlier script did), ``"server"``, or ``"default"`` for what the script's side fills
    in, such as the current folder. A
    setting merged from several layers names each: ``"run, class:Triage"``.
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
    known = known_settings()
    for name in names:
        if name in known:
            continue
        if _is_definition(name):
            listed = name in ("plugins", "without")
            noun, value = ("set of plugins", "[...]") if listed else (name, "...")
            raise TypeError(
                f"{target}({name}=...) is not possible: "
                f"{'a run' if call else 'an instance'} changes settings only. "
                f"A different {noun} is a new agent: "
                f"class {class_name}2({class_name}): {name} = {value}"
            )
        raise TypeError(
            f"{target}() got an unknown setting {name!r}. Settings: {', '.join(known)}."
        )


def resolve(agent: Any, run_settings: Mapping[str, Any] | None = None) -> dict[str, SettingValue]:
    """The value of every setting somebody gave, with its source.

    A setting given as ``None`` counts as given, so a run can lift a class's limit with
    ``timeout=None``. ``model``, ``workspace``, ``on`` and ``banner`` have no such meaning
    of ``None``: there it leaves the setting to the next layer.

    Args:
        agent: An ``Agent`` class or instance.
        run_settings: The settings given to this run or session.

    Returns:
        The settings by name, in the order of ``SETTINGS``; one nobody gave is absent.

    Raises:
        TypeError: ``run_settings`` holds a name that is not a setting.
    """

    run = dict(run_settings or {})
    cls = agent if isinstance(agent, type) else type(agent)
    check_settings(cls.__name__, run, call="run")
    instance = {} if isinstance(agent, type) else vars(agent)
    layers: list[tuple[Mapping[str, Any], str]] = [(run, "run"), (instance, "instance")]
    layers += [(klass.__dict__, f"class:{klass.__name__}") for klass in cls.__mro__]
    out: dict[str, SettingValue] = {}
    for name in known_settings():
        combine = _combining().get(name)
        for values, source in layers:
            if name not in values or (values[name] is None and name in _NONE_IS_UNSET):
                continue
            if name not in out:
                out[name] = SettingValue(values[name], source)
            elif values[name] is not None:
                nearer = out[name]
                merged = combine(name, nearer.value, values[name]) if combine else nearer.value
                out[name] = SettingValue(merged, f"{nearer.source}, {source}")
            # ``None`` lifts what the layers behind it give.
            if combine is None or values[name] is None:
                break
    return out


@cache
def _combining() -> dict[str, Any]:
    """The ``combine`` function of each setting that merges its layers."""

    from clio.run_settings import defining  # noqa: PLC0415 - its modules import this one

    return {name: join for module, join in defining("combine") for name in module.SETTINGS}


__all__ = [
    "BUILT_IN",
    "Effort",
    "Mode",
    "SettingValue",
    "UnattendedTrust",
    "check_settings",
    "known_settings",
    "resolve",
]
