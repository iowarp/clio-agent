"""Conversation-owner assignments algorithms; no independent state or worker."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from clio_agent.arc.task_types import (
    AssignmentDetails,
    AssignmentEvidence,
    AssignmentTurn,
    BackendReference,
    ContextBoundary,
    CoordinationGrant,
    CoreReference,
    DeferredCompletion,
    MailItem,
    TaskOwner,
    TaskSnapshot,
    argument_digest,
)
from clio_agent.gact.assignment_pending import pending_work
from clio_agent.gact.assignment_response import assignment_failure, assignment_outputs
from clio_agent.gact.fleet.child_model import warm_model_catalog
from clio_agent.gact.fleet.guard import guard_spending
from clio_agent.gact.native_work import now
from clio_agent.gact.session_input import input_delivery
from clio_agent.gact.task_access import TaskCaller
from clio_agent.gact.task_publication import publish_task_notice
from clio_agent.gact.turn_settle_status import publish_turn_settled_status
from clio_agent.hooks import subagents
from clio_agent.hooks.lifecycle import keep_context
from clio_agent.hooks.subagents import Starting

if TYPE_CHECKING:
    from clio_agent.gact.conversations import (
        Conversations,
    )


#: The task as the caller wrote it, on a child whose ``subagent_start`` hooks changed it.
ASKED_TASK_KEY = "asked_task"


def asked_task(session: Any) -> str | None:
    """The task the caller gave a child, when a hook gave the child another one."""
    return (getattr(session, "metadata", None) or {}).get(ASKED_TASK_KEY)


@dataclass(frozen=True)
class ConversationSegment:
    """One execution segment of an existing finite assignment."""

    session_id: str
    assignment: TaskSnapshot
    turn_id: str
    trigger: MailItem
    text: str
    context_epoch: str = ""
    context_epoch_after: str | None = None
    #: Set once the turn itself began: from there on it settles its own outcome.
    began: threading.Event = field(default_factory=threading.Event, compare=False)


@dataclass(frozen=True)
class ConversationOutcome:
    """The conversation program's result, separate from assignment disposition."""

    outputs: dict[str, Any]
    disposition: str | None = None
    context: ContextBoundary | None = None
    error: dict[str, Any] | None = None
    input_hold: str | None = None
    waiting_for_input: bool = False
    status_after_recording: Literal["idle", "error"] | None = None
    error_status: Literal["failed", "cancelled"] = "failed"
    output_run_id: str | None = None


def note_startup_interruption(self: Conversations, sid: str) -> None:
    """Retain settled-but-uncertain startup effects in the ordinary Core input lane."""
    session = self.sessions.get(sid)
    if session is None or session.creation_hook_state != "interrupted":
        return
    with self.history.serialized(writing=True):
        identity = "startup-interrupted:" + sid
        current = self.history.latest_assignment(sid)
        if current is None:
            raise ValueError("Interrupted startup has no owning assignment")
        original = self.history.mail_item(sid, identity)
        if (
            original is not None
            and original.handle != current.handle
            and self.history.mail_withdrawn(sid, identity)
        ):
            identity += ":" + current.handle
        if self.history.mail_item(sid, identity) is not None:
            return
        message = (
            "Startup hooks for this conversation stopped before finishing when CLIO was "
            "interrupted. CLIO did not run them again; check any setup steps they perform "
            "before continuing."
        )
        content = (
            original.content
            if original is not None
            else self.history.write_content(
                sid,
                {
                    "message": message,
                    "session_id": sid,
                    "hook_state": "interrupted",
                    "effects": "unconfirmed",
                    "cleanup": "confirmed",
                },
            )
        )
        if current.terminal_at is None:
            observed = current
            if current.progress.message != message:
                observed = current.model_copy(
                    update={
                        "progress": current.progress.model_copy(update={"message": message}),
                        "updated_at": now(),
                    }
                )
                self.history.record_snapshot(observed, observation_id=uuid4().hex)
            publish_task_notice(self.history, observed, episode=identity, attention_content=content)
        # Last confirmed write: a retry must not mistake a partially published
        # owner notice for a fully prepared input. The content is address-stable.
        self.history.record_mail(
            MailItem(
                id=identity,
                recipient_session=sid,
                kind="hook",
                content=content,
                created_at=now(),
                handle=current.handle,
                episode=identity,
            )
        )


