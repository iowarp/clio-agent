"""The wall-clock limit of a run: ``timeout_s`` on the message that starts it.

``max_turns`` and ``max_budget_usd`` (:mod:`clio_agent.gact.run_limits`) are read before
each model step. A run can also hang inside one model or tool call, so this limit is a
timer: when it fires while the run's turn is still going, the run is stopped as a Stop
with ``children: stop`` does, everything it started included, and ``run_limit_reached``
(``limit: timeout_s``) is recorded on the root session.

The clock is kept with the root session (:data:`RUN_CLOCK_KEY`) and names the assignment
its message started, so it never applies to a later run, and a turn resumed after a
server restart is still bound by it: the next model step reads it and starts the timer
again. A message that steers a running turn does not change the turn's clock.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from clio_agent.gact.unattended import LIMIT_REACHED_KEY, RUN_CLOCK_KEY

logger = logging.getLogger(__name__)

LIMIT = "timeout_s"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def current(app: Any, root: Any) -> dict[str, Any] | None:
    """The clock of the run ``root`` is on now (``None``: it has none)."""

    clock = (root.metadata or {}).get(RUN_CLOCK_KEY)
    if not isinstance(clock, dict):
        return None
    assignment = app.state.task_history.latest_assignment(root.id)
    if assignment is None or assignment.handle != clock.get("assignment"):
        return None
    return clock


def begin(app: Any, sid: str, assignment: str, timeout_s: float | None) -> dict[str, Any] | None:
    """Note that a message started ``assignment``, limited to ``timeout_s`` or not.

    Returns:
        The clock to start (:func:`arm`), or ``None`` without a limit.
    """

    session = app.state.sessions.get(sid)
    if session is None:
        return None
    metadata = session.metadata or {}
    patch: dict[str, Any] = {}
    reached = metadata.get(LIMIT_REACHED_KEY)
    if isinstance(reached, dict) and reached.get("limit") == LIMIT:
        patch[LIMIT_REACHED_KEY] = None  # an earlier run's; it does not end this one
    clock: dict[str, Any] | None = None
    if timeout_s is not None:
        clock = {
            "assignment": assignment,
            LIMIT: timeout_s,
            "deadline": (_now() + timedelta(seconds=timeout_s)).isoformat(),
        }
    if clock is not None or metadata.get(RUN_CLOCK_KEY):
        patch[RUN_CLOCK_KEY] = clock
    if patch:
        app.state.sessions.update(sid, metadata_patch=patch)
    return clock


async def start(app: Any, sid: str, assignment: str, timeout_s: float | None) -> None:
    """:func:`begin` and :func:`arm`, for a route that accepted a run's message."""

    from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415

    clock = await join_off_loop(begin, app, sid, assignment, timeout_s)
    if clock is not None:
        arm(app, sid, clock)


def remaining_s(clock: dict[str, Any]) -> float:
    """Seconds until ``clock`` runs out (negative once it has)."""

    return (datetime.fromisoformat(clock["deadline"]) - _now()).total_seconds()


def elapsed_s(clock: dict[str, Any]) -> float:
    """Seconds since the run started."""

    return round(float(clock[LIMIT]) - remaining_s(clock), 1)


def arm(app: Any, sid: str, clock: dict[str, Any]) -> None:
    """Start ``clock``'s timer unless it runs already (on the application's loop)."""

    timers = getattr(app.state, "run_clocks", None)
    if timers is None:
        timers = app.state.run_clocks = {}
    held = timers.get(sid)
    if held is not None:
        if held[0] == clock["deadline"]:
            return
        held[1].cancel()
    loop = asyncio.get_running_loop()
    timers[sid] = (
        clock["deadline"],
        loop.call_later(max(0.0, remaining_s(clock)), _fire, app, sid, clock),
    )


def rearm(app: Any, sid: str, clock: dict[str, Any]) -> None:
    """:func:`arm` from a turn's own thread: a run resumed after a restart has no timer."""

    held = (getattr(app.state, "run_clocks", None) or {}).get(sid)
    loop = getattr(app.state, "mcp_app_loop", None)
    if loop is not None and (held is None or held[0] != clock["deadline"]):
        loop.call_soon_threadsafe(arm, app, sid, clock)


def _fire(app: Any, sid: str, clock: dict[str, Any]) -> None:
    app.state.run_clocks.pop(sid, None)
    task = asyncio.get_running_loop().create_task(_expire(app, sid, clock))
    app.state.conversations.retain_control("run-clock:" + sid, task)


async def _expire(app: Any, sid: str, clock: dict[str, Any]) -> None:
    """Stop the run ``clock`` limits, if its turn is still going.

    Who started the run may keep the same limit and stop it first, so the turn can end, and
    the next run begin, while this looks. A Stop goes only to the turn that was looked at.
    """

    from clio_agent.gact.routes.session_cancellation import (  # noqa: PLC0415
        cancel_session_state_async,
    )
    from clio_agent.gact.run_limits import record_reached  # noqa: PLC0415

    def reach() -> bool:
        root = app.state.sessions.get(sid)
        if root is None or current(app, root) != clock or not app.state.turn_runner.busy(sid):
            return False  # the run is over
        record_reached(app, sid, sid, (LIMIT, float(clock[LIMIT]), elapsed_s(clock)))
        return True

    runner = app.state.turn_runner
    while True:
        turn = runner.handle(sid)
        if not await app.state.task_history.io.run(reach):
            return
        if runner.handle(sid) is turn:
            break  # nothing awaits between here and the Stop taking hold of this turn
    logger.warning(
        "run stopped reason=run_limit_reached limit=%s value=%g session=%s",
        LIMIT,
        clock[LIMIT],
        sid,
    )
    await cancel_session_state_async(app, None, sid, "stop")


def stopped_by(app: Any, sid: str) -> dict[str, Any] | None:
    """The limit record when this clock is what stopped ``sid``'s turn."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415

    root = run_root(app, sid)
    reached = (root.metadata or {}).get(LIMIT_REACHED_KEY) if root is not None else None
    if not isinstance(reached, dict) or reached.get("limit") != LIMIT:
        return None
    return dict(reached)


__all__ = [
    "LIMIT",
    "arm",
    "begin",
    "current",
    "elapsed_s",
    "rearm",
    "remaining_s",
    "start",
    "stopped_by",
]
