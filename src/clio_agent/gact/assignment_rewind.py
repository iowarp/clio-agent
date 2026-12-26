"""Read-only attribution of same-handle child turns to a parent's active branch."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from clio_agent.arc.task_types import AssignmentDetails, TaskSnapshot
from clio_agent.gact.conversation_follow_up import follow_up_mail_id
from clio_agent.gact.task_access import TaskAccessDenied

if TYPE_CHECKING:
    from clio_agent.gact.task_history import TaskHistory


@dataclass(frozen=True)
class FollowUp:
    invocation: str
    origin: str


def follow_ups(history: TaskHistory, task: TaskSnapshot, sid: str) -> dict[int, FollowUp]:
    """Map each follow-up to its own parent input, never to the original spawn."""
    root = task.owner.parent_handle
    if task.kind != "Subagent" or task.turn <= 1 or not root or not task.details:
        return {}
    parent = history.task_snapshot(root)
    if parent is None or parent.owner.session_id != sid:
        return {}
    details = AssignmentDetails.model_validate(history.read_content(task.details))
    calls = {row.turn: row.invocation_id for row in details.turns if row.turn > 1}
    if details.active_turn_invocation:
        calls[task.turn] = details.active_turn_invocation
    origins = {turn: FollowUp(inv, inv) for turn, inv in calls.items()}
    for turn, invocation in calls.items():
        # ctx.follow_up is a journal call, not a tool call in the parent's transcript.
        execution = invocation.partition(":")[0]
        if not execution.startswith("flowrun_"):
            continue
        run = history.workflow_execution(root, execution)
        if run is None or run.session_id != sid:
            continue
        marker = run.invocation_id.split(":", 2)
        if len(marker) != 3 or marker[0] != "flow":
            continue
        trigger = marker[2]
        item = history.mail_item(sid, trigger)
        admission = item.admission if item else None
        receipt = admission or history.committed_notification_input(sid, trigger)
        if receipt and receipt.assignment_id == root:
            origins[turn] = FollowUp(invocation, receipt.turn_id or trigger)
    return origins


def retained_result(history: TaskHistory, task: TaskSnapshot, discarded: set[int]) -> TaskSnapshot:
    """Read the last retained completion without changing the live control snapshot."""
    if task.turn not in discarded or not task.terminal_at:
        return task
    if task.details is None:
        raise TaskAccessDenied("Child turn history is unavailable")
    details = AssignmentDetails.model_validate(history.read_content(task.details))
    retained = max(
        (row for row in details.turns if row.turn not in discarded),
        key=lambda row: row.turn,
        default=None,
    )
    if retained is None or retained.status != "completed":
        raise TaskAccessDenied("No retained completed turn is available")
    return task.model_copy(
        update={
            "turn": retained.turn,
            "status": retained.status,
            "terminal_at": retained.terminal_at,
            "result": retained.result,
            "settlement": "confirmed",
        }
    )


@dataclass
class ExcludedFollowUps:
    """Child-side addresses omitted only when exporting through the rewound parent."""

    turns: set[tuple[str, int]] = field(default_factory=set)
    mail_ids: set[str] = field(default_factory=set)
    turn_ids: set[str] = field(default_factory=set)


def excluded_follow_ups(
    history: TaskHistory, sid: str, child: str, discarded: Collection[str]
) -> ExcludedFollowUps | None:
    """Join parent invocations to child admissions without altering the child's ledger."""
    excluded = ExcludedFollowUps()
    for handle in history.session_handles(child):
        task = history.task_snapshot(handle)
        if task is None or task.owner.session_id != child or task.turn <= 1:
            continue
        for turn, call in follow_ups(history, task, sid).items():
            if call.origin not in discarded:
                continue
            excluded.turns.add((handle, turn))
            identity = follow_up_mail_id(sid, call.invocation)
            excluded.mail_ids.add(identity)
            item = history.mail_item(child, identity)
            if item and item.admission and item.admission.assignment_id == handle:
                excluded.turn_ids.add(item.admission.turn_id)
    return excluded if excluded.turns else None
