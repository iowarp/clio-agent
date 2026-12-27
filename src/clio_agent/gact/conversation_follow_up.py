"""Explicit same-handle follow-up turns for conversational Subagent assignments."""

from __future__ import annotations

import asyncio
import hashlib
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import (
    AssignmentDetails,
    AssignmentEvidence,
    AssignmentTurn,
    MailItem,
    TaskSnapshot,
)
from clio_agent.gact.assignment_evidence import (
    select_assignment_evidence,
    validate_assignment_evidence,
)
from clio_agent.gact.assignment_input import AWAITING_INPUT, STOPPED, waiting_for_input
from clio_agent.gact.native_work import now
from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller

if TYPE_CHECKING:
    from concurrent.futures import Future

    from clio_agent.gact.conversations import Conversations
    from clio_agent.gact.task_history import TaskHistory


class FollowUpError(ValueError):
    """Typed refusal when a child task cannot accept another turn under the same handle."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        handle: str = "",
        status: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.handle = handle
        self.status = status


def live_parent(history: TaskHistory, parent: TaskSnapshot) -> TaskSnapshot:
    """Follow a linked restart for a carried child, never an unrelated session input."""
    if parent.terminal_at is None:
        return parent
    latest = history.latest_assignment(parent.owner.session_id)
    if latest is None or latest.handle == parent.handle or latest.terminal_at is not None:
        return parent
    seen: set[str] = set()
    current: TaskSnapshot | None = latest
    while current is not None and current.handle not in seen:
        if (
            current.owner.session_id != parent.owner.session_id
            or current.owner.human_id != parent.owner.human_id
        ):
            break
        if current.handle == parent.handle:
            return latest
        # Ordinary input also links to a predecessor, but does not resume its children.
        if not current.invocation_id.startswith(("restart:", "restart-child:")):
            return parent
        seen.add(current.handle)
        if current.details is None:
            break
        details = AssignmentDetails.model_validate(history.read_content(current.details))
        current = history.task_snapshot(details.predecessor) if details.predecessor else None
    raise ValueError("Assignment restart lineage is unavailable")


def _merge_evidence(
    existing: tuple[AssignmentEvidence, ...],
    added: tuple[AssignmentEvidence, ...],
) -> tuple[AssignmentEvidence, ...]:
    if not added:
        return existing
    merged: dict[str, AssignmentEvidence] = {pin.handle: pin for pin in existing}
    for pin in added:
        merged[pin.handle] = pin
    return tuple(merged.values())


def _archive_turn(
    task: TaskSnapshot,
    details: AssignmentDetails,
    *,
    status_override: str = "",
) -> tuple[AssignmentTurn, ...]:
    if any(entry.turn == task.turn for entry in details.turns):
        return details.turns
    settled_status = (
        task.status
        if task.terminal_at is not None
        else status_override or task.activity or task.status
    )
    return (
        *details.turns,
        AssignmentTurn(
            turn=task.turn,
            invocation_id=details.active_turn_invocation or task.invocation_id,
            status=settled_status,
            started_at=details.active_turn_started_at or task.created_at,
            terminal_at=task.terminal_at or task.updated_at,
            result=task.result or details.last_output,
        ),
    )


def _wake_summary(message: str) -> str:
    first = " ".join(message.strip().splitlines()[0].split()) if message.strip() else ""
    if not first:
        return "Follow-up turn"
    return f"Follow-up: {first[:70]}…" if len(first) > 70 else f"Follow-up: {first}"


def follow_up_mail_id(session_id: str, invocation_id: str) -> str:
    """Return the durable delegation address for this parent invocation."""
    return "followup_" + hashlib.sha256((session_id + "\0" + invocation_id).encode()).hexdigest()


async def follow_up(
    self: Conversations,
    caller: TaskCaller,
    handle: str,
    message: str,
    *,
    invocation_id: str,
    input_task_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Send a follow-up turn to an existing Subagent handle in its same conversation and model.

    Never creates a new child or successor assignment. Raises :class:`FollowUpError` (or
    :class:`AdmissionClosed` when the caller's or child's lineage is stopping/out of time) whenever
    the target handle cannot accept another turn.
    """
    receipt = await self.submit_follow_up(
        caller, handle, message, invocation_id=invocation_id, input_task_ids=input_task_ids
    )
    return await asyncio.wrap_future(receipt)