def clear_model_context(self: Conversations, sid: str, question: str, boundary: str) -> None:
    """Confirm one exact Question epoch without erasing history or replaying accepted work."""
    with self.history.serialized():
        current = self.history.latest_assignment(sid)
        if current is None:
            raise ValueError("Plan context owner is unavailable")
        details = (
            AssignmentDetails.model_validate(self.history.read_content(current.details))
            if current.details
            else AssignmentDetails()
        )
        if details.context_epoch == question:
            return
        self.runner.request_stop(sid)  # close the old segment before any uncertain epoch write
        reference = self.history.write_content(
            sid,
            details.model_copy(
                update={
                    "context_epoch": question,
                    "context_epoch_after": boundary,
                    "context": None,
                    "last_output": None,
                    "yield_turn_id": None,
                }
            ).model_dump(mode="json"),
        )
        self.history.record_snapshot(
            current.model_copy(update={"details": reference}), observation_id=uuid4().hex
        )


async def close_child(self: Conversations, task: TaskSnapshot) -> None:
    """A settled child's pages and servers close with it, or with its last script (BR6).

    For one that was cancelled the ``subagent_stop`` hooks see it here: the others were asked
    before their answer was recorded (:func:`before_answer`).
    """
    if task.kind != "Subagent":
        return
    from clio_agent.gact.child_servers import close_child_servers  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.gact.session_processes import close_child_pages  # noqa: PLC0415

    def close() -> None:
        close_child_pages(task.owner.session_id)
        close_child_servers(self.app, task.owner.session_id)  # its own servers close too

    await self.history.io.run(close)
    if task.status == "cancelled":
        await run_off_loop(subagents.stopped, self.app, task)


async def before_answer(
    self: Conversations, segment: ConversationSegment, outcome: ConversationOutcome
) -> ConversationOutcome:
    """The outcome as the ``subagent_stop`` hooks leave it, when ``segment`` ends a subagent."""
    if segment.assignment.kind != "Subagent":
        return outcome

    def ends() -> TaskSnapshot | None:
        with self.history.serialized():
            current = self.history.task_snapshot(segment.assignment.handle)
            if (
                current is None
                or current.turn != segment.assignment.turn
                or current.terminal_at is not None
                or current.cancellation_requested_at is not None
            ):
                return None
            details = (
                AssignmentDetails.model_validate(self.history.read_content(current.details))
                if current.details
                else AssignmentDetails()
            )
            return current if _settling(self, segment, outcome, current, details).ends else None

    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

    task = await self.history.io.run(ends)
    if task is None:
        return outcome
    return await run_off_loop(subagents.finished, self.app, task, outcome)


@dataclass(frozen=True)
class _Settling:
    """What a segment's outcome does to its assignment."""

    disposition: str
    has_error: bool
    startup_error: str | None
    #: The assignment is over with it.
    ends: bool


