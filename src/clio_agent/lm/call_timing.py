"""Timing for the ``lm.call`` event: when a call started, how long it took, and when its
first streamed piece arrived.

:class:`~clio_agent.lm.call_trace.LMCallTrace` marks the start of each call and adds
:func:`finish`'s fields to the record; the agent loop's stream tap
(:func:`clio_agent.gact.agents.clio_react_stream.route_pieces`) marks the first piece.
The first piece is keyed by the GACT session that owns the call, because the tap and the
callback run in different frames of the same call. Two calls in flight at once in one
session share that key, so time to first token is then the earlier call's; the duration
is always exact, since it comes from the call's own start.

The latest call's start is also kept per session (:func:`call_started`), so the
transcript can time a thinking passage from when the model began working on it: a model
that thinks in silence and then sends its reasoning in one burst thought for the whole
silence, not for the burst.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any

__all__ = ["CallClock", "call_started", "finish", "first_piece", "forget", "start"]

_LOCK = threading.Lock()
_FIRST_PIECE: dict[str, float] = {}
_CALL_START: dict[str, float] = {}


class CallClock:
    """The start of one LM call: monotonic for durations, wall clock for the record."""

    __slots__ = ("monotonic", "session_id", "wall")

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.monotonic = time.monotonic()
        self.wall = datetime.now(UTC).isoformat()


def _session_id() -> str:
    """The active session, ``""`` off-turn (the CLI and the optimizer have none)."""
    from clio_agent.gact.context import active_session_id  # noqa: PLC0415

    return active_session_id() or ""


def start() -> CallClock:
    """Start timing a call in the active session; forget an earlier call's first piece."""
    clock = CallClock(_session_id())
    with _LOCK:
        _FIRST_PIECE.pop(clock.session_id, None)
        if clock.session_id:
            _CALL_START[clock.session_id] = clock.monotonic
    return clock


def call_started(session_id: str) -> float | None:
    """The ``time.monotonic()`` start of the session's latest LM call, if one was seen.

    Kept after the call finishes: its streamed pieces can reach the transcript later.
    """
    with _LOCK:
        return _CALL_START.get(session_id)


def forget(session_id: str) -> None:
    """Drop the session's latest call start (its turn has ended)."""
    with _LOCK:
        _CALL_START.pop(session_id, None)


def first_piece() -> None:
    """Note a streamed piece; only the first one after a call's start is kept."""
    session_id = _session_id()
    with _LOCK:
        _FIRST_PIECE.setdefault(session_id, time.monotonic())


def finish(clock: CallClock) -> dict[str, Any]:
    """The timing fields for the ``lm.call`` record of the call ``clock`` started."""
    now = time.monotonic()
    with _LOCK:
        first = _FIRST_PIECE.pop(clock.session_id, None)
    fields: dict[str, Any] = {
        "started_at": clock.wall,
        "duration_ms": round((now - clock.monotonic) * 1000),
    }
    if first is not None and first >= clock.monotonic:
        fields["ttft_ms"] = round((first - clock.monotonic) * 1000)
    return fields
