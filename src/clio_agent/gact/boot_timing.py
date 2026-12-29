"""When each startup step ran, measured inside the server (owner module).

Startup is judged by how long each step takes on a long-lived store, so the server
records its own steps instead of relying on an external profiler. Every step has a
name, the thread it ran on, its start and end in seconds since the process started,
and its outcome (``ok`` or the exception type). Marks record single moments such as
``serving`` or ``agent_ready``.

The timeline is kept on ``app.state.boot_timeline`` and is read by ``GET /v1/health``
(its ``boot`` block) and written to the trace under the ``BOOT`` tag as each step ends.
It records the startup of this process only: steps and marks after the first are
appended, never reset.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from clio_agent.runtime import trace

T = TypeVar("T")


def _process_started_at() -> float:
    """Wall-clock time this process started, so steps are measured from launch."""
    import psutil  # noqa: PLC0415 - only needed once per process

    return float(psutil.Process().create_time())


@dataclass(frozen=True)
class BootStep:
    """One finished startup step."""

    name: str
    thread: str
    start_s: float
    end_s: float
    outcome: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "thread": self.thread,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "seconds": round(self.end_s - self.start_s, 3),
            "outcome": self.outcome,
        }


class BootTimeline:
    """Thread-safe record of startup steps, running steps and marks."""

    def __init__(self, started_at: float | None = None) -> None:
        self._origin = _process_started_at() if started_at is None else started_at
        self._lock = threading.Lock()
        self._steps: list[BootStep] = []
        self._running: dict[int, tuple[str, str, float]] = {}
        self._marks: dict[str, float] = {}
        self._next = 0

    def now(self) -> float:
        """Seconds since the process started."""
        return round(time.time() - self._origin, 3)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Time the enclosed block as the step ``name``."""
        with self._step(name, None):
            yield

    @contextmanager
    def _step(self, name: str, judge: Callable[[Any], str] | None) -> Iterator[list[Any]]:
        key = self._begin(name)
        outcome = "ok"
        result: list[Any] = []
        try:
            yield result
            if judge is not None and result:
                outcome = judge(result[0]) or "ok"
        except BaseException as exc:
            outcome = type(exc).__name__
            raise
        finally:
            self._end(key, outcome)

    async def timed(
        self, name: str, awaitable: Awaitable[T], judge: Callable[[T], str] | None = None
    ) -> T:
        """Await ``awaitable`` as the step ``name`` and return its result.

        ``judge`` names the outcome of a step that reports failure in its result
        instead of raising (``"ok"`` or a typed reason).
        """
        with self._step(name, judge) as result:
            result.append(await awaitable)
            return result[0]

    def run(self, name: str, work: Callable[[], T], judge: Callable[[T], str]) -> T:
        """Do ``work`` as the step ``name`` and return its result (``judge``: :meth:`timed`)."""
        with self._step(name, judge) as result:
            result.append(work())
            return result[0]

    def mark(self, name: str) -> None:
        """Record the first time ``name`` happened."""
        at = self.now()
        with self._lock:
            if name in self._marks:
                return
            self._marks[name] = at
        trace.event("BOOT", "mark=%s at=%.3f", name, at)

    def snapshot(self) -> dict[str, Any]:
        """The timeline as plain data: finished steps, running steps and marks."""
        now = self.now()
        with self._lock:
            steps = [step.as_dict() for step in self._steps]
            running = [
                {"name": name, "thread": thread, "start_s": start, "seconds": round(now - start, 3)}
                for name, thread, start in self._running.values()
            ]
            marks = dict(self._marks)
        return {"steps": steps, "running": running, "marks": marks}

    def _begin(self, name: str) -> int:
        start = self.now()
        with self._lock:
            key = self._next
            self._next += 1
            self._running[key] = (name, threading.current_thread().name, start)
        return key

    def _end(self, key: int, outcome: str) -> None:
        end = self.now()
        with self._lock:
            name, thread, start = self._running.pop(key)
            step = BootStep(name, thread, start, end, outcome)
            self._steps.append(step)
        trace.event(
            "BOOT",
            "step=%s seconds=%.3f start=%.3f thread=%s outcome=%s",
            name,
            end - start,
            start,
            thread,
            outcome,
        )


