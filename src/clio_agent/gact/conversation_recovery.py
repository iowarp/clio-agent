"""Conversation-owner recovery algorithms; no independent state or worker."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from clio_agent.arc.task_types import (
    AssignmentDetails,
    ContextBoundary,
    MailItem,
    RecipientInput,
    TaskProgress,
    TaskSnapshot,
)
from clio_agent.errors import ClioError
from clio_agent.gact import conversation_controls, conversation_restart_hold
from clio_agent.gact.native_work import now
from clio_agent.gact.session_input import (
    HELD_BY_RESTART,
    HELD_BY_STOP,
    input_delivery,
    withdraw_assignment_input,
)
from clio_agent.gact.session_mail import StagedInput
from clio_agent.gact.task_access import TaskCaller
from clio_agent.gact.task_history import RecordingUnconfirmed, TaskHistory
from clio_agent.gact.task_publication import publish_task_notice, task_owner_recipient

if TYPE_CHECKING:
    from concurrent.futures import Future

    from clio_agent.gact.conversation_assignments import ConversationSegment
    from clio_agent.gact.conversations import (
        Conversations,
    )


def _input_committed(self: Conversations, staged: StagedInput) -> None:
    """Derive A2UI display state only after the Core input acknowledgement."""
    from clio_agent.gact.session_store import project_committed_feedback

    for sid in {
        item.recipient_session for item in staged.items if item.kind in {"human", "composer"}
    }:
        messages = self.app.state.messages
        resident = getattr(messages, "get_if_resident", messages.get)(sid)
        if resident is not None:
            project_committed_feedback(self.history, sid, resident)
    for item in staged.items:
        if item.kind not in {"a2ui", "question_answer", "human"} or (
            item.kind == "human" and not item.id.startswith("a2ui:")
        ):
            continue

        def update(item: MailItem = item) -> None:
            from clio_agent.gact.a2ui_actions.record import mark_a2ui_action_consumed

            content = self.history.read_content(item.content)
            metadata = content.get("metadata") if isinstance(content, dict) else None
            session_id = item.recipient_session
            if item.kind == "question_answer":
                task = self.history.task_snapshot(item.handle or "")
                if (
                    task is None
                    or task_owner_recipient(self.history, task) != item.recipient_session
                ):
                    return  # A subscriber cannot acknowledge the owner's receipt.
                action = content.get("source_action") if isinstance(content, dict) else None
                if not isinstance(action, dict):
                    return
                session_id = str(action["session_id"])
                metadata = {
                    "a2ui_action": action["action_id"],
                    "surface_id": action["surface_id"],
                }
            mark_a2ui_action_consumed(
                self.app,
                session_id,
                metadata if isinstance(metadata, dict) else None,
            )

        def settle(item: MailItem = item, update: Callable[[], None] = update) -> None:
            update()
            self.history.display_settled(item)

        async def project(settle: Callable[[], None] = settle) -> None:
            await self.history.io.run(settle)

        try:
            settle()
        except Exception:
            logger.exception("Confirmed input display projection remains pending id=%s", item.id)
            if self._loop is None:
                raise
            self._loop.call_soon_threadsafe(
                self.recovery.defer, "a2ui-consumed:" + item.id, project
            )


def _restore_input_projections(self: Conversations) -> None:
    """Repair display receipts from confirmed inputs, without redelivering mail."""
    _repair_workflow_references(self)
    items = self.history.acknowledged_mail(("a2ui", "question_answer", "human"))
    self._input_committed(StagedInput(items, ()))


_ASSIGNMENT_KINDS = frozenset({"Session", "Subagent"})
#: Activities of an assignment a restart interrupted (:func:`_restore_assignment`).
_RESUMED_ACTIVITIES = frozenset({"busy", "executing", "stopping", "interrupted", "recovering"})
#: What a subagent the restart interrupted reads as, to its parent and in its own record.
RESTART_STOPPED_MESSAGE = (
    "This background agent stopped when CLIO restarted and did not continue on its own. "
    "Its conversation history is saved, and any changes it already made may still be in place. "
    "Send it a message to continue, run it again, or cancel it."
)


#: What a top-level session the restart interrupted reads as in its own assignment record.
RESTART_SESSION_STOPPED_MESSAGE = (
    "This conversation stopped when CLIO restarted and paused instead of continuing on its own. "
    "Your messages and earlier progress are saved; send a message whenever you want to continue."
)


def resumes_after_restart(app: Any, session_id: str) -> bool:
    """Whether the restart's recovery continues ``session_id``'s interrupted turn itself.

    Always ``False``: a backend restart never starts a turn or spends on the person's
    behalf automatically. Interrupted replies stay retryable and pending mail waits for
    the person.
    """
    _ = (app, session_id)
    return False


def open_work_sessions(history: TaskHistory) -> list[str]:
    """Conversations with open work, oldest first, read from the open records alone.

    Open tasks (``t~``), undelivered mail (``m~``) and owed display repairs (``d~``)
    each name the conversation they belong to; no conversation tree is loaded.
    """
    oldest: dict[str, str] = {}
    for name, row in history.index.open_records():
        session_id = str(row.get("session_id", ""))
        if not session_id or name.startswith("w~"):
            continue
        created = str(row.get("created_at", "") or "~")  # undated records sort last
        if created < oldest.get(session_id, "~~"):
            oldest[session_id] = created
    return sorted(oldest, key=lambda sid: (oldest[sid], sid))


def _open_tasks(history: TaskHistory, session_id: str) -> list[tuple[str, str]]:
    """``(handle, kind)`` of the open tasks one conversation owns, from its ``t~`` records."""
    return [
        (str(row.get("handle", "")), str(row.get("kind", "")))
        for _name, row in history.index.open_records("t~")
        if str(row.get("session_id", "")) == session_id
    ]


def _repair_workflow_references(self: Conversations) -> None:
    """Repair flow checkpoint owner pointers (``w~`` records), which no conversation owns."""
    from clio_agent.flows.journal import repair_run_reference
    from clio_agent.gact.task_index_writes import reconcile_open

    reconcile_open(self.history, prefix="w~")
    for root in self.history.pending_workflow_references():
        try:
            repair_run_reference(self.app, root)
        except ValueError as error:
            logger.exception("Flow checkpoint reference unavailable root=%s", root)
            self.history.workflow_reference_unavailable(root, str(error))
        except (OSError, ClioError, RecordingUnconfirmed) as error:
            logger.exception(
                "Flow checkpoint reference repair pending root=%s error_type=%s",
                root,
                type(error).__name__,
            )

            async def repair(root: str = root) -> None:
                await self.history.io.run(repair_run_reference, self.app, root)

            if self._loop is not None:
                self._loop.call_soon_threadsafe(
                    self.recovery.defer, "workflow-reference:" + root, repair
                )


async def on_core_ready(self: Conversations) -> None:
    """After Core recovery: finish the restore it interrupted, then reopen admission."""
    if self._restoring:
        await self.restore()
    if self.history.requires_recovery:
        return
    await self.history.io.run(self.app.state.questions.restore)
    await self.app.state.question_events.restore()
    await self.history.io.run(self._restore_input_projections)
    self.signal_pending()


async def restore(self: Conversations) -> None:
    """Recover every conversation with open work, oldest first; then admission opens.

    The obligations lane (:mod:`clio_agent.gact.obligations`) runs the same
    per-conversation recovery in the background after startup; this whole pass serves
    Core recovery and the owner contracts. Dormant assignments do not wake.
    """
    try:
        await self.history.io.run(_repair_workflow_references, self)
        if self.history.requires_recovery:
            return
        for session_id in await self.history.io.run(open_work_sessions, self.history):
            await restore_session(self, session_id)
            if self.history.requires_recovery:
                return  # The existing readiness callback resumes this same restoration.
    except (OSError, ClioError, RecordingUnconfirmed):
        # Reads can fail before any confirmed writer has armed recovery. Keep
        # admission held and enlist the existing readiness callback for both.
        self.history.requires_recovery = True
        logger.exception("Assignment restoration awaits Core recovery")
        return
    self._restoring = False


async def restore_session(self: Conversations, session_id: str) -> None:
    """Recover one conversation's open work, reading only that conversation's records.

    In order: close its stale open records, repair owed displays from committed input,
    project accepted pending feedback, finish posting its Questions, reattach its native
    work and register its external MCP work, then recover its interrupted assignments.
    Admission for the conversation stays held until the caller (the obligations lane)
    releases it.
    """
    from clio_agent.gact.session_store import project_accepted_mail_messages
    from clio_agent.gact.task_index_writes import reconcile_open

    history = self.history

    def records_and_displays() -> None:
        reconcile_open(history, session_id=session_id)
        items = history.acknowledged_mail(("a2ui", "question_answer", "human"), session_id)
        if items:
            self._input_committed(StagedInput(items, ()))
        pending = history.pending_mail(session_id)
        if pending:
            project_accepted_mail_messages(self.app, history, session_id, pending)

    await write_transcript(self, session_id, records_and_displays)
    if history.requires_recovery:
        return
    await history.io.run(self.app.state.questions.restore, session_id)
    await self.app.state.question_events.restore(session_id)
    tasks = await history.io.run(_open_tasks, history, session_id)
    native = getattr(self.app.state, "native_tools", None)
    if native is not None and tasks:
        await native.restore(tuple(handle for handle, _kind in tasks))
    external = getattr(self.app.state, "external_tasks", None)
    if external is not None:
        await external.restore(tuple(handle for handle, kind in tasks if kind == "MCP"))
    for handle, kind in tasks:
        if kind in _ASSIGNMENT_KINDS:
            await _restore_assignment(self, handle)
    await hold_after_restart(self, session_id)


async def write_transcript(self: Conversations, session_id: str, write: Callable[[], Any]) -> None:
    """Run one recovery write of a transcript, ordered with undo, rewind and clear.

    Those read the conversation, decide, then replace it. The lock they hold for that
    keeps recovery from adding a message in between, which the replacement would drop.
    """
    from clio_agent.gact.routes.transcript_change import transcript_write_locks

    async with transcript_write_locks(self.app, (session_id,)):
        await self.history.io.run(write)


async def hold_after_restart(
    self: Conversations, session_id: str, *, interrupted: bool = False
) -> None:
    """Leave a conversation's pre-restart work waiting for the person, and say so in it."""
    await write_transcript(
        self,
        session_id,
        partial(
            conversation_restart_hold.hold,
            self.app,
            session_id,
            boot_id=self._boot_id,
            restarted_at=self._boot_started_at,
            interrupted=interrupted,
        ),
    )


