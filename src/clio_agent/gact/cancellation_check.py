"""Cancellation checks shared by the GACT tool-execution boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from clio_agent.gact import context as _ctx
from clio_agent.gact import view_call_cancel
from clio_agent.gact.runtime.globals import _resolve_tool_session

if TYPE_CHECKING:
    from fastapi import FastAPI


def make_cancellation_checker(app: "FastAPI") -> Callable[[], bool]:
    """Build a checker for cancellation of the active GACT session.

    A running call asks this every 50 ms, so it reads the session id from the call's
    context without loading the session: with many calls in flight, loading it took
    the session store's lock thousands of times a second. Only an out-of-band call
    with no session in its context resolves one. A view's call outside a turn is
    cancelled through its own request-bound event (:mod:`clio_agent.gact.view_call_cancel`)
    and never by the session's turn (:func:`call_cancel_requested`).
    """

    def check() -> bool:
        if view_call_cancel.bound_here():
            return view_call_cancel.requested()
        sid = _ctx.active_tool_session_id().strip() or _resolve_tool_session(app)[0]
        return call_cancel_requested(app, sid)

    def cause() -> str:
        # Why a cancelled call was cancelled: the service stopping, or the person.
        from clio_agent.gact.runtime.turn_cancellation_info import (  # noqa: PLC0415
            turn_cancelled_by_shutdown,
        )

        return "server_shutdown" if turn_cancelled_by_shutdown(app) else ""

    check.cause = cause  # type: ignore[attr-defined]  # read by tools.foreground_cancellation
    return check


def call_cancel_requested(app: Any, sid: str) -> bool:
    """Whether the call running in this context was cancelled.

    A view's own call (``tools/call``, a resource read, a reopen) belongs to the view,
    not to a turn: only its request-bound event cancels it. The session's cancel event
    of a stopped turn stays tripped until the next turn replaces it (the turn's own
    outliving calls read it), so a view call that read it failed every call it made
    after a Stop (seen live: 500s on ``tools/call`` until the next turn).
    """
    if view_call_cancel.bound_here():
        return view_call_cancel.requested()
    state = getattr(app, "state", None)
    if state is None or not sid:
        return False
    event = getattr(state, "cancel_events", {}).get(sid)
    return bool(event is not None and event.is_set()) or sid in getattr(state, "cancel_flags", ())


def turn_stop_requested(app: Any, sid: str) -> bool:
    """Whether ``sid``'s turn was stopped (Stop, a cancelled assignment), not by shutdown.

    A shutdown keeps its own semantics: the restart recovers the calls in flight. A
    view's own call is never the turn's, so a stopped turn never cuts it off.
    """
    state = getattr(app, "state", None)
    if view_call_cancel.bound_here() or state is None or not sid:
        return False
    from clio_agent.gact.runtime.turn_cancellation_info import (  # noqa: PLC0415
        turn_cancelled_by_shutdown,
    )

    if turn_cancelled_by_shutdown(app):
        return False
    event = getattr(state, "cancel_events", {}).get(sid)
    if (event is not None and event.is_set()) or sid in getattr(state, "cancel_flags", ()):
        return True
    runner = getattr(state, "turn_runner", None)
    return bool(runner is not None and runner.stop_requested(sid))