def _settling(
    self: Conversations,
    segment: ConversationSegment,
    outcome: ConversationOutcome,
    current: TaskSnapshot,
    details: AssignmentDetails,
) -> _Settling:
    pending = pending_work(self.history, segment.session_id, current.handle)
    dependencies = [self.history.task_snapshot(handle) for handle in details.dependencies]
    session = self.sessions.get(segment.session_id)
    if session is None:
        raise ValueError("Assignment session is no longer available")
    has_work = (
        any(task is not None and task.terminal_at is None for task in pending)
        or any(task is None or task.terminal_at is None for task in dependencies)
        or bool(session.metadata.get("execution_gate"))
        or any(
            item.delivery == "eligible" and self.eligible(segment.session_id, item)
            for item in self.history.pending_mail(segment.session_id)
        )
    )
    gated = bool(session.metadata.get("execution_gate")) or any(
        task is not None
        and task.kind == "Question"
        and task.tool in {"hook_defer", "plan_exit"}
        and task.owner.assignment_id == current.handle
        and task.terminal_at is None
        for task in pending
    )
    startup_error = self.sessions.startup_retirement_error(segment.session_id)
    # A standing assignment's check never completes it, so it publishes no
    # outcome that would wake its owner (agent-task-native-v3 §3).
    disposition = (
        "yield"
        if gated or startup_error or details.standing
        else outcome.disposition or ("yield" if has_work else "complete")
    )
    if disposition not in {"yield", "complete"}:
        raise ValueError("Invalid assignment disposition")
    # Empty presentation on a wake is not an execution failure while the
    # assignment still owns pending work. Retain the diagnostic in last_output;
    # genuine provider failures and explicit completion retain their outcome.
    presentation_only = (
        has_work
        and outcome.disposition != "complete"
        and outcome.error is not None
        and outcome.error.get("error") == "empty_response"
        and outcome.error.get("recoverable") is True
    )
    has_error = outcome.error is not None and not presentation_only
    ends = not startup_error and not gated and (has_error or disposition == "complete")
    return _Settling(disposition, has_error, startup_error, ends)


def _new_assignment(
    self: Conversations,
    sid: str,
    description: str | None,
    human_id: str,
    *,
    predecessor: TaskSnapshot | None = None,
    parent: TaskSnapshot | None = None,
    invocation_id: str,
    handle: str | None = None,
    initial_details: AssignmentDetails | None = None,
    fork_of: str | None = None,
    tool: str = "conversation",
    label: str | None = None,
    wake_trigger: str | None = None,
) -> TaskSnapshot:
    startup_error = self.sessions.startup_retirement_error(sid)
    if startup_error:
        raise ValueError(startup_error)
    if predecessor is not None and predecessor.terminal_at is None:
        raise ValueError("An active assignment must settle before a successor is created")
    if predecessor is not None and parent is None and predecessor.owner.parent_handle:
        parent = self.history.task_snapshot(predecessor.owner.parent_handle)
        if parent is not None:
            successor_parent = self.history.latest_assignment(parent.owner.session_id)
            if successor_parent is not None:
                parent = successor_parent
    if parent is not None:
        self.require_admission(parent)
    handle, stamp = handle or "task_" + uuid4().hex, now()
    previous_details = (
        AssignmentDetails.model_validate(self.history.read_content(predecessor.details))
        if predecessor is not None and predecessor.details is not None
        else None
    )
    parent_input = self.history.latest_input(parent.handle) if parent is not None else None
    details = self.history.write_content(
        sid,
        (initial_details or AssignmentDetails())
        .model_copy(
            update={
                "predecessor": predecessor.handle if predecessor is not None else None,
                "standing": previous_details.standing
                if previous_details is not None
                else bool(initial_details and initial_details.standing),
                "context": previous_details.context if previous_details is not None else None,
                "context_epoch": previous_details.context_epoch if previous_details else "",
                "context_epoch_after": previous_details.context_epoch_after
                if previous_details
                else None,
                "input_evidence": previous_details.input_evidence
                if previous_details is not None
                else (initial_details.input_evidence if initial_details is not None else ()),
                "evidence_assignment": previous_details.evidence_assignment
                if previous_details is not None
                else initial_details.evidence_assignment
                if initial_details is not None
                else None,
                "parent_turn_id": parent_input.turn_id
                if parent_input is not None
                else previous_details.parent_turn_id
                if previous_details is not None
                else None,
            }
        )
        .model_dump(mode="json"),
    )
    session = self.sessions.get(sid)
    if session is None:
        raise ValueError("Assignment session is unavailable")
    task = TaskSnapshot(
        handle=handle,
        kind="Subagent" if parent is not None else "Session",
        owner=TaskOwner(
            human_id=human_id,
            session_id=sid,
            assignment_id=handle,
            parent_handle=parent.handle if parent is not None else None,
        ),
        label=(label.strip() if isinstance(label, str) and label.strip() else session.title),
        description=description,
        description_missing=description is None,
        invocation_id=invocation_id,
        tool=tool,
        created_at=stamp,
        updated_at=stamp,
        backend=BackendReference(owner="conversation", server="clio", session=sid, task_id=handle),
        raw_status="active",
        status="active",
        activity="queued",
        details=details,
        resource_id=predecessor.resource_id if predecessor is not None else None,
        fork_of=fork_of,
        wake_trigger=wake_trigger,
        supported_actions=(
            "observe",
            "wait",
            "message",
            "pause",
            "resume",
            "cancel",
            "restart",
        ),
    )
    self.history.record_snapshot(task, observation_id=uuid4().hex)
    if self._loop is not None:
        self._loop.call_soon_threadsafe(
            self.arm_deadline,
            task.handle,
            initial_details.execution_deadline if initial_details else None,
        )
    return task


