"""When a context step was recorded, as the agent reads it back.

A recalled step or a summary's record of the person's messages carries the time the
step was produced, so an instruction from an hour ago reads as an hour old. The times
are the ones clio-core and the task history already keep; none is invented:

* An input step (``recipient_input``, or ``user`` with ``notification_ids``) was sent by
  someone: each delivered mail item's ``created_at`` is when the person, peer or child
  sent it ("sent").
* Every other step, and an input whose mail items are gone, has its atom's
  ``Segment.created_at``: when clio-core recorded it ("recorded"). A copied step (a
  variant line, a context rollback) keeps its source's time.
* A step restored from a retained transcript keeps the time of the person's or system's
  message row; an agent step there has none (message parts carry no times), and an
  atom with ``created_at == 0.0`` reads "time not recorded".
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

__all__ = ["describe", "epoch", "sent_record", "step_time", "utc"]

#: Mail the person wrote (``RecipientInput.human_input`` uses the same kinds).
_PERSON = frozenset({"human", "composer"})


def epoch(iso: Any) -> float:
    """An ISO-8601 time as epoch seconds (``0.0``: none, or not a time)."""
    if not isinstance(iso, str) or not iso:
        return 0.0
    try:
        stamp = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).timestamp()


def utc(at: float) -> str:
    """``at`` as UTC wall time, to the second."""
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def _ago(at: float, now: float) -> str:
    seconds = max(0, int(now - at))
    minutes, hours, days = seconds // 60, seconds // 3600, seconds // 86400
    if seconds < 60:
        return f"{seconds} s ago"
    if minutes < 60:
        return f"{minutes} min ago"
    if hours < 24:
        return f"{hours} h {minutes % 60} min ago"
    return f"{days} d {hours % 24} h ago"


def _mail_times(seg: Any, history: Any, session: str, *, people_only: bool) -> list[float]:
    """When the mail an input step delivered was sent (only the person's, if asked)."""
    content = seg.content if isinstance(seg.content, dict) else {}
    if seg.kind not in {"recipient_input", "user"} or history is None:
        return []
    items = (history.mail_item(session, str(n)) for n in content.get("notification_ids") or ())
    return [
        at
        for item in items
        if item is not None
        and (not people_only or item.sender_human is not None or item.kind in _PERSON)
        if (at := epoch(item.created_at)) > 0
    ]


def step_time(seg: Any, history: Any, session: str) -> tuple[str, tuple[float, ...]]:
    """How a step's time reads (``"sent"`` / ``"recorded"``) and its times, oldest
    first; no times when none was recorded."""
    sent = _mail_times(seg, history, session, people_only=False)
    if sent:
        return "sent", tuple(sorted(sent))
    at = float(getattr(seg, "created_at", 0.0) or 0.0)
    return "recorded", (at,) if at > 0 else ()


def describe(verb: str, times: tuple[float, ...], now: float | None = None) -> str:
    """``sent 2026-12-07 16:05:12Z, 1 h 7 min ago`` (a range for several times; no age
    without ``now``), or ``time not recorded``. Never parenthesised: it sits inside a
    step's header."""
    if not times:
        return "time not recorded"
    first, last = times[0], times[-1]
    if utc(first) == utc(last):
        return f"{verb} {utc(first)}" + (f", {_ago(first, now)}" if now is not None else "")
    span = f"{verb} {utc(first)} to {utc(last)}"
    return span + (f", {_ago(first, now)} to {_ago(last, now)}" if now is not None else "")


def _person_lines(segments: Iterable[Any], history: Any, session: str) -> list[str]:
    lines = []
    for seg in segments:
        content = seg.content if isinstance(seg.content, dict) else {}
        if seg.kind == "user" and content.get("text") and not content.get("actor"):
            # a person's message restored from the transcript keeps its row's time
            times = step_time(seg, history, session)[1]
        else:
            times = tuple(sorted(_mail_times(seg, history, session, people_only=True)))
            if not times:
                continue
        lines.append(f"- {seg.id}: {describe('sent', times)}")
    return lines


def sent_record(app: Any, session: str, scope: str, replaced: Iterable[str]) -> str:
    """The person's messages a summary replaces, each by id with when it was sent; ``""``
    when it replaces none. The summary's prose quotes them without times."""
    wanted = set(replaced)
    atoms = [s for s in app.state.arc.render_working_set(session, scope) if s.id in wanted]
    history = getattr(app.state, "task_history", None)
    lines = _person_lines(atoms, history, session)
    if not lines:
        return ""
    head = (
        "[The person's messages this summary replaced, with when each was sent (UTC; "
        f"summary written {utc(time.time())}); recall_context(ids=[...]) shows each whole]"
    )
    return "\n".join([head, *lines])