async def _restore_assignment(self: Conversations, handle: str) -> None:
    """Replay one assignment owner's retained observations, never operations.

    A top-level session the restart interrupted is continued with a recovery notice; a
    subagent is not (:func:`_stop_interrupted_subagent`): its parent decides.
    """
    task = await self.history.io.run(self.history.task_snapshot, handle)
    if task is None or task.kind not in {"Session", "Subagent"}:
        return
    if not self.supports_execution(task):
        return  # Retained unavailable work is not converted into local execution.
    if task.terminal_at is not None:
        # Canonical outcomes can outlive a failed notice write. Historical
        # delivery remains governed by migration; never guess its receipt.
        if task.settlement in {"confirmed", "never_started"} and task.result is not None:
            await self.history.io.run(publish_task_notice, self.history, task)
        return
    if await self.history.io.run(self.history.latest_assignment, task.owner.session_id) != task:
        return
    session = await self.history.io.run(self.sessions.get, task.owner.session_id)  # a Core read
    try:
        details = (
            AssignmentDetails.model_validate(
                await self.history.io.run(self.history.read_content, task.details)
            )
            if task.details is not None
            else AssignmentDetails()
        )
    except ValueError:
        logger.exception("Assignment history unavailable handle=%s", task.handle)
        unavailable_task: TaskSnapshot = task

        def unavailable(task: TaskSnapshot = unavailable_task) -> None:
            with self.history.serialized():
                current = self.history.task_snapshot(task.handle)
                if current is None or current.terminal_at is not None:
                    return
                message = (
                    "Saved details for this conversation's interrupted run could not be read, "
                    "so CLIO paused it. Check recent files or outputs before continuing."
                )
                if current.status == "task_state_uncertain" and current.progress.message == message:
                    return
                observed = current.model_copy(
                    update={
                        "status": "task_state_uncertain",
                        "activity": "unavailable",
                        "progress": TaskProgress(message=message),
                        "attention_episode": current.attention_episode
                        or "assignment-history:" + current.handle,
                        "supported_actions": ("observe", "wait", "get_result"),
                    }
                )
                self.history.record_snapshot(observed, observation_id=uuid4().hex)
                publish_task_notice(
                    self.history, observed, episode=observed.attention_episode or ""
                )

        await self.history.io.run(unavailable)
        return
    self.arm_deadline(handle, details.execution_deadline)
    if task.cancellation_requested_at is not None:
        self.retain_control(
            conversation_controls.cancellation_key(task),
            asyncio.create_task(conversation_controls._cancel_subtree(self, task)),
        )
        return
    if (
        task.activity == "paused"
        or session is not None
        and session.metadata.get("agent_paused")
        and session.metadata.get("agent_paused_assignment", task.handle) == task.handle
    ):
        self._paused[task.owner.session_id] = task.handle
        return
    if task.activity not in _RESUMED_ACTIVITIES:
        return
    startup_error = await self.history.io.run(
        self.sessions.startup_retirement_error, task.owner.session_id
    )
    if startup_error:
        # Admission never runs this session again: settle with the typed outcome now.
        await self.history.io.run(_startup_unconfirmed, self, task.handle, startup_error)
        return
    if task.kind == "Subagent":
        parent_sid = await self.history.io.run(_stop_interrupted_subagent, self, task.handle)
        if parent_sid and parent_sid != task.owner.session_id:
            await hold_after_restart(self, parent_sid)
        return

    def stop_session(task: TaskSnapshot | None = task) -> None:
        if task is None:
            raise ValueError("Recovery assignment is unavailable")
        with self.history.serialized():
            details = _details(self, task)
            _committed, boundary = _restore_cut_off_turn(self, task, details)
            detail_ref = self.history.write_content(
                task.owner.session_id,
                details.model_copy(update={"context": boundary}).model_dump(mode="json"),
            )
            self.history.record_snapshot(
                task.model_copy(
                    update={
                        "activity": "stopped",
                        "details": detail_ref,
                        "progress": task.progress.model_copy(
                            update={"message": RESTART_SESSION_STOPPED_MESSAGE}
                        ),
                        "updated_at": now(),
                    }
                ),
                observation_id=uuid4().hex,
            )

    await self.history.io.run(stop_session)
    await hold_after_restart(self, task.owner.session_id, interrupted=True)


