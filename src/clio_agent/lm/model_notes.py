"""What a behavior says for one request, in a conversation whose earlier messages must stay.

A note a behavior puts at the end of a request, or the reason it gives for asking again, is not
part of the conversation: the next request is made without it. A model that checks its earlier
thoughts against the conversation then finds that conversation changed. For such a model the
note is sent as one the provider stops showing at the next user message
(:mod:`clio_agent.lm.append_only_wire`), and once the reply counts it is kept where it was sent.
Behaviors do not see the notes of earlier requests, as they do not with any other model.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

from clio_agent.lm.append_only_wire import change_message, change_of

#: The source of a kept note, as the context view shows it.
NOTE_SOURCE = "behavior_note"


def split_notes(request: Any) -> tuple[Any, list[tuple[int, Any]]]:
    """``request`` without the kept notes, and each with how many messages come before it."""

    shown: list[Any] = []
    notes: list[tuple[int, Any]] = []
    for message in request.messages:
        if "once" in (change_of(message) or {}):
            notes.append((len(shown), message))
        else:
            shown.append(message)
    if not notes:
        return request, notes
    return dataclasses.replace(request, messages=tuple(shown)), notes


def with_notes(request: Any, notes: Sequence[tuple[int, Any]], new: Sequence[Any]) -> Any:
    """``request`` with the kept ``notes`` back in place, and its ``new`` messages as notes."""

    fresh = {id(message) for message in new}
    messages = [_as_note(m) if id(m) in fresh else m for m in request.messages]
    for place, note in reversed(notes):
        messages.insert(min(place, len(messages)), note)
    return dataclasses.replace(request, messages=tuple(messages))


def _as_note(message: Any) -> Any:
    text = "".join(part.text for part in message.parts if part.type == "text")
    return change_message(text, {"once": text}) if text.strip() else message


def keep_notes(lm: Any, new: Sequence[Any]) -> None:
    """Record the ``new`` notes of a request of the running agent whose reply counts."""

    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415

    loop = active_loop()
    if loop is None or not new or not getattr(lm, "_clio_append_only", False):
        return
    for message in new:
        change = change_of(_as_note(message))
        if change is not None:
            row = {"text": change["once"], "source": NOTE_SOURCE, "change": change}
            loop.recorder.note(row, loop.step)


__all__ = ["NOTE_SOURCE", "keep_notes", "split_notes", "with_notes"]