def _settled_turns(
    task: TaskSnapshot,
    details: AssignmentDetails,
    status: str,
    stamp: str,
    result: CoreReference,
    output_run_id: str | None,
) -> tuple[AssignmentTurn, ...]:
    """Pin the completing segment with its result before a follow-up can reopen the handle."""
    if task.kind != "Subagent" or status != "completed":
        output_run_id = None
    if not output_run_id and task.turn == 1 and not details.turns:
        return details.turns
    entry = AssignmentTurn(
        turn=task.turn,
        invocation_id=details.active_turn_invocation or task.invocation_id,
        status=status,
        started_at=details.active_turn_started_at or task.created_at,
        terminal_at=stamp,
        result=result,
        output_run_id=output_run_id,
    )
    return (*(prior for prior in details.turns if prior.turn != task.turn), entry)


def _finish_segment(
    self: Conversations, segment: ConversationSegment, outcome: ConversationOutcome
) -> TaskSnapshot | None:
    """Return this segment's confirmed observation, never a subsequent turn's snapshot."""

    def settle_session(recorded: TaskSnapshot) -> None:
        # Core can defer this write beyond slot release. Neither release nor the
        # peer's final message alone means the assignment has been recorded.
        status = outcome.status_after_recording
        if status is None or recorded.turn != segment.assignment.turn:
            return
        if recorded.terminal_at is not None and recorded.status != (
            "completed" if status == "idle" else "failed"
        ):
            return
        publish_turn_settled_status(self.app, segment.session_id, status)

    with self.history.serialized():
        current = self.history.task_snapshot(segment.assignment.handle)
        if current is None or current.turn != segment.assignment.turn:
            return None
        if current.terminal_at is not None:
            publish_task_notice(self.history, current)
            settle_session(current)
            return None
        if current.cancellation_requested_at is not None:
            return None
        details = (
            AssignmentDetails.model_validate(self.history.read_content(current.details))
            if current.details
            else AssignmentDetails()
        )
        if segment.context_epoch != details.context_epoch:
            # Model execution has returned. A late Core retry must not change
            # a newer reservation or restore output into the cleared epoch.
            reservation = self.runner.handle(segment.session_id)
            if reservation is None or reservation.turn_id == segment.turn_id:
                self.history.record_snapshot(
                    current.model_copy(update={"activity": "yielded", "updated_at": now()}),
                    observation_id=uuid4().hex,
                )
            return None
        if details.execution_deadline is not None and datetime.now(
            timezone.utc
        ) >= datetime.fromisoformat(details.execution_deadline):
            if self._loop is not None:
                self._loop.call_soon_threadsafe(
                    self.arm_deadline, current.handle, details.execution_deadline
                )
            return None
        # A veto/setup failure has not consumed its trigger. Keep that exact
        # revision pending, without letting ordinary wake signals retry it.
        # Early approval/retry may already have changed or withdrawn the input.
        reason = outcome.input_hold or (
            "execution_failed_before_input_commit" if outcome.error else ""
        )
        attempted = self.history.mail_item(segment.session_id, segment.trigger.id)
        if (
            reason
            and attempted is not None
            and attempted == segment.trigger
            and attempted.delivery == "eligible"
            and attempted.id not in self.history.acknowledged_notifications(segment.session_id)
            and not self.history.mail_withdrawn(segment.session_id, attempted.id)
        ):
            self.history.update_mail(
                input_delivery(attempted, held=True, reason=reason),
                expected_revision=attempted.revision,
            )
        settling = _settling(self, segment, outcome, current, details)
        disposition, has_error = settling.disposition, settling.has_error
        startup_error, settled_terminal = settling.startup_error, settling.ends
        terminal_status = outcome.error_status if has_error else "completed"
        output = self.history.write_content(
            segment.session_id,
            assignment_failure(self.history, details, outcome.error, outcome.outputs)
            if outcome.error
            else assignment_outputs(self.history, details, outcome.outputs),
        )
        stamp = now()
        updated_turns = details.turns
        if settled_terminal:
            updated_turns = _settled_turns(
                current,
                details,
                terminal_status,
                stamp,
                output,
                outcome.output_run_id if not outcome.waiting_for_input else None,
            )
        detail_ref = self.history.write_content(
            segment.session_id,
            details.model_copy(
                update={
                    "context": outcome.context or details.context,
                    "disposition": disposition,
                    "last_output": output,
                    "yield_turn_id": segment.turn_id
                    if current.kind == "Subagent" and disposition == "yield"
                    else None,
                    "turns": updated_turns,
                }
            ).model_dump(mode="json"),
        )
        updates: dict[str, Any] = {
            "activity": "waiting_for_input" if outcome.waiting_for_input else "yielded",
            "updated_at": stamp,
            "details": detail_ref,
        }
        if startup_error:
            updates.update(
                status="task_state_uncertain",
                raw_status=terminal_status if has_error else current.raw_status,
                settlement="unknown",
                progress=current.progress.model_copy(update={"message": startup_error}),
                attention_episode=current.attention_episode or uuid4().hex,
            )
        elif settled_terminal:
            updates.update(
                status=terminal_status,
                raw_status=terminal_status,
                activity="",
                settlement="confirmed",
                terminal_at=stamp,
                result=output,
                supported_actions=("get_result", "message", "restart"),
            )
            if has_error and outcome.error is not None:
                # An unsuccessful task's progress message is its reason; without this the last
                # live label (e.g. "Working") reaches the owner's wait as the cause.
                error_details = outcome.error.get("details")
                reason = str(
                    outcome.error.get("message")
                    or (error_details.get("reason") if isinstance(error_details, dict) else "")
                    or outcome.error.get("error")
                    or ""
                )
                updates["progress"] = current.progress.model_copy(update={"message": reason})
        observed = current.model_copy(update=updates)
        self.history.record_snapshot(observed, observation_id=uuid4().hex)
        if observed.terminal_at is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self.arm_deadline, observed.handle, None)
        publish_task_notice(
            self.history,
            observed,
            episode=observed.attention_episode or "" if startup_error else "",
        )
        settle_session(observed)
        return observed


