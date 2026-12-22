"""The person's ratings of a session's answers, as a capture or an optimize reads them.

A thumb (and its comment) is the person's own judgement of one answer: the only place
the record says which way of working they accepted and which they objected to, apart
from what they typed. It is stored beside the conversation, outside what the model
reads, so a session record that left it out gave ``/capture`` no way to see it.
"""

from __future__ import annotations

from typing import Any

EXCERPT = 600


def _excerpt(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= EXCERPT else text[: EXCERPT - 1].rstrip() + "…"


def current_ratings(history: list[Any]) -> list[dict[str, str]]:
    """The latest rating of each answer that still has a thumb or a comment, in order."""
    latest: dict[str, Any] = {}
    for row in history:  # recorded order: a later change replaces an earlier one
        latest[row.message_id] = row
    kept = [row for row in latest.values() if row.rating or row.comment]
    kept.sort(key=lambda row: row.message_created_at)
    return [
        {
            "message_id": row.message_id,
            "rating": row.rating or "",
            "comment": row.comment,
            "prompt": _excerpt(row.prompt_text),
            "answer": _excerpt(row.response_text),
        }
        for row in kept
    ]


def session_ratings(app: Any, session_id: str) -> tuple[list[dict[str, str]], str]:
    """A session's ratings and, when they cannot be read, the reason (never silently none)."""
    from clio_agent.arc.response_feedback import ResponseFeedbackLedger  # noqa: PLC0415
    from clio_agent.gact.server_boot import process_arc  # noqa: PLC0415

    ledger = getattr(process_arc(app), "response_feedback", None)
    if not isinstance(ledger, ResponseFeedbackLedger):
        return [], "ratings_unavailable"
    return current_ratings(ledger.history(session_id)), ""


__all__ = ["current_ratings", "session_ratings"]
