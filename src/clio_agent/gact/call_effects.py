"""What a tool call changes outside its own result.

Before a write runs, its file's previous content is kept (``pop_previous_content``);
once it completes, the file change is recorded with its undo state (:mod:`file_changes`), and a
row for a plugin's view (``_meta["ai.iowarp.clio/ui_event"]``) is said on the conversation's
stream, so that a view of those rows reads them again.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.file_changes import (
    PreviousContent,
    pop_previous_content,
    record_file_change,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

#: What a conversation's stream says when a call gave rows for a plugin's view by name.
VIEW_ROWS_EVENT = "call.view_rows"


def notify_view_rows(app: "FastAPI", sid: str, result: Any) -> str | None:
    """Say on the streams of ``sid`` and of the conversation it works for that a view's rows
    changed; the view's name, or ``None``."""

    from clio_agent.gact.events import Event  # noqa: PLC0415

    event = result.get("uiEvent") if isinstance(result, Mapping) else None
    view = str(event.get("view") or "") if isinstance(event, Mapping) else ""
    bus = getattr(app.state, "bus", None)
    if not view or not sid or bus is None:
        return None
    root = app.state.task_history.index.session_root(sid)
    for reader in dict.fromkeys((sid, root)):
        bus.publish(
            Event(
                type=VIEW_ROWS_EVENT, session_id=reader, payload={"view": view, "session_id": sid}
            )
        )
    return view


def effects_result(result: Any) -> tuple[PreviousContent | None, Any]:
    """The previous content and the whole result for a completed call's effects.

    The observer's ``result`` is the bounded record (large results become a head and a
    file); a write's change record must be read whole, so it comes from the result kept
    before bounding. The previous content is taken off both copies: it never reaches a
    wire event, the ledger or the trace.
    """

    from clio_agent.tools.tool_observation import WHOLE_RESULT  # noqa: PLC0415

    whole = WHOLE_RESULT.get()
    whole = result if whole is None else whole
    previous = pop_previous_content(whole)
    if whole is not result:
        previous = pop_previous_content(result) or previous
    return previous, whole


def record_call_effects(
    app: "FastAPI",
    sid: str,
    name: str,
    call_id: str,
    error: str | None,
    result: Any,
    previous: PreviousContent | None,
    agent_id: str = "",
) -> None:
    """Record a completed call's file change and announce a record row it carried."""

    record_file_change(app, sid, name, call_id, error, result, previous, agent_id)
    if error is None:
        notify_view_rows(app, sid, result)


__all__ = [
    "VIEW_ROWS_EVENT",
    "effects_result",
    "notify_view_rows",
    "pop_previous_content",
    "record_call_effects",
]
