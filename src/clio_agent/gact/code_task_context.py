"""Which background script a call belongs to (taskable run_code CT8), kept import-light.

The permission gate reads this on every question, so it must not import the task layer
or FastMCP (``tests/test_gact/test_startup_imports.py``).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "BackgroundTask",
    "active_background_task",
    "peer_approval_scope",
    "question_cancel_token",
]


@dataclass(frozen=True)
class BackgroundTask:
    """The background script a nested call belongs to: its handle and its stop event."""

    handle: str
    stop: threading.Event
    #: Questions this task has asked the person so far (its calls that asked are recorded
    #: on their own, CT5); one cell so the frozen record can count.
    questions: list[int] = field(default_factory=lambda: [0])


#: Set in a background script's captured context, so its nested calls know their task.
_BACKGROUND_TASK: ContextVar[BackgroundTask | None] = ContextVar(
    "clio_background_task", default=None
)
_PEER_APPROVAL_STOP: ContextVar[threading.Event | None] = ContextVar(
    "clio_peer_approval_stop", default=None
)


@contextmanager
def peer_approval_scope(stopped: threading.Event) -> Iterator[None]:
    """Keep the originating peer turn's lifetime even in a late gate worker."""
    token = _PEER_APPROVAL_STOP.set(stopped)
    try:
        yield
    finally:
        _PEER_APPROVAL_STOP.reset(token)


def active_background_task() -> BackgroundTask | None:
    """The background script the current call belongs to, if any."""
    return _BACKGROUND_TASK.get()


def question_cancel_token(app: Any, session_id: str) -> threading.Event | None:
    """What ends a permission question's wait (CT8): a background script's question ends
    only when its task is cancelled, never on Stop of whatever turn the session runs
    then; a view's own call's question ends with that call's request, never with a turn
    (the event of a stopped turn stays tripped until the next turn). A peer can
    end its own turn independently of the session runner."""
    from clio_agent.gact import view_call_cancel  # noqa: PLC0415 - kept import-light

    task = _BACKGROUND_TASK.get()
    if task is not None:
        return task.stop
    if view_call_cancel.bound_here():
        return view_call_cancel.event()
    if (peer_stop := _PEER_APPROVAL_STOP.get()) is not None:
        return peer_stop
    events = getattr(app.state, "cancel_events", None) or {}
    return events.get(session_id)
