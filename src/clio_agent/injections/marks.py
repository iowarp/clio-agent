"""How the recorder treats one injection's text: an event note, or state already held.

The recorder (``StepRecorder.injections``) keeps the context stable by recording a
source's text only when it differs from the copy of that source still in context:
working state (the session's facts, the plan, the todos) is offered at every turn start
and need not be written twice. Two kinds of text need more than that rule:

* :func:`fired` -- an **event note** says that something happened now (the stale-plan
  note, the replanning suggestion, the explore note). Its wording can repeat word for
  word, and each firing is news, so each firing carries its own id and is recorded once
  per firing, never dropped as a repeat of an earlier one.
* :func:`held_by` -- **state the agent wrote itself**: the plan as ``plan_update`` left
  it is already in context as that call. The text names the tool, and the recorder skips
  it while a call of that tool is in the working set; once a compaction folds the call
  away (or the working set is rebuilt without it) the text is recorded again.

:func:`said_by` marks text with the behaviors of plugins that gave it, for the transcript.

A leaf module: plain ``str`` subclasses, no GACT import.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping

__all__ = [
    "FiredText",
    "HeldText",
    "SaidText",
    "behaviors_of",
    "fired",
    "held_by",
    "said_by",
]

_NAMES = ("id", "title", "plugin")


class FiredText(str):
    """An event note's text with the id of the firing that produced it."""

    firing_id: str
    behaviors: tuple[dict[str, str], ...]


class SaidText(str):
    """Text that behaviors of plugins gave, with who they are."""

    #: Each ``{"id", "title", "plugin"}``, for the transcript and never for the model.
    behaviors: tuple[dict[str, str], ...]


class HeldText(str):
    """State text the agent already holds while a call of ``held_by`` is in context."""

    held_by: str


def fired(text: str) -> FiredText:
    """``text`` as one firing of an event note (a fresh firing id)."""
    note = FiredText(text)
    note.firing_id = uuid.uuid4().hex
    note.behaviors = behaviors_of(text)
    return note


def said_by(text: str, behaviors: Iterable[Mapping[str, str]]) -> SaidText:
    """``text`` as what ``behaviors`` said, each named once."""
    said = SaidText(text)
    named = {row["id"]: {key: row.get(key) or "" for key in _NAMES} for row in behaviors}
    said.behaviors = tuple(named.values())
    return said


def behaviors_of(text: str) -> tuple[dict[str, str], ...]:
    """The behaviors ``text`` is marked with; none for text of CLIO's own."""
    return getattr(text, "behaviors", ())


def held_by(text: str, tool: str) -> HeldText:
    """``text`` as state the agent holds while a ``tool`` call is in its context."""
    state = HeldText(text)
    state.held_by = tool
    return state