def _stop_interrupted_subagent(self: Conversations, handle: str) -> str | None:
    """Record that the restart interrupted a subagent; its parent decides what follows.

    Nothing resumes it. Its undelivered input is held, and is delivered with the next
    message the subagent receives (nobody cancelled it, unlike a Stop); the assignment reads
    ``stopped`` with :data:`RESTART_STOPPED_MESSAGE`, and that notice reaches the parent
    (whose session ID is returned so the caller can place the parent on restart hold).
    """
    with self.history.serialized():
        current = self.history.task_snapshot(handle)
        if (
            current is None
            or current.terminal_at is not None
            or current.activity not in _RESUMED_ACTIVITIES
        ):
            return None
        sid = current.owner.session_id
        acknowledged = self.history.acknowledged_notifications(sid)
        for item in self.history.pending_mail(sid):
            if (
                item.delivery == "eligible"
                and item.id not in acknowledged
                and not self.history.mail_withdrawn(sid, item.id)
            ):
                self.history.update_mail(
                    input_delivery(item, held=True, reason=HELD_BY_RESTART),
                    expected_revision=item.revision,
                )
        episode = "restart:" + uuid4().hex
        observed = current.model_copy(
            update={
                "activity": "stopped",
                "progress": current.progress.model_copy(
                    update={"message": RESTART_STOPPED_MESSAGE}
                ),
                "attention_episode": episode,
                "updated_at": now(),
            }
        )
        self.history.record_snapshot(observed, observation_id=uuid4().hex)
        _restore_cut_off_turn(self, current, _details(self, current))
        notice = self.history.write_content(
            sid,
            {
                "handle": observed.handle,
                "status": observed.status,
                "activity": observed.activity,
                "episode": episode,
                "message": RESTART_STOPPED_MESSAGE,
            },
        )
        publish_task_notice(self.history, observed, episode=episode, attention_content=notice)
        return task_owner_recipient(self.history, observed)


