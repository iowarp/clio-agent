"""``SemanticEvent`` hooks: they look at every event of a turn, and no turn waits for them.

What they return changes nothing, so they run on a thread of their own, one after the other in
the order of the events. When they are slower than the events come, the oldest waiting ones
are left out, and ``hook_events_dropped`` says how many.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping
from typing import Any

from clio.hooks.events import HookEvent
from clio_agent.hooks._chain import HookFailed
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure
from clio_agent.hooks._reasons import record_hook_reason

#: The most runs that wait.
WAITING_MAX = 2000
#: How long the thread stays with nothing to do.
_IDLE_S = 30.0

OWN_REFUSAL = "hook_own_refusal_skipped"
DROPPED = "hook_events_dropped"


class Observer:
    """The runs that wait, and the thread that does them."""

    def __init__(self, run: Callable[[Hook, HookEvent], Any]) -> None:
        self._run = run
        self._ready = threading.Condition()
        self._waiting: deque[tuple[Hook, HookEvent, contextvars.Context]] = deque()
        self._running: Counter[str] = Counter()
        self._thread: threading.Thread | None = None

    def put(self, hook: Hook, event: HookEvent) -> None:
        """Have ``hook`` look at ``event`` when its turn comes."""

        dropped: Hook | None = None
        with self._ready:
            if self._running[hook.id] and _of_network(event):
                own = True
            else:
                own = False
                if len(self._waiting) >= WAITING_MAX:
                    dropped = self._waiting.popleft()[0]
                self._waiting.append((hook, event, contextvars.copy_context()))
                if self._thread is None:
                    self._thread = threading.Thread(
                        target=self._work, name="clio-hook-observer", daemon=True
                    )
                    self._thread.start()
                self._ready.notify_all()
        # One that sends what it sees to a refused host would be started again by every
        # refusal, without end.
        if own:
            record_hook_reason(OWN_REFUSAL, hook_id=hook.id, event=event.event)
        if dropped is not None:
            record_hook_reason(DROPPED, hook_id=dropped.id, event=event.event)

    def drain(self, timeout: float) -> bool:
        """Wait until nothing waits or runs, at most ``timeout`` seconds; whether it is so."""

        deadline = time.monotonic() + timeout
        with self._ready:
            while self._waiting or +self._running:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._ready.wait(left)
            return True

    def close(self, timeout: float) -> None:
        """Give the runs that are left ``timeout`` seconds, then leave them out."""

        if not self.drain(timeout):
            left = len(self._waiting)
            record_hook_reason(DROPPED, hook_id="", event="", left=left, why="the server stopped")

    def _work(self) -> None:
        while True:
            with self._ready:
                if not self._waiting and not self._ready.wait_for(
                    lambda: bool(self._waiting), _IDLE_S
                ):
                    self._thread = None
                    return
                hook, event, context = self._waiting.popleft()
                self._running[hook.id] += 1
            try:
                context.run(self._look, hook, event)
            finally:
                with self._ready:
                    self._running[hook.id] -= 1
                    self._ready.notify_all()

    def _look(self, hook: Hook, event: HookEvent) -> None:
        try:
            self._run(hook, event)
        except PermissionError:
            pass  # it cannot refuse what has happened, and an exit code of 2 says no more
        except HookFailed as failed:
            _failed(hook, event, failed.failure, failed.message)
        except Exception as raised:  # noqa: BLE001 - its author's code: any fault is its own
            message = f"{type(raised).__name__}: {raised}"
            _failed(hook, event, HookFailure.hook_raised, message)


def _failed(hook: Hook, event: HookEvent, failure: HookFailure, message: str) -> None:
    record_hook_reason(
        failure, hook_id=hook.id, event=event.event, session_id=event.session_id, error=message
    )


def _of_network(event: HookEvent) -> bool:
    actor = (event.payload or {}).get("actor")
    return isinstance(actor, Mapping) and actor.get("component") == "net-chokepoint"


__all__ = ["Observer"]
