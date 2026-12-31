"""What a session's record says about its run: the trace of ARC's ``_events`` log, the timeline,
and what the behaviors of its plugins did."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import FastAPI, HTTPException, Query

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.plugin_activity import READ_EVENTS, build_activity
from clio_agent.gact.semantic_events import semantic_event_from_events_content
from clio_agent.gact.transcript_reads import live_assistant_message, session_messages
from clio_agent.gact.turn_timeline import build_timeline
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _session_not_found(sid: str) -> HTTPException:
    """Build the shared typed session-not-found response.

    Args:
        sid: Missing session identifier.

    Returns:
        A structured HTTP 404 exception.
    """
    return HTTPException(
        status_code=404,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
                recoverable=False,
            )
        ).model_dump(exclude_none=True),
    )


def _arc_unavailable(sid: str) -> HTTPException:
    """Build the established typed ARC-unavailable degradation.

    Args:
        sid: Session whose trace could not be read.

    Returns:
        A structured recoverable HTTP 503 exception.
    """
    return HTTPException(
        status_code=503,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="arc_unavailable",
                message="ARC memory is not enabled for this deployment",
                details={"session_id": sid},
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def _in_scope(event_type: str, scope: str) -> bool:
    """Match an event against a dotted semantic namespace.

    Args:
        event_type: Semantic event type from the canonical log.
        scope: Optional exact event type or dotted-prefix namespace.

    Returns:
        Whether the event belongs to the requested scope.
    """
    normalized = scope.strip().rstrip(".")
    return not normalized or event_type == normalized or event_type.startswith(f"{normalized}.")


def _model_call_events(app: FastAPI, sid: str) -> list[dict[str, Any]] | None:
    """The session's ``lm.call`` events, or ``None`` when no trace is kept."""
    from clio_agent.gact.task_event_merge import session_log_segments  # noqa: PLC0415

    live = getattr(getattr(app.state, "arc", None), "_live", None)
    if not callable(getattr(live, "iter_session_event_segments", None)):
        return None
    return [
        {**segment.content, "turn_id": str(segment.turn_id or "")}
        for segment in session_log_segments(app.state.arc, sid)
        if segment.content.get("event_type") == "lm.call"
    ]


def _activity_events(app: FastAPI, sid: str) -> list[dict[str, Any]]:
    """The events Plugin activity is read from, of ``sid`` and every subagent below it."""
    children = app.state.sessions.child_ids_by_parent()
    found: list[dict[str, Any]] = []
    waiting, seen = [sid], set()
    while waiting:
        current = waiting.pop()
        if current in seen:
            continue
        seen.add(current)
        waiting += children.get(current, [])
        for segment in app.state.arc._live.iter_session_event_segments(current):
            if segment.content.get("event_type") in READ_EVENTS:
                row = {"event_id": str(getattr(segment, "id", "") or ""), **segment.content}
                found.append({**row, "session_id": current})
    return found


def register_trace_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the semantic trace route and the timeline route.

    Args:
        app: GACT FastAPI application receiving the route.
        deps: Shared route dependencies; unused by this read-only concern.
    """
    del deps

    @app.get("/v1/sessions/{sid}/trace")
    async def get_session_trace(
        sid: str,
        limit: Annotated[int, Query(ge=1, le=2000)] = 500,
        scope: str = "",
    ) -> dict[str, list[dict[str, Any]]]:
        """Return the newest bounded semantic events in oldest-first order.

        Args:
            sid: Session whose canonical ARC log is read.
            limit: Maximum number of latest matching events to return.
            scope: Optional exact or dotted-prefix event-type namespace.

        Returns:
            An events envelope shaped like semantic-event SSE payloads.
        """
        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        arc = getattr(app.state, "arc", None)
        live = getattr(arc, "_live", None)
        iterator = getattr(live, "iter_session_event_segments", None)
        if arc is None or not callable(iterator):
            raise _arc_unavailable(sid)

        from clio_agent.gact.task_event_merge import session_log_segments  # noqa: PLC0415

        events: list[dict[str, Any]] = []
        for segment in session_log_segments(arc, sid):  # task events live in their lane
            event = semantic_event_from_events_content(
                segment.content,
                session_id=sid,
                turn_id=str(segment.turn_id or ""),
                event_id=str(getattr(segment, "id", "") or ""),
            )
            if _in_scope(event.event_type, scope):
                events.append(event.to_dict())
        return {"events": events[-limit:]}

    @app.get("/v1/sessions/{sid}/plugin-activity")
    async def get_plugin_activity(
        sid: str, limit: Annotated[int, Query(ge=1, le=1000)] = 200
    ) -> dict[str, Any]:
        """What the behaviors of the conversation's plugins did in it, the newest first.

        Its subagents are among it, each row with its own ``session_id``
        (:func:`clio_agent.gact.plugin_activity.build_activity`). The behaviors themselves and
        their modes are ``GET /v1/hooks?session_id=``.

        Args:
            sid: The conversation.
            limit: The most rows; ``total`` says how many there are.
        """
        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        live = getattr(getattr(app.state, "arc", None), "_live", None)
        if not callable(getattr(live, "iter_session_event_segments", None)):
            raise _arc_unavailable(sid)

        def read() -> dict[str, Any]:
            return {"session_id": sid, **build_activity(_activity_events(app, sid), limit=limit)}

        return await run_off_loop(read)

    @app.get("/v1/sessions/{sid}/timeline")
    async def get_session_timeline(sid: str) -> dict[str, Any]:
        """Where the time of each turn went, and what the model wrote twice.

        Built from the session's messages and the model calls of its trace
        (:func:`clio_agent.gact.turn_timeline.build_timeline`), a running turn included.
        ``model_calls`` is ``"unavailable"`` when this server keeps no trace: the model's
        time is then the gap in front of each step. ``children`` names the sessions of its
        subagents, each with a timeline of its own.

        Args:
            sid: Session to lay out.
        """
        sessions = app.state.sessions
        if sessions.get(sid) is None:
            raise _session_not_found(sid)
        messages = await session_messages(app, sid)
        live = live_assistant_message(app, sid)
        if live is not None:
            messages = [*(row for row in messages if row.id != live.id), live]

        def read() -> dict[str, Any]:
            events = _model_call_events(app, sid)
            timeline = build_timeline([row.model_dump() for row in messages], events or ())
            rows = (sessions.get(child) for child in sessions.child_ids_by_parent().get(sid, []))
            return {
                "session_id": sid,
                "model_calls": "unavailable" if events is None else "recorded",
                **timeline,
                "children": [
                    {
                        "session_id": row.id,
                        "title": row.title,
                        "status": row.status,
                        "started_at": row.created_at,
                    }
                    for row in rows
                    if row is not None
                ],
            }

        return await run_off_loop(read)