def _details(self: Conversations, task: TaskSnapshot) -> AssignmentDetails:
    return (
        AssignmentDetails.model_validate(self.history.read_content(task.details))
        if task.details is not None
        else AssignmentDetails()
    )


def _restore_cut_off_turn(
    self: Conversations, task: TaskSnapshot, details: AssignmentDetails
) -> tuple[RecipientInput | None, ContextBoundary | None]:
    """The assignment's confirmed input and context boundary, with the calls its cut-off
    turn lost written back into that scope. A stopped subagent gets them too, so the
    message that next wakes it reads them."""
    from clio_agent.gact.context import scope_epoch

    committed = self.history.latest_input(task.handle, epoch=details.context_epoch)
    boundary = committed.boundary if committed is not None else details.context
    if boundary is not None and scope_epoch(boundary.scope) != details.context_epoch:
        boundary = None
    # A call left without a result is given one when the next forward folds the
    # scope (agents.context_repair), whatever state the assignment settled in.
    # A call cut off before its step was recorded is not in the scope at all.
    if boundary is not None and committed is not None:
        _restore_lost_calls(self, task, boundary.scope, committed.turn_id)
    return committed, boundary


def _restore_lost_calls(self: Conversations, task: TaskSnapshot, scope: str, turn_id: str) -> None:
    """Write the interrupted turn's lost calls into the assignment's scope (lost_model_calls).

    A scope that cannot be read or written keeps its calls missing, reported typed; the
    recovery itself still continues the assignment.
    """
    from clio_agent.gact.agents.context_errors import ContextReadError, ContextWriteError
    from clio_agent.gact.lost_model_calls import CONTEXT_RESTORED, restore_lost_calls

    try:
        restore_lost_calls(self.app, self.history, task.owner.session_id, scope, turn_id)
    except (ContextReadError, ContextWriteError) as error:
        logger.exception(
            "Assignment recovery reason=%s_failed handle=%s scope=%s error_type=%s",
            CONTEXT_RESTORED,
            task.handle,
            scope,
            type(error).__name__,
        )


