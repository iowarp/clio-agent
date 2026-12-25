"""Keep background fleet preparation within the app's runtime revision boundary."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from clio_agent.gact.turn_revision_gate import TurnRevisionGate


def revision_gate(app: Any) -> TurnRevisionGate | None:
    """Return the revision owner when the app has a turn runner."""
    runner = getattr(getattr(app, "state", None), "turn_runner", None)
    gate = getattr(runner, "revision_gate", None)
    return gate if isinstance(gate, TurnRevisionGate) else None


def start_gated_warmup(
    gate: TurnRevisionGate, work: Callable[[], Coroutine[Any, Any, None]], *, name: str
) -> asyncio.Task[None]:
    """Create the reader on the calling loop, retaining any parent-turn context."""

    async def run_revision() -> None:
        await gate.run(work())

    revision = run_revision()
    try:
        return asyncio.create_task(revision, name=name)
    except BaseException:
        revision.close()
        raise


async def finish_thread(work: Callable[[], None]) -> None:
    """Retain the revision reader until its worker really finishes, even on cancellation."""
    worker = asyncio.create_task(asyncio.to_thread(work))
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
    worker.result()
    if cancelled:
        raise asyncio.CancelledError


def start_revision_warmup(
    app: Any,
    work: Callable[[], None],
    *,
    name: str,
    aborted: Callable[[], None],
) -> threading.Thread | asyncio.Task[None]:
    """Start preparation off-loop, draining or queuing with the app's revision gate.

    Warm-ups created by a running turn retain its descendant context, so a
    waiting writer cannot deadlock that turn. Synchronous standalone callers
    without a running app loop retain the existing thread interface.
    The worker owns normal cleanup; ``aborted`` releases preparation that never
    starts, including cancellation while queued behind a revision.
    """
    started = threading.Event()

    def marked_work() -> None:
        started.set()
        work()

    def abort_if_not_started() -> None:
        if not started.is_set():
            aborted()

    gate = revision_gate(app)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and gate is not None:
        try:
            task = start_gated_warmup(gate, lambda: finish_thread(marked_work), name=name)
        except BaseException:
            abort_if_not_started()
            raise
        task.add_done_callback(lambda _task: abort_if_not_started())
        return task

    thread = threading.Thread(target=marked_work, name=name, daemon=True)
    try:
        thread.start()
    except RuntimeError:
        abort_if_not_started()
        raise
    return thread
