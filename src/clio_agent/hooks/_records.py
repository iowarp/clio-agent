"""What is kept of every hook that ran: a row in the trace, and the last ones in memory.

Each run is one ``hook.invoked`` event in the conversation's trace, which the live stream does
not carry. The last rows are kept in memory too, for ``GET /v1/hooks`` and for a hook that ran
outside any conversation. There is no store of its own.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any

from pydantic_core import PydanticSerializationError, to_jsonable_python

from clio.hooks import HOOK_EVENTS
from clio.hooks.events import HookEvent
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure, HookRecord
from clio_agent.hooks._reasons import record_hook_reason

logger = logging.getLogger(__name__)

#: The type of the trace event.
INVOKED = "hook.invoked"
#: The most characters of one text a row keeps of a value before or after a change.
TEXT_KEPT = 4000

_KEPT = 128
_RECENT: deque[dict[str, Any]] = deque(maxlen=_KEPT)
_LOCK = threading.Lock()


def recent_records(session_id: str = "") -> list[dict[str, Any]]:
    """The last rows, the oldest first; with ``session_id``, those of that conversation."""

    with _LOCK:
        rows = list(_RECENT)
    return [row for row in rows if not session_id or row["session_id"] == session_id]


def row_of(record: HookRecord, hook: Hook, event: HookEvent) -> dict[str, Any]:
    """``record`` as data, with where the hook comes from and what the event was about."""

    if record.failure is HookFailure.hook_cancelled:
        status = "stopped"
    elif record.failure is not None:
        status = "failed"
    elif "deny" in record.applied:
        status = "denied"
    else:
        status = "completed"
    return {
        "hook_id": record.hook,
        "event": HOOK_EVENTS[record.point],
        "point": str(record.point),
        "plugin": record.plugin,
        "title": record.title,
        "source": hook.source,
        "scope": hook.scope,
        "trust": hook.trust,
        "run_type": str(hook.run.kind),
        "mode": str(record.mode),
        "status": status,
        "returned": list(record.returned),
        "applied": list(record.applied),
        "failure": str(record.failure) if record.failure else "",
        "message": data_of(record.message),
        "before": data_of(record.before),
        "after": data_of(record.after),
        "replaced_by": record.replaced_by,
        "started_at": record.started_at,
        "duration_ms": record.duration_ms,
        "session_id": event.session_id,
        "turn_id": event.turn_id,
        "tool_name": event.tool_name or "",
    }


def keep(record: HookRecord, hook: Hook, event: HookEvent) -> None:
    """Put ``record`` in the trace and among the last rows."""

    row = row_of(record, hook, event)
    with _LOCK:
        _RECENT.append(row)
    if record.failure is not None:
        record_hook_reason(
            record.failure,
            hook_id=record.hook,
            event=row["event"],
            session_id=event.session_id,
            error=record.message,
        )
    _trace(row)


def data_of(values: Any) -> Any:
    """``values``, by name, as JSON data with long texts cut."""

    try:
        plain = to_jsonable_python(values, fallback=str)
    except (PydanticSerializationError, ValueError):  # a cycle, or bytes that are no text
        plain = {str(name): str(value) for name, value in values.items()}
    return _cut(plain)


def _cut(value: Any) -> Any:
    if isinstance(value, str):
        left = len(value) - TEXT_KEPT
        return value if left <= 0 else f"{value[:TEXT_KEPT]}... ({left} more characters)"
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_cut(item) for item in value]
    return value


def _trace(row: dict[str, Any]) -> None:
    from clio_agent.gact.context import active_app  # noqa: PLC0415 - app layer

    app = active_app()
    if app is None:  # no server runs this turn: the last rows have it
        return
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    did = ", ".join(row["applied"]) or "nothing"
    try:
        _emit_semantic_event(
            app,
            row["session_id"],
            INVOKED,
            turn_id=row["turn_id"],
            status="completed",
            summary=f"Hook {row['hook_id']!r} ran on {row['event']} ({row['status']}): {did}.",
            actor={"hook": row["event"], "hook_id": row["hook_id"], "source": row["source"]},
            subject={"tool_name": row["tool_name"]},
            payload=dict(row),
        )
    except Exception as exc:  # noqa: BLE001 - the trace never stops the turn it is about
        logger.warning(
            "a hook's record did not reach the trace reason=hook_record_untraced hook_id=%s: %r",
            row["hook_id"],
            exc,
        )


__all__ = ["INVOKED", "TEXT_KEPT", "data_of", "keep", "recent_records", "row_of"]
