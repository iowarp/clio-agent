"""Order confirmed human input and its projection with deletion and transcript replacement."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException

from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Session

if TYPE_CHECKING:
    from clio_agent.gact.turn_runner import InputRefusal


class SessionInputBusy(HTTPException):
    """Temporary refusal, not a validation failure of an automatically promoted item."""

    def __init__(self, sid: str, reason: "InputRefusal") -> None:
        super().__init__(
            status_code=409,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="session_busy",
                    message=(
                        "This conversation is being deleted."
                        if reason == "session_deleting"
                        else "The conversation transcript is changing. Retry when it finishes."
                    ),
                    details={"session_id": sid, "reason": reason},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )


def _recipient(app: FastAPI, sid: str, refusal: "InputRefusal | None") -> Session:
    session = app.state.sessions.get(sid)
    if session is None:
        raise session_not_found(sid)
    if refusal is not None:
        raise SessionInputBusy(sid, refusal)
    return session


def require_input_session(app: FastAPI, sid: str) -> Session:
    """Refuse unavailable recipients before expensive preparation, without reserving them."""
    return _recipient(app, sid, "session_deleting" if app.state.turn_runner.retired(sid) else None)


@contextmanager
def message_commit(app: FastAPI, sid: str) -> Iterator[Session]:
    """Recheck the row inside the writer, including replay and direct producers."""
    with app.state.turn_runner.input_commit(sid) as refusal:
        yield _recipient(app, sid, refusal)
