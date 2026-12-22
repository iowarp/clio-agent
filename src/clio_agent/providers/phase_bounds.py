"""Shared provider phase and teardown bounds across transports.

Every provider interaction has phases outside token streaming itself -- starting or
attaching the runtime, opening a session, configuring tools, sending the prompt,
answering tool calls, aborting an active turn, and stopping the runtime. An
unbounded await in any of those phases wedges the turn forever if the child
runtime or socket stops answering after accepting the connection.

This module provides one shared, config-driven discipline for all providers:

* :func:`await_provider_phase` bounds pre-stream and mid-turn RPC phases on the
  existing ``limits.lm_stall_wait_s`` / ``limits.lm_stream_silence_s`` ladder,
  running optional liveness pings between slices and racing an ``abandon`` signal;
* :func:`await_bounded_teardown` bounds ``abort`` / ``disconnect`` / ``stop``
  calls by :func:`teardown_timeout_s` (derived from
  ``arc.liveness.stop_no_progress_s`` and the active stall bounds), detaching
  any wedged coroutine cleanly without leaking unretrieved task exceptions;
* :func:`kill_owned_client_process_tree` terminates a wedged SDK client's child
  process tree by its owned PID when cooperative ``stop`` / ``force_stop`` fails
  or times out.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import threading
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import psutil

from clio_agent.arc.runtime_stop import stop_no_progress_s
from clio_agent.providers.stream_stall import (
    StreamSilence,
    stall_first_wait_s,
    stall_waits,
    stream_silence_limit_s,
)
from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)

T = TypeVar("T")

PHASE_TIMEOUT_REASON = "provider_phase_timeout"
PHASE_UNRESPONSIVE_REASON = "provider_phase_unresponsive"
TEARDOWN_TIMEOUT_REASON = "provider_teardown_timeout"
TEARDOWN_FAILED_REASON = "provider_teardown_failed"

PHASE_LABELS: dict[str, str] = {
    "setup": "preparing the turn and its tools",
    "connect": "starting the model runtime",
    "open_session": "opening the provider session",
    "configure_tools": "configuring session tools",
    "send": "sending the prompt to the model",
    "answer_tools": "delivering tool results to the model",
    "stream": "streaming the model response",
    "abort": "stopping the active provider call",
    "shutdown": "stopping the provider runtime",
}


def phase_label(phase: str) -> str:
    """Return a plain-language description of ``phase`` for user-facing errors."""
    return PHASE_LABELS.get(phase, f"running provider phase {phase!r}")


def bounded_phase_slices(
    first_wait_s: float | None = None,
    limit_s: float | None = None,
) -> tuple[list[float], float]:
    """Finite wait slices summing to ``limit_s`` along :func:`stall_waits`."""
    first = (
        stall_first_wait_s() if first_wait_s is None or first_wait_s <= 0 else float(first_wait_s)
    )
    ceiling = stream_silence_limit_s() if limit_s is None or limit_s <= 0 else float(limit_s)
    slices: list[float] = []
    remaining = ceiling
    for step in stall_waits(first):
        if remaining <= 1e-9:
            break
        chunk = min(step, remaining)
        slices.append(chunk)
        remaining -= chunk
    if not slices:
        slices.append(max(0.01, ceiling))
    return slices, ceiling


def teardown_timeout_s() -> float:
    """Bound for cooperative abort, disconnect, stop, and worker retirement.

    Uses ``arc.liveness.stop_no_progress_s`` (15 s default) capped by the active
    LM stall/silence bounds so tightened runtime/test configurations scale down
    automatically without introducing another config key.
    """
    return max(
        0.25,
        min(
            float(stop_no_progress_s()),
            float(stall_first_wait_s()),
            float(stream_silence_limit_s()),
        ),
    )


def consume_detached_task(task: asyncio.Future[Any]) -> None:
    """Consume any late exception from a cancelled/detached task so asyncio stays clean."""
    if task.cancelled():
        return
    with contextlib.suppress(BaseException):
        _ = task.exception()


class PhaseAbandonedError(RuntimeError):
    """Raised when an in-flight provider phase is abandoned by session cancel/abort."""

    def __init__(self, provider_id: str, phase: str) -> None:
        super().__init__(f"{provider_id} {phase} abandoned by cancellation")
        self.provider_id = provider_id
        self.phase = phase


class ProviderPhaseTimeout(TimeoutError):
    """A non-stream provider phase made no progress within its silence budget."""

    def __init__(
        self,
        *,
        provider_id: str,
        phase: str,
        silent_s: float,
        limit_s: float,
        ping_failed: bool = False,
        detail: str = "",
        diagnostic: str = "",
    ) -> None:
        self.provider_id = provider_id
        self.phase = phase
        self.silent_s = silent_s
        self.limit_s = limit_s
        self.ping_failed = ping_failed
        self.detail = detail
        self.diagnostic = diagnostic
        action = phase_label(phase)
        msg = f"{provider_id} timed out after {silent_s:g}s (limit {limit_s:g}s) while {action}"
        if detail:
            msg = f"{msg}: {detail}"
        if diagnostic:
            msg = f"{msg} ({diagnostic})"
        super().__init__(msg)

    def user_message(self, label: str) -> str:
        """Plain sentence in CLIO's own words for the conversation error banner."""
        action = phase_label(self.phase)
        if self.detail:
            return (
                f"{label}: The model runtime stopped responding after {self.silent_s:g}s "
                f"while {action}."
            )
        return f"{label}: Timed out after {self.silent_s:g}s while {action}."


