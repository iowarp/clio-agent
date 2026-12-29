"""One application-owned conversation admission and physical worker lifetime."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.owner_loop import on_owner_loop
from clio_agent.gact.turn_revision_gate import TurnRevisionGate
from clio_agent.providers import turn_activity

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


def _stopped(app: Any, sid: str, error: BaseException) -> bool:
    """Whether a turn worker ended because its turn was stopped or cancelled.

    The turn's own cancellation, a cancelled wait (a run retired at shutdown), a flow
    whose called task was cancelled, and anything a flow raised once its assignment
    was asked to stop (a council's ``GatherFailed`` over cancelled members) end the
    turn as an outcome the run records (``flows.stop.stopped_ending``); none is a
    failure of the worker.
    """
    from clio_agent.flows.outcomes import CallCancelled  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415

    if isinstance(error, _TurnCancelled | asyncio.CancelledError | CallCancelled):
        return True
    state = getattr(app, "state", None)
    history = getattr(state, "task_history", None)
    if history is None or getattr(state, "conversations", None) is None:
        return False
    assignment = history.latest_assignment(sid)
    if assignment is None:
        return False
    from clio_agent.flows.stop import _requested  # noqa: PLC0415

    # Admission's own answer: a stop on this assignment or an ancestor (recorded on the
    # ancestor first, so a flow can fail on its cancelled members before its own mark).
    return _requested(app, assignment.handle)


# Typed reason recorded on every turn the runner cancels during shutdown drain —
# distinguishes a deliberate teardown from a user /cancel or a request abort so
# the trace never shows an unexplained cancellation (no-silent-fallback rule).
DRAIN_REASON_SERVER_SHUTDOWN = "server_shutdown"

# Typed error code returned by the within-session busy gate. The session already
# has a turn in flight; a second concurrent turn is refused rather than silently
# overwriting the first (which orphaned it, uncancellable, both writing the same
# session + ARC).
BUSY_ERROR_CODE = "session_busy"
InputRefusal = Literal["session_deleting", "transcript_changing"]


@dataclass(frozen=True)
class TurnHandle:
    """Lightweight record of a live turn, kept alongside its task so the busy
    gate can return a truthful 409 (which turn is running, since when)."""

    sid: str
    turn_id: str
    started_at: float


class TurnAdmissionError(RuntimeError):
    """A producer attempted to occupy an already reserved conversation slot."""

    def __init__(self, sid: str) -> None:
        super().__init__(f"{BUSY_ERROR_CODE}: conversation {sid!r} already has an owner")
        self.session_id = sid
        self.reason = BUSY_ERROR_CODE


@dataclass
class _TurnResources:
    handle: TurnHandle
    stop: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task[Any] | None = None
    cancel_scheduled: bool = False
    thread: threading.Thread | None = None
    worker_exit: asyncio.Task[None] | None = None
    before_release: Callable[[bool], Awaitable[None]] | None = None
    failed: bool = False  # the segment raised: release the provider connection
    # The no-progress guard tripped ``stop`` to unwind its own worker; a real Stop clears it.
    timeout_stop: bool = False
    timed_out: bool = False
    worker_detached: bool = False
    active: bool = False  # marked in providers.turn_activity
    # The pump holds the slot while it checks for pending input; nothing runs yet.
    probing: bool = False
    probed: asyncio.Event = field(default_factory=asyncio.Event)
    replacing_transcript: bool = False


def _was_stopped(resources: _TurnResources) -> bool:
    return resources.stop.is_set() and not resources.timed_out


AdmitSegment = Callable[[str], Awaitable[tuple[str, Coroutine[Any, Any, Any]] | None]]


class TurnRunner:
    """The sole session reservation/admission path; producers persist and signal only."""

    def __init__(self, app: Any, admit: AdmitSegment) -> None:
        self.app, self.admit = app, admit
        self.revision_gate = TurnRevisionGate()
        self._loop: asyncio.AbstractEventLoop | None = None
        # The application's own context, captured where the loop is bound. Every turn
        # starts from a copy of it, never from the producer that signalled: a task's
        # settlement wakes the next turn from inside that task's call, and its
        # call-scoped state (``TASK_CALL``, the observer call id, grants, write scope)
        # would otherwise become the ambient state of every tool the new turn runs.
        self._baseline: contextvars.Context | None = None
        self._lock = threading.RLock()
        self._turns: dict[str, _TurnResources] = {}
        self._pumps: dict[str, asyncio.Task[None]] = {}
        self._signals: dict[str, int] = {}
        self._admitted_turns: dict[str, int] = {}
        self._closing = False
        #: Sessions being deleted: nothing admits a turn for them (a wake, an outcome).
        self._retired: set[str] = set()
        self._input_commits: dict[str, Future[None]] = {}
        self._released: dict[str, list[Callable[[], None]]] = {}

    @property
    def closing(self) -> bool:
        """Whether shutdown has closed admission (its cancellations are the server's)."""
        return self._closing

    def retire_admission(self, sid: str) -> None:
        """Admit no more turns for ``sid`` (it is being deleted); a running one stops."""
        with self._lock:
            self._retired.add(sid)

    def reopen_admission(self, sid: str) -> None:
        """Undo :meth:`retire_admission` (the deletion did not go ahead)."""
        with self._lock:
            if sid not in self._retired:
                return
            self._retired.discard(sid)
        if self._loop is not None:  # what arrived meanwhile is admitted now
            self._loop.call_soon_threadsafe(self._signal, sid)

    def forget_admission(self, sid: str) -> None:
        """Drop a deleted row's temporary gate without signalling a missing conversation."""
        with self._lock:
            self._retired.discard(sid)
            self._signals.pop(sid, None)
            self._admitted_turns.pop(sid, None)

    def retired(self, sid: str) -> bool:
        """Whether ``sid``'s admission is closed for its deletion."""
        with self._lock:
            return sid in self._retired

    @contextmanager
    def input_commit(self, sid: str) -> Iterator[InputRefusal | None]:
        """Register a Core input writer or yield the reason it cannot commit.

        Enter only after preflight. Core's reentrant writer means an existing
        registration here is this same acceptance staging its message, even if
        deletion closed admission after it opened the assignment.
        """
        with self.app.state.task_history.serialized():
            with self._lock:
                nested = sid in self._input_commits
                resources = self._turns.get(sid)
                refusal: InputRefusal | None = None
                if not nested and sid in self._retired:
                    refusal = "session_deleting"
                elif resources is not None and resources.replacing_transcript:
                    refusal = "transcript_changing"
                elif not nested:
                    self._input_commits[sid] = Future()
            try:
                yield refusal
            finally:
                if refusal is None and not nested:
                    with self._lock:
                        done = self._input_commits.pop(sid)
                    done.set_result(None)

    async def drain_input_commit(self, sid: str) -> None:
        """After retirement, wait only for this conversation's admitted input."""
        with self._lock:
            done = self._input_commits.get(sid)
        if done is not None:
            await asyncio.shield(asyncio.wrap_future(done))

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind application-owned admission before producers can signal work."""
        if self._loop is not None and self._loop is not loop:
            raise RuntimeError("TurnRunner cannot move to another event loop")
        if self._baseline is None:
            self._baseline = contextvars.copy_context()
        self._loop = loop

    def signal(self, sid: str) -> None:
        """Wake admission after a Core write/policy change, without carrying mailbox payloads."""
        if self._loop is None:
            raise RuntimeError("Conversation admission is not ready")
        self._loop.call_soon_threadsafe(self._signal, sid)

    def _signal(self, sid: str) -> None:
        self._signals[sid] = self._signals.get(sid, 0) + 1
        if self._closing or self.busy(sid) or self.retired(sid):
            return
        pump = self._pumps.get(sid)
        if pump is None or pump.done():
            # ``call_soon_threadsafe`` runs this callback in the signalling thread's context.
            baseline = self._baseline.copy() if self._baseline is not None else None
            if baseline is not None:
                self.revision_gate.carry_parent(baseline)
            self._pumps[sid] = asyncio.create_task(self._pump(sid), context=baseline)

    async def run_pending(self, sid: str) -> None:
        """Admit ``sid``'s pending input now and wait until its turns settle (app loop only).

        The obligations lane uses it to resume a bounded number of conversations at a time.
        """
        self._signal(sid)
        pump = self._pumps.get(sid)
        if pump is not None:
            await asyncio.wait({pump})

    async def _pump(self, sid: str) -> None:
        sequence = self._signals.get(sid, 0)
        try:
            while not self._closing:
                sequence = self._signals.get(sid, 0)
                with self._lock:
                    if sid in self._turns or sid in self._retired:
                        return
                    resources = _TurnResources(TurnHandle(sid, "", time.time()), probing=True)
                    self._turns[sid] = resources  # reserve before any await
                try:
                    try:
                        admitted = await self.admit(sid)
                    finally:
                        resources.probing = False
                        resources.probed.set()
                    if admitted is None:
                        if self._signals.get(sid, 0) != sequence:
                            continue
                        return  # policy-vetoed input stays pending; no spin
                    turn_id, coroutine = admitted
                    with self._lock:
                        if resources.stop.is_set() or self._closing or sid in self._retired:
                            coroutine.close()
                            continue  # Retirement holds this trigger; buffered work is rechecked next.
                        resources.handle = TurnHandle(sid, turn_id, resources.handle.started_at)
                        self._admitted_turns[sid] = self._admitted_turns.get(sid, 0) + 1
                    turn_activity.started(sid)
                    resources.active = True
                    resources.task = asyncio.create_task(self.revision_gate.run(coroutine))
                    try:
                        await asyncio.shield(resources.task)
                    except asyncio.CancelledError:
                        resources.stop.set()
                        await self._retire(resources)
                        pump = asyncio.current_task()
                        if pump is not None and pump.cancelling():
                            raise
                    except Exception:
                        resources.failed = True
                        logger.exception("Conversation segment failed session=%s", sid)
                    await self._retire(resources)
                except Exception:
                    logger.exception(
                        "Conversation admission failed; input remains pending session=%s", sid
                    )
                    return
                finally:
                    await self._retire(resources)
                    try:
                        if resources.before_release is not None:
                            reconcile, resources.before_release = resources.before_release, None
                            stopped = _was_stopped(resources)
                            recording = asyncio.ensure_future(reconcile(stopped))
                            while not recording.done():
                                try:
                                    await asyncio.shield(recording)
                                except asyncio.CancelledError:
                                    resources.stop.set()
                            recording.result()
                    finally:
                        try:
                            # A clean turn end keeps the provider connection for the next
                            # turn (its conversation and prompt cache); Stop and failure
                            # release it.
                            abnormal = (
                                resources.stop.is_set() or resources.failed or resources.timed_out
                            )
                            if resources.thread is not None and abnormal:
                                from clio_agent.providers.session_lifecycle import (
                                    release_session_resources,
                                )

                                await asyncio.to_thread(release_session_resources, sid)
                        finally:
                            if resources.active:
                                resources.active = False
                                turn_activity.ended(sid)
                            with self._lock:
                                if self._turns.get(sid) is resources:
                                    self._turns.pop(sid)
                                callbacks = self._released.pop(sid, [])
                            for callback in callbacks:
                                try:
                                    callback()
                                except Exception:
                                    logger.exception(
                                        "Conversation release callback failed session=%s", sid
                                    )
                # Admission and busy-to-idle are serialized by this same pump.
                # An eligible closing-turn arrival is considered even without a
                # later user request. The engine returns None for every veto.
        finally:
            self._pumps.pop(sid, None)
            pending_signal = self._signals.pop(sid, sequence) != sequence
            if pending_signal and not self._closing:
                self._signal(sid)

    async def run_sync(self, sid: str, function: Callable[[], Any]) -> Any:
        """Use one session-owned thread for the active turn, never a shared whole-turn pool."""
        loop = asyncio.get_running_loop()
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or (resources.thread is not None and resources.thread.is_alive()):
                raise TurnAdmissionError(sid)
            if self._closing or resources.stop.is_set():
                raise asyncio.CancelledError
        import contextvars

        context = contextvars.copy_context()
        result: asyncio.Future[Any] = loop.create_future()

        def complete(value: Any, error: BaseException | None) -> None:
            if result.done():
                return
            if error is not None:
                result.set_exception(error)
            else:
                result.set_result(value)

        def execute() -> None:
            try:
                value = context.run(function)
            except BaseException as error:
                if _stopped(self.app, sid, error):
                    # Stop or cancel ended the turn: an outcome, not a worker failure.
                    logger.info(
                        "Task boundary reason=session_worker_cancelled session=%s error_type=%s",
                        sid,
                        type(error).__name__,
                    )
                else:
                    logger.exception(
                        "Task boundary reason=session_worker_failed error_type=%s",
                        type(error).__name__,
                    )
                loop.call_soon_threadsafe(complete, None, error)
            else:
                loop.call_soon_threadsafe(complete, value, None)

        thread = threading.Thread(target=execute, name="clio-session-" + sid, daemon=True)
        with self._lock:
            if self._closing or resources.stop.is_set() or self._turns.get(sid) is not resources:
                raise asyncio.CancelledError
            resources.thread = thread
            thread.start()

        async def exited() -> None:
            # The outcome wakes this monitor once. Only final thread teardown
            # needs liveness checks; an active model/tool/wait never gets polled.
            await asyncio.wait({result})
            while thread.is_alive():
                await asyncio.sleep(0.005)

        resources.worker_exit = asyncio.create_task(exited())
        try:
            # Like ``shield``, a cancelled waiter leaves the turn's outcome alone; unlike
            # it, it adds no logger that reports a stopped turn's exception as unhandled
            # (the except branch below retrieves it once the worker retired).
            await asyncio.wait({result})
            return result.result()
        except asyncio.CancelledError:
            resources.stop.set()
            await self._retire(resources)
            if result.done() and not result.cancelled():
                result.exception()
            raise
        finally:
            await self._retire(resources)

    async def _retire(self, resources: _TurnResources) -> None:
        from clio_agent.providers.phase_bounds import (  # noqa: PLC0415
            consume_detached_task,
            teardown_timeout_s,
        )
        from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

        worker_exit = resources.worker_exit
        if worker_exit is None:
            return
        if worker_exit.done():
            resources.worker_exit = None
            return
        bound_s = teardown_timeout_s()
        deadline = asyncio.get_running_loop().time() + bound_s
        while not worker_exit.done():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                resources.worker_detached = True
                resources.failed = True
                resources.worker_exit = None
                consume_detached_task(worker_exit)
                logger.error(
                    "session worker did not exit within %.1fs; detaching "
                    "reason=session_worker_detached session=%s turn_id=%s",
                    bound_s,
                    resources.handle.sid,
                    resources.handle.turn_id,
                )
                stream_audit(
                    "turn.worker.detached",
                    session_id=resources.handle.sid,
                    turn_id=resources.handle.turn_id,
                    timeout_s=round(bound_s, 1),
                )
                return
            try:
                done, _ = await asyncio.wait({worker_exit}, timeout=remaining)
                if done:
                    resources.worker_exit = None
                    return
            except asyncio.CancelledError as error:
                resources.stop.set()
                if worker_exit.cancelled():
                    raise RuntimeError("Session worker retirement monitor was cancelled") from error

    def busy(self, sid: str) -> bool:
        """Reservation spans the whole segment, including waits and worker retirement."""
        with self._lock:
            return sid in self._turns

    def active_sessions(self) -> tuple[str, ...]:
        """Every session holding a reserved segment now."""
        with self._lock:
            return tuple(self._turns)

    def working(self, sid: str, *, include_transcript_replacement: bool = True) -> bool:
        """Reserved for real work: a turn, its retirement or a runtime change.

        An admission check that has not admitted anything is not work, so an idle
        session whose pump is only looking for pending input reads as idle.
        Pass ``include_transcript_replacement=False`` when Stop inspects whether
        a turn is running; a finite transcript replacement is not a stoppable turn.
        """
        with self._lock:
            resources = self._turns.get(sid)
            return (
                resources is not None
                and not resources.probing
                and (include_transcript_replacement or not resources.replacing_transcript)
            )

    async def settle_admission(
        self, sid: str, timeout: float = 10.0, *, replace_transcript: bool = False
    ) -> None:
        """Wait (app loop only) until no admission check holds ``sid``'s slot.

        A guard that needs the slot calls this first, so a check started by an
        earlier change's release cannot refuse it. A check that admits a turn
        leaves the slot reserved; the caller then sees real work. A transcript
        replacement refuses immediately while an input commit owns ``sid``, so
        it does not wait behind a probe that is itself blocked on that commit.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with self._lock:
                if replace_transcript and sid in self._input_commits:
                    return
                resources = self._turns.get(sid)
                if resources is None or not resources.probing:
                    return
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(resources.probed.wait(), remaining)
            except TimeoutError:
                return
            await asyncio.sleep(0)  # let the pump release or admit before re-checking

    @contextmanager
    def session_change(self, sid: str, *, replace_transcript: bool = False) -> Iterator[None]:
        """Reserve the existing session slot while a finite runtime change settles.

        Stop/shutdown waits for release. Callers must join any off-loop mutation
        before leaving this boundary, including when their HTTP waiter is cancelled.
        Only a transcript replacement excludes input commits in both directions:
        other empty reservations still accept mail, as do live turns.
        """
        with self._lock:
            if (
                self._closing
                or sid in self._turns
                or sid in self._retired
                or (replace_transcript and sid in self._input_commits)
            ):
                raise TurnAdmissionError(sid)
            resources = _TurnResources(
                TurnHandle(sid, "", time.time()), replacing_transcript=replace_transcript
            )
            self._turns[sid] = resources
        try:
            yield
        finally:
            with self._lock:
                self._turns.pop(sid)
                released = self._released.pop(sid, ())
            for callback in released:
                callback()
            self.signal(sid)

    def bind_retirement(
        self, sid: str, turn_id: str, callback: Callable[[bool], Awaitable[None]]
    ) -> None:
        """Bind owner reconciliation before an admitted coroutine can be discarded."""
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or resources.before_release is not None:
                raise TurnAdmissionError(sid)
            resources.handle = TurnHandle(sid, turn_id, resources.handle.started_at)
            resources.before_release = callback

    def handle(self, sid: str) -> TurnHandle | None:
        """Return the live segment identity without loading task history."""
        with self._lock:
            resources = self._turns.get(sid)
            return resources.handle if resources is not None else None

    def cancellation(self, sid: str) -> threading.Event:
        """The active segment's cooperative token; accepted tasks have separate owners."""
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None:
                raise ValueError("Session has no active segment")
            return resources.stop

    def stop_requested(self, sid: str) -> bool:
        """Atomically inspect reservation cancellation during off-loop admission checks."""
        with self._lock:
            resources = self._turns.get(sid)
            return resources is not None and resources.stop.is_set()

    def stopped(self, sid: str) -> bool:
        """Whether someone stopped the segment, as opposed to its own timeout.

        A timed-out worker that could not be ended keeps the token set so it unwinds when
        it can (:meth:`end_timeout_stop`); that is still a timeout.
        """
        with self._lock:
            resources = self._turns.get(sid)
            return resources is not None and _was_stopped(resources)

    @contextmanager
    def holding(self, sid: str, reservation: threading.Event | None) -> Iterator[bool]:
        """Whether the segment behind ``reservation`` still holds ``sid``'s slot, kept so
        for the block: its release, and the terminal status that follows it, come after.
        Only for a short write; the block may not wait on this runner."""
        with self._lock:
            resources = self._turns.get(sid)
            yield (
                reservation is not None and resources is not None and resources.stop is reservation
            )

    def run_when_released(self, sid: str, callback: Callable[[], None]) -> None:
        """Publish passive idle status only after the session's real worker exits."""
        with self._lock:
            if sid in self._turns:
                self._released.setdefault(sid, []).append(callback)
                return
        callback()

    def listen_release(self, turn: TurnHandle, callback: Callable[[], None]) -> Callable[[], None]:
        """Watch only the observed slot, waking immediately if it has already changed."""
        sid = turn.sid

        def released() -> None:
            callback()

        def remove() -> None:
            with self._lock:
                callbacks = self._released.get(sid)
                if callbacks and released in callbacks:
                    callbacks.remove(released)
                    if not callbacks:
                        self._released.pop(sid)

        with self._lock:
            if self.handle(sid) is turn:
                self._released.setdefault(sid, []).append(released)
                return remove
        callback()
        return lambda: None

    def begin_timeout_stop(self, sid: str) -> bool:
        """Trip the cooperative token for the turn's own no-progress timeout.

        The worker, its tools and the provider stream unwind on the same token a
        Stop uses, but the segment is not stopped by anyone: once the worker has
        retired, :meth:`end_timeout_stop` withdraws the token so the turn settles
        as its typed timeout failure. Returns False when a real stop already holds it.
        """
        from clio_agent.providers.claude_code_cancel import abort_session_streams  # noqa: PLC0415

        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or resources.stop.is_set():
                return False
            resources.timeout_stop = True
            resources.timed_out = True
            resources.stop.set()
        abort_session_streams(sid)
        return True

    def end_timeout_stop(self, sid: str) -> bool:
        """Withdraw the timeout's token after its worker retired, unless a real stop came.

        The token stays set while the worker thread is still alive, so a worker that
        outlived the teardown bound still unwinds at its next check instead of starting
        new model calls for a turn that already timed out. ``worker_detached`` alone
        cannot say that: the watchdog's bound expires before :meth:`_retire` marks it.
        The provider connection of a timed-out call is released like a failed one.
        Returns True when the segment now settles as a timeout, not a stop.
        """
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or not resources.timeout_stop:
                return False
            resources.timeout_stop = False
            resources.timed_out = True
            resources.failed = True
            thread = resources.thread
            worker_alive = thread is not None and thread.is_alive()
            if not resources.worker_detached and not worker_alive:
                resources.stop.clear()
            return True

    def _request_stop(self, resources: _TurnResources) -> None:
        """Signal the same cooperative stop for a selected turn or shutdown."""
        from clio_agent.providers.claude_code_cancel import abort_session_streams  # noqa: PLC0415

        resources.timeout_stop = False  # a real stop owns the token from here on
        resources.timed_out = False
        resources.stop.set()
        # request_stop() signals immediately; stop() later joins the same reservation.
        # A second Task.cancel() would interrupt the worker's asynchronous cleanup.
        if resources.cancel_scheduled:
            return
        abort_session_streams(resources.handle.sid)
        if self._loop is not None and resources.task is not None and not resources.task.done():
            self._loop.call_soon_threadsafe(resources.task.cancel)
            resources.cancel_scheduled = True

    def request_stop(self, sid: str) -> threading.Event | None:
        """Synchronously close a stoppable segment, including asynchronous admission preflight.

        A finite transcript replacement (Clear/Undo/Rewind) runs on an idle session and
        must finish intact; Stop/pause/control calls must not claim it or abort streams.
        """
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or resources.replacing_transcript:
                return None
            self._request_stop(resources)
            return resources.stop

    def capture_stop(self, sid: str) -> tuple[threading.Event | None, int]:
        """Synchronously close any stoppable segment and record the admitted-turn sequence.

        A finite transcript replacement (Clear/Undo/Rewind) runs on an idle session and
        must finish intact; Stop must not transition it to ``stopping`` or abort streams.
        """
        with self._lock:
            resources = self._turns.get(sid)
            if resources is not None and resources.replacing_transcript:
                return (None, self._admitted_turns.get(sid, 0))
            if resources is not None:
                self._request_stop(resources)
            return (
                resources.stop if resources is not None else None,
                self._admitted_turns.get(sid, 0),
            )

    def turn_superseded(
        self, sid: str, reservation: threading.Event | None, admitted_at_entry: int
    ) -> bool:
        """Whether a turn admitted after ``capture_stop`` has started or now occupies ``sid``."""
        with self._lock:
            if self._admitted_turns.get(sid, 0) != admitted_at_entry:
                return True
            resources = self._turns.get(sid)
            return (
                resources is not None
                and not resources.probing
                and not resources.replacing_transcript
                and resources.stop is not reservation
            )

    @on_owner_loop
    async def stop(self, sid: str, *, reservation: threading.Event | None = None) -> None:
        """Stop the model segment and its waiters, preserving accepted background work."""
        with self._lock:
            resources = self._turns.get(sid)
            if resources is None or reservation is not None and resources.stop is not reservation:
                return
            self._request_stop(resources)
            task = resources.task
            released: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._released.setdefault(sid, []).append(lambda: released.set_result(None))
        if task is not None and not task.done():
            owner = getattr(self.app.state, "conversations", None)
            if owner is not None:
                await owner.stopping(sid)
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    if task.done():
                        break
        await self._retire(resources)
        await asyncio.shield(released)

    def close_admission(self) -> None:
        """Close the actual reservation gate before asynchronous shutdown work."""
        with self._lock:
            self._closing = True
            for resources in self._turns.values():
                self._request_stop(resources)

    async def drain(self) -> None:
        """Close admission and await actual worker exit; there is no shutdown deadline."""
        self.close_admission()
        for sid in tuple(self._turns):
            await self.stop(sid)
        if self._pumps:
            await asyncio.shield(
                asyncio.gather(*tuple(self._pumps.values()), return_exceptions=True)
            )


def install_turn_runner(app: Any) -> TurnRunner:
    """Install admission before startup; the real Core owner binds before readiness."""

    async def admit(sid: str) -> tuple[str, Coroutine[Any, Any, Any]] | None:
        owner = getattr(app.state, "conversations", None)
        return await owner._admit(sid) if owner is not None else None

    runner = TurnRunner(app, admit)
    app.state.turn_runner = runner
    return runner


async def drain_app_turns(app: Any) -> None:
    """Retire conversation workers without a hidden shutdown cutoff."""
    await app.state.turn_runner.drain()


def session_busy_error_payload(runner: "TurnRunner | None", sid: str) -> dict | None:
    """The typed 409 body for the within-session busy gate, or ``None`` when the
    session is idle.

    Shared by EVERY HTTP turn producer (POST /messages, retry) so they refuse a
    concurrent turn identically — the gate is a property of the session slot, not
    of one route (the scheduler, a non-HTTP producer, gates via ``busy()`` + skip).
    """

    if runner is None or not runner.busy(sid):
        return None
    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415 - avoid import cycle

    handle = runner.handle(sid)
    return ErrorEnvelope(
        error=ErrorInfo(
            error=BUSY_ERROR_CODE,
            message=(
                "a turn is already running on this session; wait for it to finish "
                "(or POST /cancel) before sending another message"
            ),
            details={
                "session_id": sid,
                "running_turn_id": handle.turn_id if handle else "",
                "running_since": handle.started_at if handle else None,
                "recovery_actions": ["wait", "cancel", "retry"],
            },
            recoverable=True,
        )
    ).model_dump(exclude_none=True)
