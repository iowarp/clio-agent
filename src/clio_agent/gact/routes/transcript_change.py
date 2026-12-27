"""Reserve the conversation while replacing its visible transcript."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.sessions import Session
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


@asynccontextmanager
async def transcript_change(app: FastAPI, sid: str) -> AsyncIterator[Session]:
    """Read the current session under the turn slot; callers join writes before release."""
    runner = app.state.turn_runner
    await runner.settle_admission(sid)
    try:
        with runner.session_change(sid):
            session = app.state.sessions.get(sid)
            if session is None:
                raise session_not_found(sid)
            if runner.retired(sid) or session.status in {
                "running",
                "stopping",
                "waiting_permission",
                "waiting_user",
            }:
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