async def complete_deferred(
    self: Conversations,
    sid: str,
    assignment_handle: str,
    *,
    context_epoch: str,
    completion: DeferredCompletion,
    output_run_id: str = "",
) -> None:
    """Accept a trusted Stop-hook approval after the model worker actually retires."""
    released, loop = asyncio.Event(), asyncio.get_running_loop()
    self.runner.run_when_released(sid, lambda: loop.call_soon_threadsafe(released.set))
    await released.wait()

    def complete() -> None:
        with self.history.serialized():
            current = self.history.task_snapshot(assignment_handle)
            if current is None or current.owner.session_id != sid:
                raise ValueError("Deferred completion no longer addresses this assignment")
            if current.terminal_at is not None:
                publish_task_notice(self.history, current)
                return
            if self.history.latest_assignment(sid) != current:
                raise ValueError("Deferred completion no longer addresses this assignment")
            if current.cancellation_requested_at is not None:
                return
            details = (
                AssignmentDetails.model_validate(self.history.read_content(current.details))
                if current.details
                else AssignmentDetails()
            )
            if details.context_epoch != context_epoch:
                raise ValueError("Deferred completion context changed before worker retirement")
            if (
                completion.result.session_id != sid
                or completion.context is not None
                and completion.context.session_id != sid
            ):
                raise ValueError("Deferred completion belongs to another session")
            self.history.read_content(completion.result)
            if details.execution_deadline and datetime.now(timezone.utc) >= datetime.fromisoformat(
                details.execution_deadline
            ):
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(
                        self.arm_deadline, current.handle, details.execution_deadline
                    )
                return
            stamp = now()
            status = "failed" if completion.failed else "completed"
            reference = self.history.write_content(
                sid,
                details.model_copy(
                    update={
                        "disposition": "complete",
                        "last_output": completion.result,
                        "yield_turn_id": None,
                        "turns": _settled_turns(
                            current,
                            details,
                            status,
                            stamp,
                            completion.result,
                            output_run_id or None,
                        ),
                        "context": completion.context or details.context,
                    }
                ).model_dump(mode="json"),
            )
            settled = current.model_copy(
                update={
                    "status": status,
                    "raw_status": status,
                    "activity": "",
                    "terminal_at": stamp,
                    "updated_at": stamp,
                    "settlement": "confirmed",
                    "result": completion.result,
                    "details": reference,
                    "supported_actions": ("get_result", "message", "restart"),
                }
            )
            self.history.record_snapshot(settled, observation_id=uuid4().hex)
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self.arm_deadline, settled.handle, None)
            publish_task_notice(self.history, settled)

    await self.history.io.run(complete)


