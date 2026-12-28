"""Move a user conversation to another workspace: ``POST /v1/sessions/{sid}/move``.

Contract (the gact-tui "Move to › Conversations / <workspace>" action):

* body ``{"workspace_id": "<target>"}``; a missing or empty id is 422 ``validation_error``;
* 404 ``not_found`` for an unknown session or target workspace;
* 409 ``move_not_allowed`` for a session a person cannot move on its own (delegated
  agent sessions and side sessions move with their conversation);
* 200 unchanged when the session and all its owned sessions are already in the target;
* 409 ``session_has_active_work`` while a turn runs or tasks are active in the
  conversation or a session it owns (the session-delete guard);
* 409 ``session_move_tool_output_relocate_failed`` before the move if saved
  output conflicts with destination files or cannot be safely transferred;
* 503 ``session_move_write_failed`` if the family could not be confirmed in storage;
* 200 with the moved session, same id, in the v2/v3 projection; ``session.updated``
  is published for it and for each owned session that moved with it.

What moves and what stays is documented in :mod:`clio_agent.gact.session_move`.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import ExitStack
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from clio_agent.gact.events import Event
from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.gact.protocol_v3 import project_for_request, session_to_v3
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.session_move import (
    MOVABLE_KINDS,
    TOOL_OUTPUT_RELOCATE_FAILED_REASON,
    ToolOutputMoveError,
    active_work,
    move_session,
    needs_move,
    owned_sessions,
)
from clio_agent.gact.session_records import SessionMoveWriteError
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, MoveSessionRequest, Session

logger = logging.getLogger(__name__)

__all__ = ["register_session_move_route"]

# How long a move waits for an admission check (no turn admitted) to release the slot.
_ADMISSION_SETTLE_S = 10.0


def _error(status: int, code: str, message: str, details: dict, recoverable: bool) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, details=details, recoverable=recoverable)
        ).model_dump(exclude_none=True),
    )


def _active_work_error(sid: str, busy: dict[str, list[str]]) -> HTTPException:
    return _error(
        409,
        "session_has_active_work",
        "Cancel and settle active work before moving this conversation.",
        {
            "session_id": sid,
            "busy_session_ids": sorted(busy),
            "handles": sorted({handle for handles in busy.values() for handle in handles}),
        },
        True,
    )


def _write_error(sid: str, target: str, exc: SessionMoveWriteError) -> HTTPException:
    logger.warning("session_move_write_failed session=%s target=%s", sid, target, exc_info=exc)
    return _error(
        503,
        "session_move_write_failed",
        "Could not confirm the conversation move. Retry when storage is available.",
        {"session_id": sid, "workspace_id": target, "restore_unconfirmed": exc.restore_unconfirmed},
        True,
    )


class _SessionMissingError(Exception):
    pass


class _WorkspaceMissingError(Exception):
    pass


class _MoveNotAllowedError(Exception):
    def __init__(self, kind: str) -> None:
        self.kind = kind


def _load_move_family(app: Any, sid: str, target: str) -> tuple[Any, list[Any], bool]:
    """Read session, target workspace, owned family, and move necessity off the event loop."""
    sess = app.state.sessions.get(sid)
    if sess is None:
        raise _SessionMissingError
    if app.state.workspaces.get(target) is None:
        raise _WorkspaceMissingError
    kind = session_kind(sess)
    if kind not in MOVABLE_KINDS:
        raise _MoveNotAllowedError(kind)
    owned = owned_sessions(app, sid)
    rows = [sess, *owned]
    should_move = any(needs_move(app, row, target) for row in rows)
    return sess, owned, should_move


def _translate_preflight_error(sid: str, target: str, exc: Exception) -> HTTPException:
    if isinstance(exc, _SessionMissingError):
        return session_not_found(sid)
    if isinstance(exc, _WorkspaceMissingError):
        return _error(
            404,
            "not_found",
            f"workspace not found: {target}",
            {"workspace_id": target},
            False,
        )
    if isinstance(exc, _MoveNotAllowedError):
        return _error(
            409,
            "move_not_allowed",
            "Only conversations and user branches can be moved. "
            "Move the conversation that owns this session instead.",
            {"session_id": sid, "session_kind": exc.kind},
            False,
        )
    if isinstance(exc, SessionMoveWriteError):
        return _write_error(sid, target, exc)
    raise exc


def register_session_move_route(app: FastAPI) -> None:
    """Register ``POST /v1/sessions/{sid}/move``."""

    @app.post("/v1/sessions/{sid}/move", response_model=Session)
    async def move_session_route(
        sid: str, req: MoveSessionRequest, request: Request
    ) -> Session | JSONResponse:
        """Move a conversation (and the sessions it owns) to another workspace."""
        target = req.workspace_id
        try:
            sess, owned, should_move = await run_off_loop(_load_move_family, app, sid, target)
        except (
            _SessionMissingError,
            _WorkspaceMissingError,
            _MoveNotAllowedError,
            SessionMoveWriteError,
        ) as exc:
            raise _translate_preflight_error(sid, target, exc) from exc
        if should_move:
            rows = [sess, *owned]
            runner = getattr(app.state, "turn_runner", None)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _ADMISSION_SETTLE_S
            result = None
            with ExitStack() as slots:
                for attempt in range(3):
                    if runner is not None:
                        # The previous change's release starts an admission check; it holds
                        # the slot without running anything, so wait it out, not refuse.
                        for row in rows:
                            await runner.settle_admission(row.id, max(0.0, deadline - loop.time()))
                    busy = await run_off_loop(active_work, app, rows)
                    if busy:
                        raise _active_work_error(sid, busy)
                    if runner is not None:
                        from clio_agent.gact.turn_runner import TurnAdmissionError  # noqa: PLC0415

                        try:
                            for row in rows:
                                slots.enter_context(runner.session_change(row.id))
                        except TurnAdmissionError as exc:
                            slots.close()
                            if attempt < 2 and not runner.working(exc.session_id):
                                continue  # a new admission check began; settle and retry
                            raise _active_work_error(sid, {exc.session_id: []}) from exc
                    locked_ids = tuple(row.id for row in rows)

                    def _confirm_locked(
                        expected_ids: tuple[str, ...] = locked_ids,
                    ) -> tuple[Any, list[Any], bool, dict[str, list[str]]]:
                        fresh_sess, fresh_owned, fresh_should = _load_move_family(app, sid, target)
                        fresh_rows = [fresh_sess, *fresh_owned]
                        if tuple(row.id for row in fresh_rows) != expected_ids:
                            return fresh_sess, fresh_owned, fresh_should, {}
                        if not fresh_should:
                            return fresh_sess, fresh_owned, False, {}
                        fresh_busy = {
                            key: handles
                            for key, handles in active_work(app, fresh_rows).items()
                            if handles
                        }
                        return fresh_sess, fresh_owned, True, fresh_busy

                    # Re-confirm family membership and active work once slots are held.
                    try:
                        sess, owned, should_move, busy = await run_off_loop(_confirm_locked)
                    except (
                        _SessionMissingError,
                        _WorkspaceMissingError,
                        _MoveNotAllowedError,
                        SessionMoveWriteError,
                    ) as exc:
                        raise _translate_preflight_error(sid, target, exc) from exc
                    fresh_rows = [sess, *owned]
                    if tuple(row.id for row in fresh_rows) != locked_ids:
                        slots.close()
                        rows = fresh_rows
                        if not should_move:
                            break
                        if attempt < 2:
                            continue
                        changed = sorted({row.id for row in fresh_rows} ^ set(locked_ids)) or [sid]
                        raise _active_work_error(sid, {item: [] for item in changed})
                    if not should_move:
                        break
                    if busy:
                        raise _active_work_error(sid, busy)
                    break
                if should_move:
                    try:
                        result = await join_off_loop(move_session, app, sess, target, owned)
                    except SessionMoveWriteError as exc:
                        raise _write_error(sid, target, exc) from exc
                    except ToolOutputMoveError as exc:
                        raise _error(
                            409,
                            TOOL_OUTPUT_RELOCATE_FAILED_REASON,
                            "Could not move saved tool output safely. Check for conflicting files or storage errors.",
                            {"session_id": sid, "workspace_id": target},
                            True,
                        ) from exc
            if result is not None:
                sess = result.session
                for row in result.moved:
                    app.state.bus.publish(
                        Event(
                            type="session.updated",
                            session_id=row.id,
                            payload=Session(**row.to_wire()).model_dump(exclude_none=True),
                        )
                    )
        moved = sess
        return project_for_request(
            request,
            v3=lambda: JSONResponse(content=session_to_v3(moved)),
            v2=lambda: Session(**moved.to_wire()),
        )
