"""What a tool a page called says of its progress, told to that page.

The observer of tool calls has a tool's progress for the conversation's own event. When a page
asked for it, :func:`report` says the same on ``GET /v1/events`` as ``view.tool.progress``,
under the opening and the id the page's app gave the call.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event

__all__ = ["asked", "began", "ended", "report"]

_ASKED: ContextVar[tuple[str, str] | None] = ContextVar("clio_page_progress", default=None)


@contextmanager
def asked(opening: str, call: str) -> Iterator[None]:
    """Tell ``opening`` of the progress of the call made in this block, as ``call``; an empty
    ``call`` asks for nothing."""
    token = _ASKED.set((opening, call) if call else None)
    try:
        yield
    finally:
        _ASKED.reset(token)


def _running(app: Any) -> dict[str, tuple[str, str]]:
    found = getattr(app.state, "view_tool_calls", None)
    if found is None:
        found = app.state.view_tool_calls = {}
    return found  # type: ignore[no-any-return]


def began(app: Any, call_id: str) -> None:
    """The call that starts in this context has the id ``call_id``."""
    if (row := _ASKED.get()) is not None:
        _running(app)[call_id] = row


def ended(app: Any, call_id: str) -> None:
    """The call is over."""
    _running(app).pop(call_id, None)


def report(app: Any, payload: Mapping[str, Any]) -> None:
    """Tell the page of one ``tool.call.progress``, when it asked."""
    row = _running(app).get(str(payload.get("call_id") or ""))
    at = payload.get("progress")
    if row is None or not isinstance(at, int | float):
        return
    from clio_agent.gact.views.contract import (  # noqa: PLC0415 - calls start before views do
        VIEW_TOOL_PROGRESS,
        ViewToolProgress,
    )

    total = payload.get("total")
    told = ViewToolProgress(
        opening=row[0],
        call=row[1],
        progress=float(at),
        total=float(total) if isinstance(total, int | float) else None,
        message=str(payload["progress_message"]) if payload.get("progress_message") else None,
    )
    app.state.bus.publish(
        Event(
            type=VIEW_TOOL_PROGRESS,
            session_id=GLOBAL_EVENT_STREAM,
            payload=told.encode(),
            transient=True,
        )
    )