async def spawn(
    self: Conversations,
    caller: TaskCaller,
    assignment: str,
    agent_id: str,
    invocation_id: str,
    *,
    workflow_id: str | None = None,
    workflow_step: str | None = None,
    execution_deadline: str | None = None,
    inference_concurrency: int | None = None,
    launch_context: dict[str, Any] | None = None,
    target_scope: dict[str, Any] | None = None,
    strategy: dict[str, Any] | None = None,
    parent_handle: str | None = None,
    session_metadata: dict[str, Any] | None = None,
    approval_profile: str | None = None,
    resource_id: str | None = None,
    start: bool = True,
    model: str = "",
    standing: bool = False,
    fork_of: str | None = None,
    plugins: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Persist the original assignment before enrichment or child inference starts.

    ``model`` names the model the child runs on (``account/model`` or a bare id);
    empty lets the child's preferences, then the caller's model, decide.
    ``standing`` keeps the assignment across check segments until cancelled.
    """
    if not assignment.strip():
        raise ValueError("Subagent assignment cannot be empty")
    from clio_agent.gact.assignment_evidence import validate_assignment_evidence

    raw_evidence = (launch_context or {}).get("input_task_refs", [])
    if not isinstance(raw_evidence, list):
        raise ValueError("Delegation evidence must be an immutable reference list")
    pins = tuple(AssignmentEvidence.model_validate(value) for value in raw_evidence)
    await self.history.io.run(
        validate_assignment_evidence, self.history, caller, pins, app=self.app
    )
    normalized_strategy = None
    if strategy is not None:
        from clio_agent.gact.agents.module_variants import strategy_module

        try:
            normalized_strategy = strategy_module(strategy, agent_id=agent_id)
        except ValueError as error:
            return {"accepted": False, "error": str(error), "reason": "invalid_strategy"}
    handle = (
        "task_" + hashlib.sha256((caller.session_id + "\0" + invocation_id).encode()).hexdigest()
    )

    def preflight() -> str | None:
        with self.history.serialized():
            if self.history.task_snapshot(handle) is not None:
                return None  # Accepted identities never require target rediscovery.
            parent = (
                self.history.task_snapshot(parent_handle)
                if parent_handle
                else self.history.latest_assignment(caller.session_id)
            )
            if (
                parent is None
                or parent.terminal_at is not None
                or parent.owner.session_id != caller.session_id
                or parent.owner.human_id != caller.human_id
            ):
                raise ValueError("Spawning requires an active owning assignment")
            self.require_admission(parent)
            validate_assignment_evidence(self.history, caller, pins, app=self.app)
            return parent.handle

    prepared_parent = await self.history.io.run(preflight)
    from clio_agent.gact.off_loop import join_off_loop

    if prepared_parent is not None:
        await warm_model_catalog(self.app)

    prepared_child = (
        await join_off_loop(
            self.prepare_child, caller.session_id, agent_id, target_scope, model, plugins
        )
        if prepared_parent is not None
        else None
    )
    if prepared_child is not None and (
        refused := await guard_spending(
            self.app, caller.session_id, dict(getattr(prepared_child, "model_choice", {}) or {})
        )
    ):
        return refused

    start_as = Starting(assignment)
    if prepared_parent is not None:  # one accepted before had its hooks then
        start_as = await join_off_loop(
            subagents.starting,
            self.app,
            session_id=caller.session_id,
            subagent=agent_id,
            task=assignment,
            task_id=handle,
        )
        if start_as.refusal is not None:
            return start_as.refused()

    def create() -> TaskSnapshot:
        with self.history.serialized(writing=True):
            validate_assignment_evidence(self.history, caller, pins, app=self.app)
            existing = self.history.task_snapshot(handle)
            session = None
            if existing is not None:
                session = self.sessions.get(existing.owner.session_id)
                if (
                    assignment not in (existing.description, asked_task(session))
                    or existing.fork_of != fork_of
                    or existing.owner.human_id != caller.human_id
                    or session is None
                    or session.metadata.get("spawn_target", session.agent.get("id")) != agent_id
                    or session.metadata.get("subagent_name", "")
                    != str((session_metadata or {}).get("subagent_name") or "").strip()
                ):
                    raise ValueError("Spawn invocation was reused with different work or name")
                if session.metadata.get("variant_strategy") != normalized_strategy:
                    raise ValueError("Spawn invocation was reused with a different strategy")
                if existing.details is None:
                    raise ValueError("Accepted assignment details are unavailable")
                previous = AssignmentDetails.model_validate(
                    self.history.read_content(existing.details)
                )
                if previous.input_evidence != pins:
                    raise ValueError("Spawn invocation was reused with different input evidence")
                if existing.terminal_at is not None:
                    return existing
            parent = (
                self.history.task_snapshot(parent_handle)
                if parent_handle is not None
                else self.history.latest_assignment(caller.session_id)
            )
            if (
                parent is None
                or parent.terminal_at is not None
                or parent.owner.session_id != caller.session_id
                or parent.owner.human_id != caller.human_id
            ):
                raise ValueError("Spawning requires an active owning assignment")
            terminal_parents = {
                closed_parent
                for closed_parent, _ in self._closed_spawn_invocations
                if (closed_task := self.history.task_snapshot(closed_parent)) is None
                or closed_task.terminal_at is not None
            }
            if terminal_parents:
                self._closed_spawn_invocations.difference_update(
                    {
                        (closed_parent, closed_invocation)
                        for closed_parent, closed_invocation in self._closed_spawn_invocations
                        if closed_parent in terminal_parents
                    }
                )
            if (
                existing is None
                and (parent.handle, invocation_id) in self._closed_spawn_invocations
            ):
                raise ValueError("Spawn invocation was closed before acceptance")
            self.require_admission(parent)
            if prepared_parent is not None and parent.handle != prepared_parent:
                raise ValueError("Owning assignment changed during child preparation")
            creation_digest = argument_digest(
                {
                    "parent": parent.handle,
                    "human": caller.human_id,
                    "assignment": assignment,
                    "agent": agent_id,
                    "scope": target_scope,
                    "strategy": normalized_strategy,
                    "launch_context": launch_context,
                    "workflow": workflow_id,
                    "step": workflow_step,
                    "deadline": execution_deadline,
                    "concurrency": inference_concurrency,
                    "metadata": session_metadata,
                    "approval_profile": approval_profile,
                    "resource": resource_id,
                    **({"model": model} if model else {}),
                    **({"standing": True} if standing else {}),
                }
            )
            initial_metadata = dict(session_metadata or {})
            if start_as.task != assignment:
                initial_metadata[ASKED_TASK_KEY] = assignment
            if normalized_strategy is not None:
                initial_metadata["variant_strategy"] = normalized_strategy
            if workflow_id is not None:
                initial_metadata.update(workflow_id=workflow_id, workflow_step=workflow_step)
            child = (
                session
                if existing is not None
                else prepared_child(
                    handle,
                    creation_digest,
                    initial_metadata,
                    approval_profile,
                )
                if prepared_child is not None
                else None
            )
            if child is None:
                raise ValueError("Accepted child session is no longer available")
            if child.creation_digest and child.creation_digest != creation_digest:
                raise ValueError("Session creation identity was reused with different work")
            if approval_profile is not None and child.approval_profile != approval_profile:
                raise ValueError("Accepted child approval profile changed")
            if any(child.metadata.get(key) != value for key, value in initial_metadata.items()):
                raise ValueError("Accepted child execution configuration changed")
            if existing is None and start_as.context:
                keep_context(self.sessions, child.id, start_as.context)
            task = existing or self._new_assignment(
                child.id,
                start_as.task,
                parent.owner.human_id,
                parent=parent,
                invocation_id=invocation_id,
                handle=handle,
                initial_details=AssignmentDetails(
                    workflow_id=workflow_id,
                    workflow_step=workflow_step,
                    execution_deadline=execution_deadline,
                    inference_concurrency=inference_concurrency,
                    input_evidence=pins,
                    evidence_assignment=handle if pins else None,
                    standing=standing,
                ),
                fork_of=fork_of,
            )
            if resource_id is not None:
                if task.resource_id is not None and task.resource_id != resource_id:
                    raise ValueError("Accepted child resource identity changed")
                if task.resource_id is None:
                    task = task.model_copy(update={"resource_id": resource_id})
                    self.history.record_snapshot(task, observation_id=uuid4().hex)
            # Trusted delegation configuration grants only the return-message
            # channel. It conveys no ancestor read/observe/control rights.
            grant_id = "delegation-reply:" + task.handle
            if not any(
                grant.id == grant_id for grant in self.history.coordination_grants(child.id)
            ):
                self.history.record_grant(
                    CoordinationGrant(
                        id=grant_id,
                        granting_human=parent.owner.human_id,
                        recipient_session=child.id,
                        target_session=caller.session_id,
                        rights=("message",),
                        created_at=task.created_at,
                    ),
                    observation_id=uuid4().hex,
                )
            if not start:
                if task.activity == "queued":
                    task = task.model_copy(update={"activity": "idle", "updated_at": now()})
                    self.history.record_snapshot(task, observation_id=uuid4().hex)
                return task
            content = self.history.write_content(
                child.id,
                {
                    "assignment": task.description,
                    "parent_handle": parent.handle,
                    "parent_session": caller.session_id,
                    **(
                        {"strategy": normalized_strategy} if normalized_strategy is not None else {}
                    ),
                    **({"launch_context": launch_context} if launch_context is not None else {}),
                },
            )
            mail_id = "assignment:" + task.handle
            if self.history.mail_item(child.id, mail_id) is None:
                self.history.record_mail(
                    MailItem(
                        id=mail_id,
                        recipient_session=child.id,
                        sender_session=caller.session_id,
                        kind="delegation",
                        content=content,
                        created_at=task.created_at,
                        handle=task.handle,
                    )
                )
            elif self.history.require_mail(child.id, mail_id).content != content:
                raise ValueError("Accepted child launch context changed")
            return task

    task = await self.history.io.run(create)
    return {
        "handle": task.handle,
        "kind": "Subagent",
        "accepted": True,
        "session_id": task.owner.session_id,
        "assignment": task.description,
    }
