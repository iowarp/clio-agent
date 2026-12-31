"""What hooks gave before the turn that reads it: kept on the conversation until then.

``session_start`` and ``subagent_start`` run when there is no turn yet, so their context waits
for the first one. When a hook has a message wait for the person's answer, what the other hooks
made of that message waits with it, under the message's own id: the turn that runs after a yes
does not ask the hooks again. What the hooks on a turn's start have the prompt say is kept from
one turn to the next (:mod:`clio_agent.hooks.turn_start`).

It is one entry of the conversation's metadata, :data:`WAITING_KEY`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.injections import fired
from clio_agent.injections.marks import behaviors_of, said_by

WAITING_KEY = "hook_waiting"


def add_context(sessions: Any, session_id: str, text: str) -> None:
    """Have the conversation's next turn read ``text``. ``sessions`` is the server's store."""

    if text:
        waiting = _waiting(sessions, session_id)
        row = {"text": str(text), "by": [dict(by) for by in behaviors_of(text)]}
        _keep(sessions, session_id, {**waiting, "context": [*waiting.get("context", []), row]})


def hold(sessions: Any, session_id: str, input_id: str, made: Mapping[str, Any]) -> None:
    """Keep what hooks made of the message ``input_id`` while it waits for the person."""

    held = {**made, "input": input_id}
    _keep(sessions, session_id, {**_waiting(sessions, session_id), "held": held})


def take_context(sessions: Any, session_id: str) -> str:
    """The context that waits for a turn, marked with who gave it. It is forgotten here."""

    waiting = _waiting(sessions, session_id)
    if "context" not in waiting:
        return ""
    found = waiting.pop("context")
    _keep(sessions, session_id, waiting or None)
    # A row an earlier CLIO kept is the text alone.
    rows = [row if isinstance(row, Mapping) else {"text": row, "by": []} for row in found]
    return said_by("\n".join(row["text"] for row in rows), [by for row in rows for by in row["by"]])


def take_held(sessions: Any, session_id: str, input_id: str) -> Mapping[str, Any]:
    """What was held for the message ``input_id``; empty for nothing.

    It is forgotten here, and so is what was held for another one, which was refused or
    withdrawn.
    """

    waiting = _waiting(sessions, session_id)
    if "held" not in waiting:
        return {}
    held = waiting.pop("held")
    _keep(sessions, session_id, waiting or None)
    return held if input_id and held.get("input") == input_id else {}


def told(sessions: Any, session_id: str) -> Mapping[str, Any]:
    """What the turns so far were told by the hooks on their start (:mod:`clio_agent.hooks.turn_start`)."""

    found = _waiting(sessions, session_id).get("turn_start")
    return found if isinstance(found, Mapping) else {}


def keep_told(sessions: Any, session_id: str, value: Mapping[str, Any] | None) -> None:
    """Keep it for the next turn; ``None`` forgets it."""

    waiting = _waiting(sessions, session_id)
    if value is None and "turn_start" not in waiting:
        return
    waiting.pop("turn_start", None)
    if value is not None:
        waiting["turn_start"] = dict(value)
    _keep(sessions, session_id, waiting or None)


def as_injection(text: str) -> list[tuple[str, str]]:
    """``text`` as an addition to a turn, or none. Each one is news, also in the same words.

    The agent reads it under the name of its source, ``hook``.
    """

    return [("hook", fired(text))] if text else []


def _waiting(sessions: Any, session_id: str) -> dict[str, Any]:
    session = sessions.get(session_id) if session_id else None
    found = (getattr(session, "metadata", None) or {}).get(WAITING_KEY)
    return dict(found) if isinstance(found, Mapping) else {}


def _keep(sessions: Any, session_id: str, waiting: dict[str, Any] | None) -> None:
    sessions.update(session_id, metadata_patch={WAITING_KEY: waiting})


__all__ = [
    "WAITING_KEY",
    "add_context",
    "as_injection",
    "hold",
    "keep_told",
    "take_context",
    "take_held",
    "told",
]
