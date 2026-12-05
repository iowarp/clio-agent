"""No-progress watchdog vs. honest commitment waits (iowarp/clio-agent#1230).

The turn-level no-progress watchdog (``await_turn_work``) must not kill a turn
whose single tool call is a declared, unbounded ``wait_for_terminal``
commitment (#1225) — that is an honest wait, not a stall. It must still fire,
typed, for a turn genuinely burning wall-clock with no progress signal at all.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from clio_agent.gact.runtime.globals import _TurnTimedOut
from clio_agent.gact.turn_watchdog import await_turn_work
from clio_agent.runtime import commitment_activity


def setup_function() -> None:
    commitment_activity._INFLIGHT.clear()


def teardown_function() -> None:
    commitment_activity._INFLIGHT.clear()


class _FakeBus:
    """A bus that never publishes -- isolates the commitment-wait signal."""

    def last_publish_monotonic(self, sid: str) -> float:
        return 0.0


class TimeoutRunner:
    """The runner's timeout token: trips the turn's event, then withdraws it."""

    def __init__(self, token: threading.Event) -> None:
        self.token = token
        self.tripped: list[str] = []

    def begin_timeout_stop(self, sid: str) -> bool:
        self.tripped.append(sid)
        self.token.set()
        return True

    def end_timeout_stop(self, sid: str) -> bool:
        self.token.clear()
        return True


def _state(*, timeout_s: float, poll_s: float, sid: str = "sess-1") -> SimpleNamespace:
    token = threading.Event()
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(bus=_FakeBus(), turn_runner=TimeoutRunner(token))
        ),
        sid=sid,
        bus=_FakeBus(),
        turn_cancel_event=token,
        turn_progress_timeout_s=timeout_s,
        _watchdog_poll_s=poll_s,
    )


async def _commitment_wait(sid: str, hold_s: float) -> str:
    """Simulates tools/execution.py's commitment-tracked unbounded wait."""
    commitment_activity._INFLIGHT[sid] = 1
    try:
        await asyncio.sleep(hold_s)
    finally:
        commitment_activity._INFLIGHT.pop(sid, None)
    return "DONE"


@pytest.mark.asyncio
async def test_commitment_wait_pauses_the_ceiling_and_completes() -> None:
    """A turn whose single tool call is a commitment wait LONGER than the
    ceiling must complete instead of dying at the wall."""

    state = _state(timeout_s=0.15, poll_s=0.03)
    result = await await_turn_work(state, _commitment_wait(state.sid, 0.45))
    assert result == "DONE"
    assert not state.turn_cancel_event.is_set()


@pytest.mark.asyncio
async def test_wall_clock_outside_a_commitment_still_hits_the_ceiling() -> None:
    """No commitment in flight, no bus progress, no LM activity: the ceiling
    remains a real runaway backstop."""

    state = _state(timeout_s=0.1, poll_s=0.02)
    unwound_on_token: list[bool] = []

    async def _silent_stall() -> str:
        try:
            await asyncio.sleep(1.0)
        finally:
            unwound_on_token.append(state.turn_cancel_event.is_set())
        return "SHOULD_NOT_REACH"

    with pytest.raises(_TurnTimedOut):
        await await_turn_work(state, _silent_stall())
    # The work unwound on the turn's token; nobody stopped the turn, so the token
    # is withdrawn and the turn settles as its typed timeout, not a person's Stop.
    assert unwound_on_token == [True]
    assert state.app.state.turn_runner.tripped == ["sess-1"]
    assert not state.turn_cancel_event.is_set()


@pytest.mark.asyncio
async def test_commitment_wait_is_session_scoped() -> None:
    """A commitment wait open for a DIFFERENT session must not pause THIS
    session's watchdog (#761 defect-2 shape)."""

    state = _state(timeout_s=0.1, poll_s=0.02, sid="sess-victim")

    async def _neighbor_then_stall() -> str:
        commitment_activity._INFLIGHT["sess-other"] = 1
        try:
            await asyncio.sleep(1.0)
        finally:
            commitment_activity._INFLIGHT.pop("sess-other", None)
        return "SHOULD_NOT_REACH"

    with pytest.raises(_TurnTimedOut):
        await await_turn_work(state, _neighbor_then_stall())
