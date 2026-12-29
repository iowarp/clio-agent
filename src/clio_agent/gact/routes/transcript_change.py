"""Order accepted input and command receipts with replacement of the visible transcript."""

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from weakref import WeakValueDictionary

from fastapi import FastAPI, HTTPException

from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.sessions import Session
from clio_agent.gact.transcript_file import (
    RECOVERY_UNAVAILABLE_REASON,
    TranscriptNotReadyError,
)
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


def _transcript_lock(app: FastAPI, sid: str) -> asyncio.Lock:
    """Order app-loop writers that can run even during a turn: /goal, restart recovery."""
    locks: WeakValueDictionary[str, asyncio.Lock] | None = getattr(
        app.state, "transcript_locks", None
    )
    if locks is None:
        locks = app.state.transcript_locks = WeakValueDictionary()
    return locks.setdefault(sid, asyncio.Lock())


async def drain_transcript_writers(app: FastAPI, sid: str) -> None:
    """After admission closes, wait for an already accepted control's publication."""
    async with _transcript_lock(app, sid):
        return


@asynccontextmanager
async def transcript_write_locks(app: FastAPI, session_ids: Iterable[str]) -> AsyncIterator[None]:
    """Acquire transcript locks for ``session_ids`` in sorted order to prevent deadlock."""
    ordered = sorted({sid for sid in session_ids if sid})
    async with AsyncExitStack() as stack:
        for sid in ordered:
            await stack.enter_async_context(_transcript_lock(app, sid))
        yield


async def _recovered(app: FastAPI, sid: str) -> None:
    """Wait for ``sid``'s restart recovery, moved to the front of its queue."""
    obligations = getattr(getattr(app.state, "conversations", None), "obligations", None)
    if obligations is None:
        return
    try:
        await obligations.recover_now(sid)
    except RuntimeError as exc:  # shutting down, or the store itself needs recovery
        raise TranscriptNotReadyError(
            sid,
            RECOVERY_UNAVAILABLE_REASON,
            "CLIO has not finished restoring this conversation after its restart, so it "
            "was not changed. Retry shortly.",
        ) from exc


@asynccontextmanager
async def transcript_slot(app: FastAPI, sid: str) -> AsyncIterator[None]:
    """Exclude turns, input commits and restart recovery, then drain commands.

    What is read inside stays true until the block ends: no turn starts, no input is
    accepted, and recovery (which writes the transcript under the same per-conversation
    lock) neither closes nor extends it. A conversation recovery has not reached yet is
    recovered first, so the change applies to everything the person had sent.
    """
    await _recovered(app, sid)
    runner = app.state.turn_runner
    await runner.settle_admission(sid, replace_transcript=True)
    with runner.session_change(sid, replace_transcript=True):
        async with _transcript_lock(app, sid):
            yield


@asynccontextmanager
async def transcript_change(
    app: FastAPI, sid: str, *, require_idle: bool = True
) -> AsyncIterator[Session]:
    """Only non-destructive controls can write without reserving the turn slot."""
    guard = transcript_slot(app, sid) if require_idle else _transcript_lock(app, sid)
    try:
        async with guard:
            session = app.state.sessions.get(sid)
            if session is None:
                raise session_not_found(sid)
            if app.state.turn_runner.retired(sid) or (
                require_idle
                and session.status in {"running", "stopping", "waiting_permission", "waiting_user"}
            ):
                raise TurnAdmissionError(sid)
            yield session
    except TurnAdmissionError as exc:
        raise HTTPException(
            status_code=409,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error=exc.reason,
                    message="Changing the transcript requires an idle session.",
                    details={"session_id": sid},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        ) from exc
