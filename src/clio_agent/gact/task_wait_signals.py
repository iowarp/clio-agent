"""Wait-local wake hints for owner transitions that need not write task history."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from clio_agent.gact.turn_runner import TurnHandle, TurnRunner


@dataclass
class WaitSources:
    """One off-loop scan collects identities only, never registering callbacks."""

    jobs: set[asyncio.Task[None]] = field(default_factory=set)
    retiring: dict[str, TurnHandle] = field(default_factory=dict)


class WaitSignals:
    """Own subscriptions until the wait ends or a new scan no longer needs them."""

    def __init__(self) -> None:
        self.changed = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._lock = threading.Lock()
        self._closed = False
        self._jobs: set[asyncio.Task[None]] = set()
        self._releases: dict[TurnHandle, Callable[[], None]] = {}

    def wake(self, _source: object = None) -> None:
        """A release or completion may already be queued when its waiter exits."""
        with self._lock:
            if not self._closed:
                self._loop.call_soon_threadsafe(self.changed.set, context=contextvars.Context())

    def _attach(self, job: asyncio.Task[None]) -> None:
        # Runs on the job's loop, which need not be the caller's (e.g. a tool).
        with self._lock:
            if not self._closed and job in self._jobs:
                job.add_done_callback(self.wake, context=contextvars.Context())

    def _sync_jobs(self, jobs: set[asyncio.Task[None]]) -> None:
        with self._lock:
            previous, self._jobs = self._jobs, jobs
        for job in previous - jobs:
            if job.done():
                continue  # Completed jobs have already handed callbacks to their loop.
            if job.get_loop() is self._loop:
                job.remove_done_callback(self.wake)
            else:
                job.get_loop().call_soon_threadsafe(
                    job.remove_done_callback, self.wake, context=contextvars.Context()
                )
        for job in jobs - previous:
            if job.done():
                self.changed.set()
            elif job.get_loop() is self._loop:
                self._attach(job)
            else:
                job.get_loop().call_soon_threadsafe(
                    self._attach, job, context=contextvars.Context()
                )

    def watch(self, sources: WaitSources, runner: TurnRunner | None) -> None:
        """Subscribe just before sleeping, including transitions that raced the scan."""
        self._sync_jobs(sources.jobs)
        for turn in tuple(self._releases):
            if sources.retiring.get(turn.sid) is not turn:
                self._releases.pop(turn)()
        if runner is not None:
            for turn in sources.retiring.values():
                if turn not in self._releases:
                    self._releases[turn] = runner.listen_release(turn, self.wake)

    def close(self) -> None:
        """Detach only this waiter's hints, never cancelling the observed work."""
        with self._lock:
            self._closed = True
        for remove in self._releases.values():
            remove()
        self._releases.clear()
        self._sync_jobs(set())
