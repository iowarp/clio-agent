"""The descendant turns owned by one conversation cancellation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from clio_agent.arc.task_types import AssignmentDetails, AssignmentTurn, TaskSnapshot

if TYPE_CHECKING:
    from clio_agent.gact.task_history import TaskHistory

logger = logging.getLogger(__name__)

type MemberTurns = dict[str, int | None]
type MemberState = TaskSnapshot | AssignmentTurn | None


def capture(
    history: TaskHistory,
    assignment: TaskSnapshot,
    inherited: MemberTurns | None = None,
) -> MemberTurns:
    """Capture under the caller's read view; recursive requests may only narrow it."""
    handles = history.tree_handles(assignment.owner.session_id, active_only=inherited is None)
    handles.discard(assignment.handle)
    if inherited is not None:
        return {handle: inherited[handle] for handle in sorted(handles & inherited.keys())}
    return {
        handle: task.turn if (task := history.task_snapshot(handle)) is not None else None
        for handle in sorted(handles)
    }


def recover(history: TaskHistory, assignment: TaskSnapshot) -> MemberTurns:
    """Legacy handles identify a first turn only while the handle has not advanced."""
    with history.serialized():
        details = (
            AssignmentDetails.model_validate(history.read_content(assignment.details))
            if assignment.details is not None
            else AssignmentDetails()
        )
        handles = details.cancellation_members
        turns = details.cancellation_turns
        if turns is not None:
            recorded = handles if handles is not None else tuple(turns)
            return {handle: turns.get(handle) for handle in recorded if handle != assignment.handle}
        if handles is None:
            stamp = assignment.cancellation_requested_at
            if not stamp:
                raise ValueError("Missing cancellation request boundary")
            handles = tuple(
                handle
                for handle in sorted(history.tree_handles(assignment.owner.session_id))
                if (task := history.task_snapshot(handle)) is not None
                and task.created_at <= stamp
                and (task.terminal_at is None or task.terminal_at > stamp)
            )
        return {
            handle: 1 if (task := history.task_snapshot(handle)) and task.turn == 1 else None
            for handle in handles
            if handle != assignment.handle
        }


def member_state(history: TaskHistory, handle: str, turn: int | None) -> MemberState:
    """Read only the selected turn, using its immutable archive after a reopen."""
    task = history.task_snapshot(handle)
    if task is None or turn is None or turn < 1 or task.turn < turn:
        return None
    if task.turn == turn:
        return task
    if task.kind != "Subagent" or task.details is None:
        return None
    try:
        details = AssignmentDetails.model_validate(history.read_content(task.details))
    except ValueError:
        logger.exception("Task boundary reason=cancel_turn_archive_unavailable handle=%s", handle)
        return None
    matches = [entry for entry in details.turns if entry.turn == turn]
    if (
        len(matches) != 1
        or not matches[0].terminal_at
        or matches[0].status not in {"completed", "stopped", "awaiting_input"}
    ):
        return None
    return matches[0]


def member_result(handle: str, state: TaskSnapshot | AssignmentTurn) -> dict[str, object]:
    """Do not attach a later turn's backend or settlement fields to an archived turn."""
    if isinstance(state, AssignmentTurn):
        return {"handle": handle, "turn": state.turn, "status": state.status}
    fields = {"handle", "status", "raw_status", "settlement"}
    if state.kind == "Subagent":
        fields.add("turn")
    return state.model_dump(include=fields)
