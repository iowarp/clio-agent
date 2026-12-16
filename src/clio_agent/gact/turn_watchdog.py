"""No-progress watchdog for the GACT turn engine (#767 Phase B).

Slice 5 of the ``turn.py`` decomposition: the per-turn cancel/watchdog wiring that
used to live inline in ``_run_turn_in_background`` as two closures
(``cancel_requested`` / ``_await_turn_work``) plus the cancel-event setup block
moves here as free functions taking
:class:`~clio_agent.gact.turn_state.TurnState` first (the gact seam convention).

The watchdog is behavior-preserving. It is a *no-progress* guard, not a hard wall:
``CLIO_GACT_TURN_TIMEOUT_S`` bounds the gap BETWEEN observable progress events
(bus publishes for this session + in-flight LM calls owned by this session), never
the total turn duration. A long-but-progressing turn runs to completion; only a
turn that goes silent for the whole window is wedged and aborted (see
[[clio-no-session-timeout]] and iowarp/clio-agent#761).

* :func:`make_turn_cancel_event` runs the former setup block: mints this turn's
  ``threading.Event``, registers it in ``app.state.cancel_events``, trips it if the
  session is already flagged for cancellation, and derives the progress timeout +
  poll cadence onto ``state``.
* :func:`cancel_requested` is the cooperative-cancel probe (``() -> bool`` when
  bound as ``partial(cancel_requested, state)``).
* :func:`await_turn_work` drives an awaitable as a task and polls for completion
  without ever disturbing a still-running turn, aborting only on a full silent
  window.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from clio_agent.gact._params import _gact_turn_timeout_s
from clio_agent.gact.runtime.globals import _TurnTimedOut
from clio_agent.providers.phase_bounds import consume_detached_task, teardown_timeout_s
from clio_agent.runtime.commitment_activity import (
    commitment_wait_in_flight as _commitment_wait_in_flight,
)
from clio_agent.runtime.commitment_activity import observe_completions
from clio_agent.runtime.lm_activity import lm_call_in_flight as _lm_call_in_flight
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

logger = logging.getLogger(__name__)


def make_turn_cancel_event(state: "TurnState") -> None:
    """Mint + register this turn's cancel event and derive the watchdog cadence.

    Reproduces the former inline setup block of ``_run_turn_in_background``:
    create the ``threading.Event``, register it under this session in
    ``app.state.cancel_events``, trip it immediately if the session already
    carries a cancel flag, then derive the no-progress timeout window
    (``turn_progress_timeout_s``) and the poll cadence (``_watchdog_poll_s``)
    onto ``state``.
    """

    state.turn_cancel_event = state.app.state.turn_runner.cancellation(state.sid)
    state.app.state.cancel_events[state.sid] = state.turn_cancel_event
    if state.sid in state.app.state.cancel_flags:
        state.turn_cancel_event.set()
    # No-progress watchdog, not a hard wall: CLIO_GACT_TURN_TIMEOUT_S bounds the
    # gap BETWEEN observable progress events, never the total turn duration. A
    # long-but-progressing turn (a multi-phase EarthScope pipeline: filter ->
    # stage -> profile -> plot, each emitting bus events) must run to completion;
    # only a turn that goes silent for the whole window is wedged and aborted.
    # See [[clio-no-session-timeout]].
    state.turn_progress_timeout_s = _gact_turn_timeout_s(state.app)
    # Poll the progress heartbeat on a short cadence so abort latency after the
    # turn truly wedges stays small without busy-waiting. Cap by the window so a
    # tiny configured timeout still polls at least as often.
    state._watchdog_poll_s = (
        min(2.0, state.turn_progress_timeout_s) if state.turn_progress_timeout_s > 0 else 2.0
    )


def cancel_requested(state: "TurnState") -> bool:
    """Cooperative-cancel probe: has this turn's cancel event been tripped?

    Bind as ``partial(cancel_requested, state)`` to hand a zero-arg predicate to
    ``_cancellation_checker`` / the streamed+sync forward compat shims, exactly as
    the former closure did.
    """

    return state.turn_cancel_event.is_set()


async def _retire_watchdog_task(
    state: "TurnState", task: asyncio.Task[Any], *, phase: str, reason: str
) -> bool:
    """Cancel ``task`` and await its exit up to ``teardown_timeout_s()``; detach if wedged."""
    task.cancel()
    bound_s = teardown_timeout_s()
    deadline = asyncio.get_running_loop().time() + bound_s
    while not task.done():
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            turn_id = str(getattr(state, "turn_id", "") or "")
            consume_detached_task(task)
            logger.error(
                "turn watchdog task did not retire within %.1fs; detaching "
                "reason=%s session=%s turn_id=%s phase=%s",
                bound_s,
                reason,
                state.sid,
                turn_id,
                phase,
            )
            stream_audit(
                "turn.watchdog.detached",
                session_id=state.sid,
                turn_id=turn_id,
                phase=phase,
                reason=reason,
                timeout_s=round(bound_s, 1),
            )
            return False
        try:
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if done:
                break
        except asyncio.CancelledError:
            if task.done():
                break
    if task.done() and not task.cancelled():
        with contextlib.suppress(BaseException):
            _ = task.exception()
    return True


async def await_turn_work(state: "TurnState", awaitable: Any, *, phase: str = "execute") -> Any:
    """Await turn work under the no-progress watchdog, detaching wedged workers."""

    if state.turn_progress_timeout_s <= 0:
        return await awaitable
    with observe_completions(state.sid) as completed_wait:
        return await _await_observed_work(state, awaitable, completed_wait, phase=phase)


async def _await_observed_work(
    state: "TurnState",
    awaitable: Any,
    completed_wait: Callable[[], float],
    *,
    phase: str = "execute",
) -> Any:
    """Apply the existing watchdog with active and just-completed owner waits."""
    state.bus = state.app.state.bus
    task = asyncio.ensure_future(awaitable)
    last_progress = time.monotonic()
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=state._watchdog_poll_s)
            if done:
                return task.result()
            heartbeat = max(state.bus.last_publish_monotonic(state.sid), completed_wait())
            if heartbeat > last_progress:
                last_progress = heartbeat
            if _lm_call_in_flight(state.sid):
                last_progress = time.monotonic()
            if _commitment_wait_in_flight(state.sid):
                last_progress = time.monotonic()
            if time.monotonic() - last_progress >= state.turn_progress_timeout_s:
                runner = state.app.state.turn_runner
                runner.begin_timeout_stop(state.sid)
                retired = await _retire_watchdog_task(
                    state, task, phase=phase, reason="turn_timeout_detach"
                )
                state.stopped_by_watchdog = runner.end_timeout_stop(state.sid)
                raise _TurnTimedOut(
                    state.turn_progress_timeout_s,
                    phase=phase,
                    worker_detached=not retired,
                ) from None
    except asyncio.CancelledError:
        if task.done() and not task.cancelled():
            exc = task.exception()
            if exc is None:
                return task.result()
        retired = await _retire_watchdog_task(state, task, phase=phase, reason="turn_cancel_detach")
        if retired and task.done() and not task.cancelled():
            task.result()
        raise
