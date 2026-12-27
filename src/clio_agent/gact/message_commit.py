"""Order confirmed human input and its projection with conversation deletion."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI, HTTPException

from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Session


class SessionDeleting(HTTPException):
    """Temporary refusal, not a validation failure of an automatically promoted item."""

    def __init__(self, sid: str) -> None:
        super().__init__(
            status_code=409,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="session_busy",
                    message="This conversation is being deleted.",
                    details={"session_id": sid, "reason": "session_deleting"},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )


def _recipient(app: FastAPI, sid: str, *, admitted: bool) -> Session:
    session = app.state.sessions.get(sid)
    if session is None:
        raise session_not_found(sid)
    if not admitted:
        raise SessionDeleting(sid)
    return session


def require_input_session(app: FastAPI, sid: str) -> Session:
    """Refuse unavailable recipients before expensive preparation, without reserving them."""
    return _recipient(app, sid, admitted=not app.state.turn_runner.retired(sid))


@contextmanager
def message_commit(app: FastAPI, sid: str) -> Iterator[Session]:
    """Recheck the row inside the writer, including replay and direct producers."""
    with app.state.turn_runner.input_commit(sid) as admitted:
        yield _recipient(app, sid, admitted=admitted)
