"""Turn-level cancellation settlement helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime.globals import _cancelled_error_info

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.turn_state import TurnState
    from clio_agent.gact.types import ErrorInfo


def settle_asyncio_cancellation(state: "TurnState") -> None:
    """Consume the cancellation flag and clear partial turn output."""

    state.app.state.cancel_flags.discard(state.sid)
    state.error_info = _cancelled_error_info(
        state.sid, execution_cancellation="best_effort", app=state.app
    )
    state.answer_text = ""
    state.tools_called = []


def _cancellation_attempt_summary(attempt: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project the durable ``cancel_attempts`` record (what was actually stopped)."""
    if not attempt:
        return {}
    return {
        key: attempt[key]
        for key in (
            "id",
            "session_id",
            "requested_at",
            "in_flight",
            "cooperative_signal_sent",
            "asyncio_task_cancel_scheduled",
            "asyncio_task_cancel_sent",
            "children_cancelled",
            "provider_streams_killed",
            "composer_autostart_suspended",
        )
        if key in attempt
    }


def _enrich_cancellation_error_info(
    app: "FastAPI",
    sid: str,
    error_info: "ErrorInfo | None",
) -> "ErrorInfo | None":
    """Attach durable cancellation-attempt evidence to cancelled turns."""

    if error_info is None or error_info.error != "cancelled":
        return error_info
    attempts = getattr(app.state, "cancel_attempts", None)
    attempt = attempts.get(sid) if isinstance(attempts, Mapping) else None
    if not attempt:
        return error_info
    details = error_info.details
    details.setdefault("cancellation_attempt_id", attempt.get("id", ""))
    details.setdefault("cancellation_attempt", _cancellation_attempt_summary(attempt))
    return error_info