def _startup_unconfirmed(self: Conversations, handle: str, message: str) -> None:
    """Settle an assignment whose SessionStart settlement is unconfirmed after a restart.

    The restart interrupted the session's startup after its ``started`` receipt: its
    hook processes and effects are unknown, so the session is never admitted again and
    hooks are never replayed (``SessionStore.startup_retirement_error``). The work is
    still an obligation of this start: it ends as ``task_state_uncertain`` with that
    reason, exactly as a turn that hit the same gate does (``_finish_segment``), and
    the notice reaches its owner, so a waiting parent receives a typed outcome.
    """
    with self.history.serialized():
        current = self.history.task_snapshot(handle)
        if current is None or current.terminal_at is not None:
            return
        if current.status == "task_state_uncertain" and current.progress.message == message:
            return
        observed = current.model_copy(
            update={
                "status": "task_state_uncertain",
                "activity": "yielded",
                "settlement": "unknown",
                "progress": current.progress.model_copy(update={"message": message}),
                "attention_episode": current.attention_episode or uuid4().hex,
                "updated_at": now(),
            }
        )
        self.history.record_snapshot(observed, observation_id=uuid4().hex)
        publish_task_notice(self.history, observed, episode=observed.attention_episode or "")


logger = logging.getLogger(__name__)


