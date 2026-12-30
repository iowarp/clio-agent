"""What a hook may return. Authors make these with ``hook.ask(...)`` and its siblings.

A hook returns ``None``, one action, or a list of them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from clio.hooks.words import ChangeField, Power, Unattended, name_of


@dataclass(frozen=True)
class Action:
    """What every action is. ``power`` is what ``may`` must list for it."""

    #: ``None``: it needs no power.
    power: ClassVar[Power | None] = None


@dataclass(frozen=True)
class Allow(Action):
    """Let it go on. It lifts no refusal of anything else."""


@dataclass(frozen=True)
class Deny(Action):
    """Refuse, with a reason the agent reads.

    For ``stop`` and ``subagent_stop`` it sends the work back with that reason.
    """

    power: ClassVar[Power | None] = Power.deny
    reason: str


@dataclass(frozen=True)
class Ask(Action):
    """Put a question to the person before it goes on.

    Attributes:
        question: What to ask.
        options: The answers to choose from. Without them they are Yes and No.
        approves: The options that mean yes.
        always: Ask wherever a person can be reached: in the approval mode that approves
            everything too.
        unattended: ``deny`` refuses where nobody can be reached, as in a script's run.

    Where a question says neither, the run's setting answers it when nobody is there
    (:class:`~clio.settings.UnattendedTrust`): yes by default, on the record. What it says can
    only make that stricter, and a setting that refuses holds over it.
    """

    power: ClassVar[Power | None] = Power.ask
    question: str
    options: tuple[str, ...] = ()
    approves: tuple[str, ...] = ()
    always: bool = False
    unattended: Unattended = Unattended.allow

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise ValueError("hook.ask needs a question")
        if bool(self.options) != bool(self.approves):
            raise ValueError(
                "hook.ask: give options and approves together, so CLIO knows which answers mean yes"
            )
        if unknown := [item for item in self.approves if item not in self.options]:
            raise ValueError(f"hook.ask: approves names {unknown}, which options does not have")


@dataclass(frozen=True)
class Defer(Action):
    """Wait for an answer given anywhere, in every approval mode, until the time limit.

    Only a ``hooks.json`` entry gives this (``"decision": "defer"``). A plugin uses
    :class:`Ask`.
    """

    reason: str = ""


@dataclass(frozen=True)
class Change(Action):
    """Replace what the event carries: ``fields`` by the name of each.

    ``reason`` is why, for the person: what ``hook.replace(output, reason)`` was given.
    """

    power: ClassVar[Power | None] = Power.change
    fields: Mapping[ChangeField, Any]
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.fields:
            raise ValueError("hook.change needs what to replace, such as text=...")


@dataclass(frozen=True)
class StandIn(Action):
    """Answer in place of the tool, of the model, or of the whole turn: ``hook.answer``."""

    power: ClassVar[Power | None] = Power.answer
    value: Any


@dataclass(frozen=True)
class Add(Action):
    """Text the agent reads, given with the plugin's name.

    Attributes:
        text: The text.
        section: On ``turn_start``: the heading of a section of the prompt. Empty: context
            beside the message.
        objection: On ``tool_result``: the hook objects to a result that already stands.
            This is what a released ``deny`` there means.
    """

    power: ClassVar[Power | None] = Power.add
    text: str
    section: str = ""
    objection: bool = False


@dataclass(frozen=True)
class Route(Action):
    """Send this request to another model, ``provider/model``."""

    power: ClassVar[Power | None] = Power.route
    model: str


@dataclass(frozen=True)
class Again(Action):
    """Repeat the request. ``reason`` is what the model reads about it, if anything."""

    power: ClassVar[Power | None] = Power.again
    reason: str = ""


@dataclass(frozen=True)
class Compact(Action):
    """Compact the conversation before the next request."""

    power: ClassVar[Power | None] = Power.compact
    focus: str = ""


@dataclass(frozen=True)
class Finish(Action):
    """End the turn after this step. The person reads ``reason``."""

    power: ClassVar[Power | None] = Power.finish
    reason: str


@dataclass(frozen=True)
class FollowUp(Action):
    """Start another turn with ``text`` once this one has settled."""

    power: ClassVar[Power | None] = Power.follow_up
    text: str


@dataclass(frozen=True)
class Note(Action):
    """A line under the final answer."""

    power: ClassVar[Power | None] = Power.note
    text: str


@dataclass(frozen=True)
class Check(Action):
    """A passed or failed check under the final answer."""

    power: ClassVar[Power | None] = Power.check
    passed: bool
    text: str = ""


@dataclass(frozen=True)
class Revise(Action):
    """A new final answer. The first one stays readable, with ``reason``."""

    power: ClassVar[Power | None] = Power.revise
    text: str
    reason: str = ""


def change(fields: Mapping[str, Any]) -> Change:
    """A :class:`Change` of ``fields`` by their names.

    Raises:
        ValueError: One is not a name of :class:`~clio.hooks.words.ChangeField`, or there are
            none.
    """

    return Change({name_of(key, ChangeField, "hook.change"): fields[key] for key in fields})


#: Every action, by the word it has on the wire.
ACTIONS: dict[str, type[Action]] = {
    "allow": Allow,
    "defer": Defer,
    **{
        str(action.power): action
        for action in (
            Deny,
            Ask,
            Change,
            StandIn,
            Add,
            Route,
            Again,
            Compact,
            Finish,
            FollowUp,
            Note,
            Check,
            Revise,
        )
    },
}

__all__ = [
    "ACTIONS",
    "Action",
    "Add",
    "Again",
    "Allow",
    "Ask",
    "Change",
    "Check",
    "Compact",
    "Defer",
    "Deny",
    "Finish",
    "FollowUp",
    "Note",
    "Revise",
    "Route",
    "StandIn",
    "change",
]
