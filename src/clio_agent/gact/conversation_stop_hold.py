"""After "Stop everything", the conversation stays stopped until the person writes.

Found live (FQ12, a conversation resumed after a restart): each "Stop everything" cancelled
the running shell command, and the cancellation's own notices (the task's outcome and the
person's intervention) woke the agent, which started a new turn ("the build command was
cancelled when you stopped the conversation, so I'll check what state it left") and a new
command. The person had stopped everything; the conversation went on by itself.

``stop`` marks the session. While the mark stands, mail other than the person's own message
does not start a turn; it waits and is delivered with the person's next message, so the
agent still learns what the stop ended. The person's message clears the mark, and so does
the person restarting or resuming work in the conversation (``resume``): the work they start
again reports back. "Stop reply only" does not mark: the work it leaves running reports back
as it always did.
"""

from __future__ import annotations

import threading
import weakref
from typing import Any

from clio_agent.arc.task_types import MailItem
from clio_agent.gact.native_work import now

#: Session metadata key holding when the person stopped everything ("" when not stopped).
STOPPED_KEY = "stopped_everything_at"


class _SessionHoldState:
    __slots__ = ("lock", "resume_seq")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.resume_seq = 0


_META_LOCK = threading.Lock()
_STORE_STATES: weakref.WeakKeyDictionary[Any, dict[str, _SessionHoldState]] = (
    weakref.WeakKeyDictionary()
)
_FALLBACK_STATES: dict[int, dict[str, _SessionHoldState]] = {}


def _session_state(sessions: Any, sid: str) -> _SessionHoldState:
    with _META_LOCK:
        try:
            by_sid = _STORE_STATES.get(sessions)
            if by_sid is None:
                by_sid = {}
                _STORE_STATES[sessions] = by_sid
        except TypeError:
            by_sid = _FALLBACK_STATES.setdefault(id(sessions), {})
        state = by_sid.get(sid)
        if state is None:
            state = _SessionHoldState()
            by_sid[sid] = state
        return state


def capture_resume_token(sessions: Any, sid: str) -> int:
    """Capture the current per-session explicit-resume sequence without blocking on store I/O."""
    state = _session_state(sessions, sid)
    with _META_LOCK:
        return state.resume_seq


def resumed_since(sessions: Any, sid: str, token: int) -> bool:
    """Whether an explicit resume/restart occurred for ``sid`` after ``token`` was captured."""
    state = _session_state(sessions, sid)
    with _META_LOCK:
        return state.resume_seq != token


def stop(
    sessions: Any,
    sid: str,
    *,
    expected_resume_token: int | None = None,
) -> bool:
    """Mark ``sid`` stopped by the person ("Stop everything").

    When ``expected_resume_token`` is supplied, refuses to arm the hold if a later
    explicit resume/restart advanced the per-session resume sequence after this Stop
    entered.
    """
    state = _session_state(sessions, sid)
    with state.lock:
        if expected_resume_token is not None:
            with _META_LOCK:
                if state.resume_seq != expected_resume_token:
                    return False
        sessions.update(sid, metadata_patch={STOPPED_KEY: now()})
        return True


def resume(sessions: Any, sid: str) -> int:
    """End the stop of ``sid``: the person restarted or resumed work, so its results wake it.

    Advances the per-session resume sequence even when ``STOPPED_KEY`` is not yet stamped so
    an earlier in-flight Stop cannot arm the hold after this explicit resume succeeded.
    """
    state = _session_state(sessions, sid)
    with state.lock:
        with _META_LOCK:
            state.resume_seq += 1
            seq = state.resume_seq
        session = sessions.get(sid)
        if session is not None and session.metadata.get(STOPPED_KEY):
            sessions.update(sid, metadata_patch={STOPPED_KEY: ""})
        return seq


def holds(sessions: Any, history: Any, sid: str, item: MailItem) -> bool:
    """Whether ``item`` waits for the person: the session is stopped, the item is not the
    person's message, and no message of the person's is pending to carry it.

    The person's own message clears the stop (it is delivered, with what waited)."""
    session = sessions.get(sid)
    if session is None or not session.metadata.get(STOPPED_KEY):
        return False
    if item.kind == "human":
        state = _session_state(sessions, sid)
        with state.lock:
            with _META_LOCK:
                state.resume_seq += 1
            current = sessions.get(sid)
            if current is not None and current.metadata.get(STOPPED_KEY):
                sessions.update(sid, metadata_patch={STOPPED_KEY: ""})
        return False
    return not any(pending.kind == "human" for pending in history.pending_mail(sid))