def _is_abandoned(abandon: asyncio.Event | threading.Event | None) -> bool:
    return abandon is not None and abandon.is_set()


async def _cancel_and_detach(task: asyncio.Task[Any], *, grace_s: float) -> bool:
    """Cancel ``task`` and wait up to ``grace_s``; attach exception consumer if wedged."""
    if task.done():
        consume_detached_task(task)
        return True
    task.cancel()
    task.add_done_callback(consume_detached_task)
    if grace_s > 0:
        done, _ = await asyncio.wait({task}, timeout=grace_s)
        if done:
            return True
    return task.done()


async def _wait_slice(
    task: asyncio.Task[T],
    *,
    wait_s: float,
    abandon: asyncio.Event | threading.Event | None,
) -> str:
    """Wait one slice for ``task`` or ``abandon``; return ``'done'``, ``'abandoned'``, or ``'timeout'``."""
    if isinstance(abandon, asyncio.Event):
        if abandon.is_set():
            return "abandoned"
        abandon_waiter = asyncio.create_task(abandon.wait())
        try:
            done, _ = await asyncio.wait(
                {task, abandon_waiter},
                timeout=wait_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                return "done"
            if abandon_waiter in done or abandon.is_set():
                return "abandoned"
            return "timeout"
        finally:
            if not abandon_waiter.done():
                abandon_waiter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await abandon_waiter
    if isinstance(abandon, threading.Event):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        while True:
            if abandon.is_set():
                return "abandoned"
            remaining = deadline - loop.time()
            if remaining <= 0:
                return "timeout"
            done, _ = await asyncio.wait({task}, timeout=min(remaining, 0.1))
            if task in done:
                return "done"
    done, _ = await asyncio.wait({task}, timeout=wait_s)
    return "done" if task in done else "timeout"


async def await_provider_phase(
    coro: Awaitable[T],
    *,
    provider_id: str,
    phase: str,
    session_id: str = "",
    first_wait_s: float | None = None,
    limit_s: float | None = None,
    abandon: asyncio.Event | threading.Event | None = None,
    ping: Callable[[], Awaitable[Any]] | None = None,
    on_stall: Callable[[StreamSilence], None] | None = None,
    diagnostic_fn: Callable[[], str] | None = None,
) -> T:
    """Await one provider RPC/lifecycle phase under the configured stall/silence ladder."""
    if _is_abandoned(abandon):
        if inspect.iscoroutine(coro):
            coro.close()
        raise PhaseAbandonedError(provider_id, phase)

    waits, effective_limit = bounded_phase_slices(first_wait_s, limit_s)
    task: asyncio.Task[T] = asyncio.ensure_future(coro)
    silent_s = 0.0
    grace_s = min(0.25, teardown_timeout_s())

    try:
        for index, wait_s in enumerate(waits):
            outcome = await _wait_slice(task, wait_s=wait_s, abandon=abandon)
            if outcome == "done":
                return task.result()
            if outcome == "abandoned":
                retired = await _cancel_and_detach(task, grace_s=grace_s)
                if not retired:
                    stream_audit(
                        "lm.phase.abandoned_detached",
                        session_id=session_id,
                        provider=provider_id,
                        phase=phase,
                    )
                raise PhaseAbandonedError(provider_id, phase)

            silent_s += wait_s
            if index + 1 < len(waits):
                next_wait_s = waits[index + 1]
                stream_audit(
                    "lm.phase.stalled",
                    session_id=session_id,
                    provider=provider_id,
                    phase=phase,
                    silent_s=round(silent_s, 3),
                    limit_s=effective_limit,
                )
                logger.warning(
                    "provider phase silent reason=%s provider=%s phase=%s session=%s silent_s=%.1f limit_s=%.1f",
                    PHASE_TIMEOUT_REASON,
                    provider_id,
                    phase,
                    session_id or "-",
                    silent_s,
                    effective_limit,
                )
                if on_stall is not None:
                    on_stall(StreamSilence(silent_s=silent_s, next_wait_s=next_wait_s))
                if ping is not None:
                    ping_bound = min(wait_s, teardown_timeout_s())
                    ok, ping_err = await await_bounded_teardown(
                        ping(),
                        provider_id=provider_id,
                        phase=f"{phase}.ping",
                        session_id=session_id,
                        timeout_s=ping_bound,
                    )
                    if not ok:
                        await _cancel_and_detach(task, grace_s=0.05)
                        diag = diagnostic_fn() if diagnostic_fn is not None else ""
                        detail = (
                            f"{provider_id} runtime did not answer a liveness ping "
                            f"after {silent_s:g}s ({ping_err})"
                        )
                        stream_audit(
                            "lm.phase.unresponsive",
                            session_id=session_id,
                            provider=provider_id,
                            phase=phase,
                            silent_s=round(silent_s, 3),
                        )
                        logger.error(
                            "provider phase unresponsive reason=%s provider=%s phase=%s session=%s silent_s=%.1f error=%s",
                            PHASE_UNRESPONSIVE_REASON,
                            provider_id,
                            phase,
                            session_id or "-",
                            silent_s,
                            ping_err,
                        )
                        raise ProviderPhaseTimeout(
                            provider_id=provider_id,
                            phase=phase,
                            silent_s=silent_s,
                            limit_s=effective_limit,
                            ping_failed=True,
                            detail=detail,
                            diagnostic=diag,
                        ) from ping_err
                    # Ping could have woken a scripted/buffered response immediately.
                    if task.done():
                        return task.result()
                continue

            retired = await _cancel_and_detach(task, grace_s=0.05)
            diag = diagnostic_fn() if diagnostic_fn is not None else ""
            stream_audit(
                "lm.phase.timeout",
                session_id=session_id,
                provider=provider_id,
                phase=phase,
                silent_s=round(silent_s, 3),
                limit_s=effective_limit,
                detached=not retired,
            )
            logger.error(
                "provider phase timed out reason=%s provider=%s phase=%s session=%s silent_s=%.1f limit_s=%.1f detached=%s%s",
                PHASE_TIMEOUT_REASON,
                provider_id,
                phase,
                session_id or "-",
                silent_s,
                effective_limit,
                not retired,
                f" diagnostic={diag}" if diag else "",
            )
            raise ProviderPhaseTimeout(
                provider_id=provider_id,
                phase=phase,
                silent_s=silent_s,
                limit_s=effective_limit,
                diagnostic=diag,
            )
    except asyncio.CancelledError:
        await _cancel_and_detach(task, grace_s=0.05)
        raise

    # Unreachable because stall_waits always returns at least one positive slice.
    return await task


async def await_bounded_teardown(
    coro: Awaitable[Any],
    *,
    provider_id: str,
    phase: str,
    session_id: str = "",
    timeout_s: float | None = None,
) -> tuple[bool, BaseException | None]:
    """Run one teardown coroutine under ``timeout_s`` without hanging or raising."""
    bound = teardown_timeout_s() if timeout_s is None else max(0.05, float(timeout_s))
    task: asyncio.Task[Any] = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=bound)
    if not done:
        task.cancel()
        task.add_done_callback(consume_detached_task)
        err = TimeoutError(f"{provider_id} {phase} timed out after {bound:g}s")
        stream_audit(
            "lm.teardown.timeout",
            session_id=session_id,
            provider=provider_id,
            phase=phase,
            timeout_s=round(bound, 3),
        )
        logger.warning(
            "provider teardown timed out reason=%s provider=%s phase=%s session=%s timeout_s=%.2f",
            TEARDOWN_TIMEOUT_REASON,
            provider_id,
            phase,
            session_id or "-",
            bound,
        )
        return False, err
    if task.cancelled():
        return False, asyncio.CancelledError()
    exc = task.exception()
    if exc is not None:
        logger.warning(
            "provider teardown raised reason=%s provider=%s phase=%s session=%s error=%s",
            TEARDOWN_FAILED_REASON,
            provider_id,
            phase,
            session_id or "-",
            exc,
        )
        return False, exc
    return True, None


