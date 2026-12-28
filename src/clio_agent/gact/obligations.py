"""The obligations lane: work Clio owes, resumed after startup without blocking anyone.

Startup brings up only what makes every later request correct and then reports
ready. Work left open when Clio last stopped -- interrupted assignments, accepted mail
not yet delivered, owed display repairs -- is an obligation: it resumes on its own, in
the background, while people already use Clio.

* **Per conversation.** The conversations with open work are read from the open records
  alone (:func:`~clio_agent.gact.conversation_recovery.open_work_sessions`). Only those
  conversations wait (:meth:`Obligations.holds`); every other conversation is admitted
  at once.
* **Oldest first, someone waiting first.** Conversations are recovered oldest first. A
  conversation someone sends a message to (:meth:`Obligations.wanted`) is recovered next
  and released at once.
* **Interrupted turns.** Startup only marks, from the session records, the conversations
  a stop interrupted mid-turn; the lane closes their transcripts (the interrupted-turn
  row), each conversation just before its own recovery and the rest after the queue
  (:mod:`clio_agent.gact.restart_interruptions`).
* **Bounded.** After recovery a conversation is released to run its pending work through
  the turn runner; at most ``agent_tasks.obligation_concurrency`` released conversations run
  at a time, so a large backlog cannot flood memory or the model provider. Each one loads
  only its own working set.

The lane is one task owned by the task runtime. It adds no store: everything it reads is
the open-record index, and everything it changes goes through the conversation owner.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from clio_agent.errors import ClioError
from clio_agent.gact import conversation_restart_hold
from clio_agent.gact.conversation_recovery import open_work_sessions, restore_session

if TYPE_CHECKING:
    from clio_agent.gact.conversations import Conversations

logger = logging.getLogger(__name__)


def obligation_concurrency() -> int:
    """How many resumed conversations may run their owed work at once (at least 1).

    Config: ``agent_tasks.obligation_concurrency`` / ``CLIO_OBLIGATION_CONCURRENCY``
    (default ``4``).
    """
    from clio_agent import conf  # noqa: PLC0415

    value = conf.resolve(
        "agent_tasks.obligation_concurrency",
        env="CLIO_OBLIGATION_CONCURRENCY",
        default=4,
        cast=conf.as_int,
    )
    return max(1, int(value))


class Obligations:
    """Recover and resume, conversation by conversation, the work left open at the last stop."""

    def __init__(self, conversations: Conversations, *, concurrency: int | None = None) -> None:
        self.conversations = conversations
        self._loop = asyncio.get_running_loop()
        self._queue: list[str] = []
        self._wanted: set[str] = set()
        self._wake = asyncio.Event()
        self._slots = asyncio.Semaphore(concurrency or obligation_concurrency())
        self._running: set[asyncio.Task[None]] = set()
        self._waiters: dict[str, list[asyncio.Future[None]]] = {}
        self._failure: Exception | None = None
        self.held: set[str] = set()  # not yet recovered and released
        self.recovered = 0
        self.done = False

    async def hold(self) -> None:
        """Hold exactly the conversations with open work, then open admission for the rest."""
        conversations = self.conversations
        history = conversations.history
        order = await history.io.run(open_work_sessions, history)
        self.held.update(order)
        self._queue = list(order)
        conversations.obligations = self
        conversations._restoring = False

    def holds(self, session_id: str) -> bool:
        """Whether ``session_id`` still waits; if so, someone wants it, so it goes next."""
        if session_id not in self.held:
            return False
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._want, session_id)
        return True

    def _want(self, session_id: str) -> None:
        if session_id in self.held:
            self._wanted.add(session_id)
            self._wake.set()

    def wake_for_first_chat(self) -> None:
        """Start recovery without also starting optional background installs."""
        if not self.done and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    def abort(self, error: BaseException | None = None) -> None:
        """Fail all pending waiters when the obligations owner task terminates early."""
        self.done = True
        if self._failure is None:
            self._failure = (
                error
                if isinstance(error, Exception)
                else RuntimeError(
                    "Startup recovery stopped during shutdown."
                    if self.conversations._closing
                    else "Startup recovery was cancelled before completing."
                )
            )
        self._fail_waiters(self._failure)

    async def wait_for_slot(self) -> None:
        """A held conversation may need recovery before it can give the first reply."""
        from clio_agent.gact import first_chat_gate

        try:
            async with asyncio.TaskGroup() as group:
                background = group.create_task(
                    first_chat_gate.wait_for_background_slot(self.conversations.app)
                )
                wanted = group.create_task(self._wake.wait())
                _, pending = await asyncio.wait(
                    (background, wanted), return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
        except BaseException as error:
            self.abort(error)
            raise

    def _resolve_waiters(self, session_id: str) -> None:
        for future in self._waiters.pop(session_id, ()):
            if not future.done():
                future.set_result(None)

    def _fail_waiters(self, error: Exception) -> None:
        pending = self._waiters
        self._waiters = {}
        for futures in pending.values():
            for future in futures:
                if not future.done():
                    future.set_exception(error)

    async def recover_now(self, session_id: str) -> bool:
        """Prioritize and await single-owner startup recovery for ``session_id``.

        ``run()`` remains the sole executor of recovery so startup ordering, queue
        ownership, and ``done`` / ``signal_pending`` invariants hold. Caller
        cancellation cancels only the caller's waiter, never the owner task.
        Raises explicitly if recovery fails, pauses for Core recovery, or stops
        before releasing ``session_id``.
        """
        if session_id not in self.held:
            return False
        if self.conversations._closing:
            raise RuntimeError("Startup recovery stopped during shutdown.")
        if self.conversations.history.requires_recovery:
            raise RuntimeError("Startup recovery paused awaiting Core recovery.")
        task = getattr(self.conversations.app.state, "obligations_task", None)
        if self.done or (task is not None and task.done()):
            raise (
                self._failure
                or RuntimeError(f"Startup recovery ended before releasing session {session_id}.")
            )
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.setdefault(session_id, []).append(future)
        self._wanted.add(session_id)
        self._wake.set()
        try:
            await future
        finally:
            waiters = self._waiters.get(session_id)
            if waiters is not None:
                try:
                    waiters.remove(future)
                except ValueError:
                    pass
                if not waiters:
                    self._waiters.pop(session_id, None)
        return True

    async def run(self) -> None:
        """Recover every held conversation without auto-starting turns from pre-restart mail."""
        conversations = self.conversations
        history = conversations.history
        from clio_agent.gact.conversation_recovery import (  # noqa: PLC0415
            _repair_workflow_references,
        )

        try:
            await history.io.run(_repair_workflow_references, conversations)
            await conversations.app.state.question_events.restore_gates()
            while self._queue and not conversations._closing:
                if history.requires_recovery:
                    logger.warning(
                        "obligations paused reason=core_recovery_required remaining=%d",
                        len(self._queue),
                    )
                    conversations._restoring = True  # Core recovery reruns the whole restore.
                    self._failure = RuntimeError("Startup recovery paused awaiting Core recovery.")
                    return
                session_id = self._next()
                await self._close_interrupted(session_id)
                await restore_session(conversations, session_id)
                if history.requires_recovery:
                    logger.warning(
                        "obligations paused reason=core_recovery_required session=%s remaining=%d",
                        session_id,
                        len(self._queue),
                    )
                    conversations._restoring = True  # Core recovery reruns the whole restore.
                    self._failure = RuntimeError("Startup recovery paused awaiting Core recovery.")
                    return
                self.recovered += 1
                await self._release(session_id)
            interrupted = getattr(conversations.app.state, "restart_interruptions", None)
            for session_id in interrupted.pending() if interrupted is not None else ():
                if conversations._closing:
                    break
                await self._close_interrupted(session_id)
            # Mark any remaining session with pending mail (e.g. a parent that received a
            # subagent restart notice during another session's restore_session) BEFORE
            # lifting the startup recovery guard so nothing auto-starts a turn on restart.
            pending_sessions = await history.io.run(history.pending_sessions)
            for session_id in pending_sessions:
                if conversations._closing:
                    break
                # This lane starts behind the first chat, so work may have begun since boot
                # (a workflow's step, a subagent): its mail is live, not left by a restart.
                owed = await history.io.run(history.pending_mail, session_id)
                if not any(
                    conversation_restart_hold.predates_boot(item, conversations._boot_started_at)
                    for item in owed
                ):
                    continue
                await history.io.run(
                    conversation_restart_hold.hold,
                    conversations.app,
                    session_id,
                    boot_id=conversations._boot_id,
                    restarted_at=conversations._boot_started_at,
                )
            if self._running:
                await asyncio.wait(set(self._running))
        except BaseException as error:
            self.abort(error)
            raise
        finally:
            self.done = True
            if self._waiters:
                reason = self._failure or RuntimeError(
                    "Startup recovery stopped during shutdown."
                    if conversations._closing
                    else "Startup recovery ended before releasing held conversations."
                )
                self._fail_waiters(reason)
        conversations.signal_pending()

    async def _close_interrupted(self, session_id: str) -> None:
        """Close a transcript a restart interrupted (:mod:`~clio_agent.gact.restart_interruptions`).

        Off the loop and off the Core I/O worker the resumed work uses; a failure stays
        pending (opening or writing the conversation retries) and is logged typed.
        """
        interrupted = getattr(self.conversations.app.state, "restart_interruptions", None)
        if interrupted is None or not interrupted.waiting(session_id):
            return
        try:
            await asyncio.to_thread(interrupted.settle_quietly, session_id)
        except (ClioError, OSError, RuntimeError, ValueError) as error:  # one conversation
            logger.error(
                "restart interruption settle failed reason=restart_interruption_settle_failed "
                "session=%s error=%r",
                session_id,
                error,
            )

    def _next(self) -> str:
        """The next conversation: one someone is waiting on, else the oldest."""
        for index, session_id in enumerate(self._queue):
            if session_id in self._wanted:
                self._wanted.discard(session_id)
                return self._queue.pop(index)
        return self._queue.pop(0)

    async def _release(self, session_id: str) -> None:
        """Release a recovered conversation; pre-restart queued mail waits for the person."""
        conversations = self.conversations
        history = conversations.history
        owed = await history.io.run(history.pending_mail, session_id)
        has_post_boot_person = any(
            conversation_restart_hold.is_post_boot_person_action(
                item, conversations._boot_started_at
            )
            for item in owed
        )
        if owed and not has_post_boot_person:
            await history.io.run(
                conversation_restart_hold.hold,
                conversations.app,
                session_id,
                boot_id=conversations._boot_id,
                restarted_at=conversations._boot_started_at,
            )
            self._wanted.discard(session_id)
            self.held.discard(session_id)
            self._resolve_waiters(session_id)
            resident = getattr(conversations.app.state, "messages", None)
            release = getattr(resident, "release", None)
            if callable(release):
                release(session_id, "obligation_done")
            return
        if session_id in self._wanted or session_id in self._waiters or not owed:
            # Someone is waiting, or nothing is owed: no slot needed.
            self._wanted.discard(session_id)
            self.held.discard(session_id)
            self._resolve_waiters(session_id)
            conversations.runner.signal(session_id)
            return
        await self._slots.acquire()
        self.held.discard(session_id)
        self._resolve_waiters(session_id)
        task = asyncio.create_task(conversations.runner.run_pending(session_id))
        self._running.add(task)
        task.add_done_callback(lambda done: self._drained(session_id, done))

    def _drained(self, session_id: str, done: asyncio.Task[None]) -> None:
        self._running.discard(done)
        self._slots.release()
        # The obligation no longer uses its conversation: release it now unless a view
        # (or newer work) holds it, instead of waiting for the idle TTL.
        resident = getattr(self.conversations.app.state, "messages", None)
        release = getattr(resident, "release", None)
        if callable(release):
            release(session_id, "obligation_done")
        if not done.cancelled() and done.exception() is not None:
            logger.error(
                "obligation drain failed reason=obligation_drain_failed session=%s error=%r",
                session_id,
                done.exception(),
            )

    def pending(self) -> Iterable[str]:
        """Conversations still waiting for recovery, in order."""
        return tuple(self._queue)

    def snapshot(self) -> dict[str, Any]:
        """Progress for diagnostics: recovered, queued and running counts."""
        return {
            "recovered": self.recovered,
            "queued": len(self._queue),
            "running": len(self._running),
        }