_CREATE = threading.Lock()


def timeline(app: Any) -> BootTimeline:
    """The app's timeline, created on first use (in-process test apps have no lifespan)."""
    found = getattr(app.state, "boot_timeline", None)
    if found is not None:
        return found
    with _CREATE:
        found = getattr(app.state, "boot_timeline", None)
        if found is None:
            found = BootTimeline()
            app.state.boot_timeline = found
    return found


def step(app: Any, name: str) -> Any:
    """Context manager timing the enclosed block as the startup step ``name``."""
    return timeline(app).step(name)


async def timed(
    app: Any, name: str, awaitable: Awaitable[T], judge: Callable[[T], str] | None = None
) -> T:
    """Await ``awaitable`` as the startup step ``name`` (``judge``: see BootTimeline.timed)."""
    return await timeline(app).timed(name, awaitable, judge)


def mark(app: Any, name: str) -> None:
    """Record the moment ``name`` first happened during startup."""
    timeline(app).mark(name)


def snapshot(app: Any) -> dict[str, Any]:
    """The ``boot`` block served by ``GET /v1/health``.

    What this start relocated after its home or data folder moved (each with its typed
    reason, :mod:`clio_agent.path_relocation`) is listed as ``relocations``.
    """
    from clio_agent.path_relocation import recorded  # noqa: PLC0415

    block = timeline(app).snapshot()
    relocations = recorded()
    if relocations:
        block["relocations"] = relocations
    return block


#: The reason when the task runtime failed without a typed CLIO error.
STARTUP_FAILED = "task_runtime_startup_failed"
_STARTUP_FAILED_MESSAGE = (
    "CLIO could not start its task services, so conversations cannot open. "
    "Quit CLIO and start it again; if this repeats, the CLIO server log has the cause."
)


def _typed_cause(error: BaseException) -> Any:
    """The first CLIO error carrying a plain message, searching exception groups."""
    from clio_agent.errors import ClioError  # noqa: PLC0415 - keep this module light

    if isinstance(error, ClioError):
        return error
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            found = _typed_cause(inner)
            if found is not None:
                return found
    return None


def startup_failure(app: Any) -> dict[str, str] | None:
    """Why the task runtime will not come up, as ``{"reason", "message"}``; else ``None``.

    The task runtime starts once per process, so a failed start is final until CLIO is
    restarted. A typed CLIO error (for example ``arc_store_format_old``) keeps its own
    reason and plain message, which already names the fix.
    """
    start = getattr(getattr(app, "state", None), "task_runtime_start", None)
    if start is None or not start.done():
        return None
    if start.cancelled():
        return {"reason": STARTUP_FAILED, "message": _STARTUP_FAILED_MESSAGE}
    error = start.exception()
    if error is None:
        return None
    cause = _typed_cause(error)
    if cause is None:
        return {"reason": STARTUP_FAILED, "message": _STARTUP_FAILED_MESSAGE}
    return {"reason": str(cause.error_type), "message": str(cause.message)}


def readiness(app: Any) -> tuple[Literal["starting", "ready", "failed"], list[str]]:
    """``("ready", [])`` once the startup row is up, else ``("starting", <pending items>)``.

    The startup row is what makes the first chat work: the task runtime (clio-core
    attached, conversations and tasks indexed) and the agent when one is configured.
    The default marketplace syncs in the background (with status and retries) while
    the built-in ``clio/standard`` agent serves the first chat immediately. Work owed
    from the last stop is not part of it (the obligations lane resumes that after
    ready). An agent that failed to build is not pending: that is a failure, reported
    by the health rows.

    A task runtime whose start failed never becomes ready, so it is ``("failed", [])``
    rather than pending forever (:func:`startup_failure` says why).
    """
    if startup_failure(app) is not None:
        return "failed", []
    state = getattr(app, "state", None)
    pending: list[str] = []
    if "task_runtime_ready" not in timeline(app).snapshot()["marks"]:
        pending.append("task_runtime")
    if (
        getattr(state, "want_agent", False)
        and getattr(state, "agent", None) is None
        and getattr(state, "agent_init_error", None) is None
    ):
        pending.append("agent")
    return ("starting" if pending else "ready"), pending