def arm_deadline(self: Conversations, handle: str, deadline: str | None) -> None:
    """Own only an explicit assignment limit; its callback uses ordinary cancellation."""
    previous = self._deadlines.pop(handle, None)
    if previous is not None:
        previous.cancel()
    if deadline is None or self._closing or self._loop is None:
        return
    expires = datetime.fromisoformat(deadline)
    if expires.tzinfo is None:
        raise ValueError("An execution deadline requires a timezone")

    async def expire() -> None:
        def due() -> TaskSnapshot | None:
            with self.history.serialized():
                task = self.history.task_snapshot(handle)
                if task is None or task.terminal_at is not None or task.details is None:
                    return None
                details = AssignmentDetails.model_validate(self.history.read_content(task.details))
                if details.execution_deadline != deadline:
                    return None
                if datetime.now(timezone.utc) < expires:
                    if self._loop is not None:
                        self._loop.call_soon_threadsafe(self.arm_deadline, handle, deadline)
                    return None
                if task.cancellation_requested_at is not None:
                    return None
                return task

        task = await self.history.io.run(due)
        if task is not None:
            await self.cancel(TaskCaller(task.owner.session_id, task.owner.human_id), task.handle)

    def elapsed() -> None:
        self._deadlines.pop(handle, None)

        async def enforce() -> None:
            try:
                await expire()
            except Exception as error:
                logger.exception(
                    "Task boundary reason=execution_deadline_recording_unconfirmed error_type=%s",
                    type(error).__name__,
                )
                try:
                    task = await self.history.io.run(self.history.task_snapshot, handle)
                    if task is not None and task.terminal_at is None:
                        await self.cancel(
                            TaskCaller(task.owner.session_id, task.owner.human_id), handle
                        )
                finally:
                    self.recovery.defer("execution-deadline:" + handle, expire)

        self.retain_control("execution-deadline:" + handle, asyncio.create_task(enforce()))

    self._deadlines[handle] = self._loop.call_later(
        max(0.0, (expires - datetime.now(timezone.utc)).total_seconds()), elapsed
    )


async def _confirm_segment_write[T](history: TaskHistory, action: Callable[[], T]) -> T:
    """Retain a finite Core write through Stop before reconciling segment retirement."""
    recording = asyncio.create_task(history.io.run(action))
    interrupted = False
    while not recording.done():
        try:
            await asyncio.shield(recording)
        except asyncio.CancelledError:
            interrupted = True
    result = recording.result()
    if interrupted:
        raise asyncio.CancelledError
    return result


#: Typed reason of a turn stopped before it began whose outcome could not be written.
STOPPED_TURN_UNSETTLED = "stopped_turn_unsettled"


async def _settle_unstarted_turn(self: Conversations, segment: ConversationSegment) -> None:
    """Run a turn the Stop reached before it began, so that it settles like any other.

    A Stop during admission discards the admitted coroutine, or cancels it before the
    turn's own code runs, and nobody else would complete the message. The slot is still
    held and its cancel token is set, so the turn ends at its first checkpoint: the
    cancelled reply is recorded, its event published and the session let go.
    """
    try:
        await self.run_segment(segment)
    except Exception:
        logger.exception(
            "Stopped turn has no recorded outcome reason=%s session=%s turn_id=%s",
            STOPPED_TURN_UNSETTLED,
            segment.session_id,
            segment.turn_id,
        )