async def submit_follow_up(
    self: Conversations,
    caller: TaskCaller,
    handle: str,
    message: str,
    *,
    invocation_id: str,
    input_task_ids: list[str] | None = None,
    parent_handle: str | None = None,
) -> Future[dict[str, Any]]:
    """Expose the CoreIO receipt so a flow can distinguish queued from committing work."""
    if not isinstance(handle, str) or not handle.strip():
        raise FollowUpError("invalid_handle", "Follow-up requires a child task handle")
    if not isinstance(message, str) or not message.strip():
        raise FollowUpError("empty_input", "Follow-up input cannot be empty", handle=handle)
    if not isinstance(invocation_id, str) or not invocation_id.strip():
        raise FollowUpError(
            "invalid_invocation", "Follow-up requires an invocation identity", handle=handle
        )

    new_pins: tuple[AssignmentEvidence, ...] = ()
    if input_task_ids is not None:
        try:
            new_pins = await self.history.io.run(
                select_assignment_evidence, self.history, caller, input_task_ids, app=self.app
            )
        except (TaskAccessDenied, ValueError) as error:
            raise FollowUpError("invalid_evidence", str(error), handle=handle) from error

    mail_id = follow_up_mail_id(caller.session_id, invocation_id)

    def admit() -> dict[str, Any]:
        with self.history.serialized(writing=True):
            access = TaskAccess(self.history, caller)
            try:
                task = access.require(handle, "control")
            except TaskAccessDenied as error:
                raise FollowUpError(
                    "unavailable",
                    f"Child task {handle!r} is unavailable for follow-up",
                    handle=handle,
                ) from error

            if task.kind != "Subagent" or task.owner.human_id != caller.human_id:
                raise FollowUpError(
                    "not_a_subagent",
                    f"Task {task.handle!r} is {task.kind}, not a conversational child subagent",
                    handle=task.handle,
                    status=task.status,
                )

            sid = task.owner.session_id
            session = self.sessions.get(sid)
            if session is None:
                raise FollowUpError(
                    "child_unavailable",
                    f"Child conversation for {task.handle!r} is no longer available",
                    handle=task.handle,
                    status=task.status,
                )
            startup_error = self.sessions.startup_retirement_error(sid)
            if startup_error:
                raise FollowUpError(
                    "child_unavailable",
                    startup_error,
                    handle=task.handle,
                    status=task.status,
                )
            if not self.supports_execution(task):
                raise FollowUpError(
                    "execution_unavailable",
                    f"Child task {task.handle!r} cannot execute on this conversation engine",
                    handle=task.handle,
                    status=task.status,
                )

            flow_meta = (getattr(session, "metadata", None) or {}).get("agent_flow")
            flow_id = str(flow_meta.get("id") or "") if isinstance(flow_meta, dict) else ""
            if flow_id and flow_id != "react":
                raise FollowUpError(
                    "cannot_follow_up_flow",
                    f"Task {task.handle!r} is a flow run ({flow_id!r}); only conversational child "
                    "agents can take follow-up turns",
                    handle=task.handle,
                    status=task.status,
                )

            caller_parent = self.history.latest_assignment(caller.session_id)
            if caller_parent is None:
                raise FollowUpError(
                    "parent_unavailable",
                    "Parent assignment is unavailable for follow-up",
                    handle=task.handle,
                )
            self.require_admission(caller_parent)

            # Idempotent replay/recovery: if this exact follow-up invocation was already
            # accepted on this handle, return its recorded turn without submitting again.
            existing = self.history.mail_item(sid, mail_id)
            if existing is not None:
                payload = self.history.read_content(existing.content)
                if (
                    existing.handle != task.handle
                    or not isinstance(payload, dict)
                    or payload.get("assignment") != message
                ):
                    raise FollowUpError(
                        "invocation_conflict",
                        f"Follow-up invocation {invocation_id!r} was reused with different input",
                        handle=task.handle,
                        status=task.status,
                    )
                raw_turn = payload.get("turn")
                recorded_turn = (
                    raw_turn
                    if isinstance(raw_turn, int) and not isinstance(raw_turn, bool)
                    else task.turn
                )
                return {
                    "accepted": True,
                    "handle": task.handle,
                    "session_id": sid,
                    "turn": recorded_turn,
                    "mail_id": mail_id,
                    "reused": True,
                }

            if (parent_handle is not None and caller_parent.handle != parent_handle) or (
                caller_parent.handle,
                invocation_id,
            ) in self._closed_spawn_invocations:
                raise FollowUpError(
                    "admission_closed",
                    "Follow-up invocation was closed before acceptance",
                    handle=task.handle,
                )
            if task.handle in self._pending_task_cancels:
                raise FollowUpError(
                    "child_busy",
                    f"Child task {task.handle!r} has a cancellation in progress",
                    handle=task.handle,
                    status=task.status,
                )
            if (
                task.status == "cancelled"
                or task.cancellation_requested_at is not None
                or task.handle in self._control_holds
            ):
                raise FollowUpError(
                    "cancelled",
                    f"Child task {task.handle!r} was cancelled and cannot take a follow-up turn",
                    handle=task.handle,
                    status="cancelled",
                )
            if task.status == "task_state_uncertain":
                raise FollowUpError(
                    "task_state_uncertain",
                    f"Child task {task.handle!r} state is uncertain and cannot take a follow-up turn",
                    handle=task.handle,
                    status="task_state_uncertain",
                )
            if task.status in {"interrupted", "never_started"}:
                raise FollowUpError(
                    "interrupted",
                    f"Child task {task.handle!r} ended as {task.status} and cannot take a follow-up turn",
                    handle=task.handle,
                    status=task.status,
                )
            if task.status == "failed":
                raise FollowUpError(
                    "child_failed",
                    f"Child task {task.handle!r} failed and cannot take a follow-up turn",
                    handle=task.handle,
                    status="failed",
                )

            latest = self.history.latest_assignment(sid)
            if latest is None or latest.handle != task.handle:
                raise FollowUpError(
                    "child_superseded",
                    f"Child task {task.handle!r} was superseded by a newer assignment",
                    handle=task.handle,
                    status=task.status,
                )

            wait_state = ""
            if task.terminal_at is None:
                wait_state = waiting_for_input(self.app, task)
                if wait_state not in {AWAITING_INPUT, STOPPED}:
                    raise FollowUpError(
                        "child_busy",
                        f"Child task {task.handle!r} is still active ({task.activity or task.status}); "
                        "wait for it to settle before sending a follow-up",
                        handle=task.handle,
                        status=task.status,
                    )
            elif task.status != "completed":
                raise FollowUpError(
                    "cannot_follow_up",
                    f"Child task {task.handle!r} ended as {task.status} and cannot take a follow-up turn",
                    handle=task.handle,
                    status=task.status,
                )

            # A caller can be a grandparent. Check the target's intervening
            # assignments too, but do not refuse replay of already accepted mail.
            self.require_admission(task)
            if new_pins:
                try:
                    validate_assignment_evidence(self.history, caller, new_pins, app=self.app)
                except (TaskAccessDenied, ValueError) as error:
                    raise FollowUpError(
                        "invalid_evidence", str(error), handle=task.handle, status=task.status
                    ) from error

            details = (
                AssignmentDetails.model_validate(self.history.read_content(task.details))
                if task.details is not None
                else AssignmentDetails()
            )
            stamp = now()
            next_turn = task.turn + 1
            archived_turns = _archive_turn(task, details, status_override=wait_state)
            merged_pins = _merge_evidence(details.input_evidence, new_pins)
            new_details = details.model_copy(
                update={
                    "turns": archived_turns,
                    "active_turn_invocation": invocation_id,
                    "active_turn_started_at": stamp,
                    "disposition": "yield",
                    "last_output": None,
                    "yield_turn_id": None,
                    "input_evidence": merged_pins,
                    "evidence_assignment": (
                        task.handle if merged_pins else details.evidence_assignment
                    ),
                }
            )
            details_ref = self.history.write_content(sid, new_details.model_dump(mode="json"))
            reopened = task.model_copy(
                update={
                    "turn": next_turn,
                    "status": "active",
                    "raw_status": "active",
                    "activity": "queued",
                    "settlement": "unknown",
                    "terminal_at": None,
                    "result": None,
                    "details": details_ref,
                    "updated_at": stamp,
                    "wake_trigger": _wake_summary(message),
                    "supported_actions": (
                        "observe",
                        "wait",
                        "message",
                        "pause",
                        "resume",
                        "cancel",
                        "restart",
                    ),
                }
            )
            self.history.record_snapshot(reopened, observation_id=f"followup:{invocation_id}")
            if self._loop is not None and new_details.execution_deadline is not None:
                self._loop.call_soon_threadsafe(
                    self.arm_deadline, reopened.handle, new_details.execution_deadline
                )

            mail_payload: dict[str, Any] = {
                "assignment": message,
                "parent_handle": task.owner.parent_handle or caller_parent.handle,
                "parent_session": caller.session_id,
                "follow_up": True,
                "turn": next_turn,
                "invocation_id": invocation_id,
            }
            if new_pins:
                mail_payload["evidence_handles"] = [pin.handle for pin in new_pins]
            mail_content = self.history.write_content(sid, mail_payload)
            self.history.record_mail(
                MailItem(
                    id=mail_id,
                    recipient_session=sid,
                    sender_session=caller.session_id,
                    kind="delegation",
                    content=mail_content,
                    created_at=stamp,
                    handle=task.handle,
                )
            )
            return {
                "accepted": True,
                "handle": task.handle,
                "session_id": sid,
                "turn": next_turn,
                "mail_id": mail_id,
                "reused": False,
            }

    return self.history.io.submit(admit)