def _discover_owned_pids(client: Any) -> set[int]:
    """Extract child process PIDs directly owned by ``client`` or its transport."""
    own_pid = os.getpid()
    pids: set[int] = set()
    seen_objs: set[int] = set()
    frontier: list[tuple[Any, int]] = [(client, 0)]
    attr_names = (
        "_cli_process",
        "cli_process",
        "process",
        "_process",
        "_proc",
        "proc",
        "_transport",
        "transport",
        "_connection",
        "connection",
        "_client",
        "_rpc",
    )
    while frontier:
        obj, depth = frontier.pop(0)
        if obj is None or id(obj) in seen_objs:
            continue
        seen_objs.add(id(obj))
        pid = getattr(obj, "pid", None)
        if isinstance(pid, int) and pid > 0 and pid != own_pid:
            pids.add(pid)
        if depth >= 3:
            continue
        for attr in attr_names:
            child = getattr(obj, attr, None)
            if child is not None:
                frontier.append((child, depth + 1))
    return pids


def kill_owned_client_process_tree(client: Any, *, provider_id: str, session_id: str = "") -> int:
    """Force-kill any OS child process tree owned by ``client`` when stop hangs."""
    pids = _discover_owned_pids(client)
    if not pids:
        return 0
    killed = 0
    for pid in sorted(pids):
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            parent = psutil.Process(pid)
            targets = [*parent.children(recursive=True), parent]
            for proc in targets:
                with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                    proc.kill()
                    killed += 1
    if killed:
        logger.warning(
            "killed wedged provider runtime tree reason=%s provider=%s session=%s root_pids=%s killed=%d",
            TEARDOWN_TIMEOUT_REASON,
            provider_id,
            session_id or "-",
            sorted(pids),
            killed,
        )
    return killed


__all__ = [
    "PHASE_LABELS",
    "PHASE_TIMEOUT_REASON",
    "PHASE_UNRESPONSIVE_REASON",
    "ProviderPhaseTimeout",
    "PhaseAbandonedError",
    "TEARDOWN_FAILED_REASON",
    "TEARDOWN_TIMEOUT_REASON",
    "await_bounded_teardown",
    "await_provider_phase",
    "consume_detached_task",
    "kill_owned_client_process_tree",
    "phase_label",
    "teardown_timeout_s",
]