async def _retired_segment(
    self: Conversations, segment: ConversationSegment, *, stopped: bool
) -> None:
    """Reconcile Stop once, after physical retirement and before slot release."""
    from clio_agent.gact.conversation_assignments import observe_child_lifecycle
    from clio_agent.gact.read_only_outcomes import outcomes_recorded
    from clio_agent.gact.runtime.turn_cancellation_info import turn_cancelled_by_shutdown

    await outcomes_recorded(self.app)  # read-only calls' records, written behind replies
    task = self.history.task_snapshot(segment.assignment.handle)
    if task is not None and task.kind == "Subagent" and task.terminal_at is not None:
        await self.history.io.run(observe_child_lifecycle, self, task, started=False)
    if not stopped:
        return
    sid, handle = segment.session_id, segment.assignment.handle
    # The service stopping (uvicorn asked to exit) reads like the owner's own close,
    # even before the drain sets it: interrupted, resumed after the restart (CC-F4).
    closing = self._closing or turn_cancelled_by_shutdown(self.app)
    if not segment.began.is_set() and not closing:
        await _settle_unstarted_turn(self, segment)
    identity = "stop:" + segment.turn_id
    self._model_recording.setdefault(sid, set()).add(identity)

    def record() -> None:
        with self.history.serialized():
            self.note_startup_interruption(sid)
            current = self.history.task_snapshot(handle)
            latest = self.history.latest_assignment(sid)
            if current is None or latest is None or latest.handle != handle:
                return
            if current.cancellation_requested_at is not None:
                withdraw_assignment_input(self.history, sid, handle)
            elif not closing and not self.model_paused(sid):
                pending = self.history.mail_item(sid, segment.trigger.id)
                if (
                    pending == segment.trigger
                    and pending.delivery == "eligible"
                    and pending.id not in self.history.acknowledged_notifications(sid)
                    and not self.history.mail_withdrawn(sid, pending.id)
                ):
                    self.history.update_mail(
                        input_delivery(pending, held=True, reason=HELD_BY_STOP),
                        expected_revision=pending.revision,
                    )
            if current.terminal_at is None:
                self.history.record_snapshot(
                    current.model_copy(
                        update={
                            "activity": "cancelling"
                            if current.cancellation_requested_at
                            else "interrupted"
                            if closing
                            else "paused"
                            if self.model_paused(sid)
                            else "stopped",
                            "updated_at": now(),
                        }
                    ),
                    observation_id=uuid4().hex,
                )

    async def confirm() -> None:
        await _confirm_segment_write(self.history, record)
        self._recording_confirmed(sid, identity)

    try:
        await confirm()
    except Exception:
        logger.exception("Stopped input recording remains unconfirmed session=%s", sid)
        self.recovery.defer("conversation-stopped:" + handle + ":" + segment.turn_id, confirm)


#: Typed reason of a pending-mail recheck whose Core read failed (no silent fallback).
PENDING_RECHECK_FAILED = "pending_mail_recheck_failed"


def signal_pending_sessions(self: Conversations, loop: asyncio.AbstractEventLoop) -> None:
    """Signal every conversation with indexed pending mail.

    The index is a Core read, so it runs on the history's Core IO lane; the signals are
    delivered on the owner loop once it lands. Callable from the loop or any thread."""

    def deliver(done: Future[tuple[str, ...]]) -> None:
        if done.cancelled():
            return
        error = done.exception()
        if error is not None:
            logger.error("%s error=%r", PENDING_RECHECK_FAILED, error)
            return
        if not self._closing:
            for sid in done.result():
                self.runner.signal(sid)

    pending = self.history.io.submit(self.history.pending_sessions)
    pending.add_done_callback(lambda done: loop.call_soon_threadsafe(deliver, done))
