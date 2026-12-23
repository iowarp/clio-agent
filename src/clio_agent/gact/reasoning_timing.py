"""Observed reasoning-phase time, kept separate from tool execution."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from clio_agent.gact.types import Part
from clio_agent.lm import call_timing


class ReasoningClock:
    """Time one reasoning passage of a turn with a monotonic clock.

    A passage runs from when the model began working toward it until it closes. That
    start is the later of the session's latest LM call start and the turn's latest
    output before it (:meth:`mark`): a model that thinks in silence and then sends its
    reasoning in one burst (GitHub Copilot at effort ``max``) thought for the whole
    silence, not for the burst. A tool run or a failed try before the call is never
    counted, since the call or the output after it comes later.
    """

    def __init__(self, session_id: str = "") -> None:
        self._session_id = session_id
        self._boundary = time.monotonic()
        self._open: tuple[str, float] | None = None

    def mark(self) -> None:
        """Output reached the turn (a delta or a row): no later passage starts earlier."""
        self._boundary = time.monotonic()

    def start(self, part: Part) -> None:
        """Record when the model began this reasoning part (reasoning parts only)."""
        if part.type != "thinking":
            return
        now = time.monotonic()
        call = call_timing.call_started(self._session_id) if self._session_id else None
        began = min(now, max(self._boundary, call if call is not None else self._boundary))
        self._open = (part.id, began)
        wall = datetime.now(timezone.utc) - timedelta(seconds=now - began)
        part.metadata["started_at"] = wall.isoformat()

    def finish(self, part: Part) -> None:
        """Close the phase once; no timing is invented for batch text."""
        if self._open is None or self._open[0] != part.id:
            return
        part.duration_ms = max(0.0, (time.monotonic() - self._open[1]) * 1000)
        part.metadata["completed_at"] = datetime.now(timezone.utc).isoformat()
        self._open = None


def reasoning_timing(part: dict[str, object]) -> dict[str, object]:
    """Project optional recorded timing without borrowing another part's time."""
    metadata = part.get("metadata")
    result: dict[str, object] = {}
    if isinstance(metadata, dict):
        for key in ("started_at", "completed_at"):
            if isinstance(metadata.get(key), str):
                result[key] = metadata[key]
    duration = part.get("duration_ms")
    if (
        result.get("started_at")
        and result.get("completed_at")
        and (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and 0 <= duration < float("inf")
        )
    ):
        result["duration_ms"] = float(duration)
    return result
