"""The one event loop every agent-loop LM call runs on.

The agent loop is synchronous (tools run in worker threads), but DSPy's LM calls are
async. Running each call under its own ``asyncio.run`` closes that loop when the call
ends, and every async connection pool bound to it dies with it -- the next step pays a
new TCP + TLS handshake (and lm15's pooled async transport fails outright on a closed
loop). This module keeps ONE daemon event loop for the process: every call runs there as
a task in a copy of the caller's context (GACT session, turn, scope, cancellation), so
providers reuse their connections across steps, turns and agents.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import threading
from collections.abc import Awaitable, Callable
from typing import TypeVar

__all__ = ["run_on_lm_loop"]

T = TypeVar("T")

_LOCK = threading.Lock()
_LOOP: asyncio.AbstractEventLoop | None = None


def _loop() -> asyncio.AbstractEventLoop:
    global _LOOP  # noqa: PLW0603
    with _LOCK:
        if _LOOP is None or _LOOP.is_closed() or not _LOOP.is_running():
            loop = asyncio.new_event_loop()
            ready = threading.Event()
            loop.call_soon(ready.set)
            threading.Thread(target=loop.run_forever, name="clio-lm-loop", daemon=True).start()
            ready.wait()
            _LOOP = loop
        return _LOOP


def run_on_lm_loop(make: Callable[[], Awaitable[T]]) -> T:
    """Run ``make()`` on the LM loop in a copy of the caller's context; block for it.

    Polls cooperative cancellation so an unresponsive coroutine on the LM loop can
    be cancelled and, if it refuses cancellation past teardown grace, detached.

    Raises:
        RuntimeError: called from the LM loop itself (it would wait on itself).
    """
    from clio_agent.agent import cancellation_requested  # noqa: PLC0415
    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react import _turn_cancelled  # noqa: PLC0415
    from clio_agent.providers.phase_bounds import (  # noqa: PLC0415
        consume_detached_task,
        teardown_timeout_s,
    )

    def _cancelled_exc(msg: str) -> BaseException:
        return _turn_cancelled() if _ctx.active_session_id() else CancellationError(msg)

    loop = _loop()
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        raise RuntimeError("run_on_lm_loop called from the LM loop (would deadlock)")
    context = contextvars.copy_context()
    result: concurrent.futures.Future[T] = concurrent.futures.Future()
    holder: list[asyncio.Task[T]] = []

    def start() -> None:
        task = loop.create_task(_awaited(make), context=context)
        holder.append(task)

        def done(finished: asyncio.Task[T]) -> None:
            if result.done():
                return
            if finished.cancelled():
                result.cancel()
            elif (error := finished.exception()) is not None:
                result.set_exception(error)
            else:
                result.set_result(finished.result())

        task.add_done_callback(done)

    def cancel_task() -> None:
        for task in holder:
            if not task.done():
                task.cancel()

    loop.call_soon_threadsafe(start)
    while True:
        try:
            return result.result(timeout=0.2)
        except concurrent.futures.TimeoutError:
            if not cancellation_requested():
                continue
            loop.call_soon_threadsafe(cancel_task)
            try:
                return result.result(timeout=teardown_timeout_s())
            except concurrent.futures.CancelledError as exc:
                raise _cancelled_exc("LM call cancelled") from exc
            except concurrent.futures.TimeoutError as exc:

                def _detach_pending() -> None:
                    for task in holder:
                        if not task.done():
                            consume_detached_task(task)

                loop.call_soon_threadsafe(_detach_pending)
                raise _cancelled_exc("LM call cancelled; detached unresponsive task") from exc
        except concurrent.futures.CancelledError as exc:
            raise _cancelled_exc("LM call cancelled") from exc


async def _awaited(make: Callable[[], Awaitable[T]]) -> T:
    return await make()
