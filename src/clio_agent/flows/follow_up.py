"""Durable follow-up dispatch and deterministic turn-pinned reads for ``ctx.follow_up``.

A follow-up sends a further turn to an existing child conversation handle — same task
handle, same conversation, same model — without ever spawning a new child. On replay,
each turn resolves its own immutable ``CoreReference`` result from ``AssignmentDetails.turns``
so earlier turns remain deterministic even after later turns settle on the same handle.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import AssignmentDetails
from clio_agent.flows.call_wait import join_retirement
from clio_agent.flows.outcomes import (
    CallCancelled,
    CallInterrupted,
    CallRefused,
    TaskStateUncertain,
)
from clio_agent.flows.values import render_input
from clio_agent.gact.conversation_follow_up import FollowUpError
from clio_agent.gact.native_work import now
from clio_agent.gact.task_access import AdmissionClosed, TaskAccess, TaskAccessDenied

if TYPE_CHECKING:
    from clio_agent.flows.call_metadata import FlowCall
    from clio_agent.flows.context import FlowContext


def _belongs_to_flow(ctx: FlowContext, handle: str) -> bool:
    """Verify ``handle`` is a child belonging to this flow run (or its resumed ancestors)."""
    history = ctx.app.state.task_history
    with history.serialized():
        resolved = history.resolve_handle(handle)
        if resolved is None:
            return False
        roots = [ctx.root_handle, *(root for root, _ in ctx.journal.resume_from)]
        for root in roots:
            if resolved in history.descendant_handles(root) and resolved != root:
                return True
        return False


def _map_follow_up_error(error: FollowUpError) -> Exception:
    if error.code == "cancelled":
        return CallCancelled(error.message, handle=error.handle, status="cancelled")
    if error.code == "task_state_uncertain":
        return TaskStateUncertain(error.message, handle=error.handle, status="task_state_uncertain")
    if error.code == "interrupted":
        return CallInterrupted(error.message, handle=error.handle, status=error.status)
    return CallRefused(
        error.message,
        handle=error.handle,
        status=error.status or "refused",
        reason_code=error.code,
    )


def resolve_legacy_turn(ctx: FlowContext, handle: str, invocation: str) -> int:
    """Recover a synthetic turn 1 only from an exact child invocation in this lineage."""
    history = ctx.app.state.task_history
    with history.serialized():
        task = TaskAccess(history, ctx.caller).require(handle, "read")
        details = (
            AssignmentDetails.model_validate(history.read_content(task.details))
            if task.details is not None
            else AssignmentDetails()
        )
        # Restart rekeys journal entries but not the child's immutable turn history.
        suffix = invocation.removeprefix(ctx.journal.run_id + ":")
        candidates = {invocation}
        candidates.update(
            f"{source['run_id']}:{suffix}"
            for source in ctx.journal.content.get("resumed_from", ())
            if source.get("run_id")
        )
        matches = {
            entry.turn
            for entry in details.turns
            if entry.turn > 1 and entry.invocation_id in candidates
        }
        # The latest settled turn can also still be named as the active invocation.
        if task.turn > 1 and details.active_turn_invocation in candidates:
            matches.add(task.turn)
        if len(matches) == 1:
            return matches.pop()
        raise TaskStateUncertain(
            "The original follow-up turn cannot be identified uniquely",
            handle=handle,
            invocation=invocation,
        )


async def accept_follow_up(ctx: FlowContext, call: FlowCall) -> tuple[str, int, str, str]:
    """Accept or recover one follow-up turn for ``call`` on its existing child handle.

    Returns ``(handle, turn, target_name, child_kind)``. Never creates a new child.
    """
    recorded = ctx.journal.call(call.invocation)
    if recorded is not None and recorded.get("handle") and recorded.get("turn"):
        handle = str(recorded["handle"])
        turn = int(recorded["turn"])
        if turn == 1:
            turn = await ctx.app.state.task_history.io.run(
                resolve_legacy_turn, ctx, handle, call.invocation
            )
        return (
            handle,
            turn,
            str(recorded.get("target") or call.name),
            str(recorded.get("kind") or "subagent"),
        )

    handle = call.follow_up_handle
    if not handle:
        raise CallRefused(
            "ctx.follow_up requires a child task handle",
            reason_code="invalid_handle",
        )

    # Guard: never allow targeting handles outside this flow's subtree (or carried-over runs).
    belongs = await ctx.app.state.task_history.io.run(_belongs_to_flow, ctx, handle)
    if not belongs:
        raise CallRefused(
            f"Task {handle!r} is not a child of this flow run and cannot take a follow-up turn",
            handle=handle,
            reason_code="not_flow_child",
        )

    prompt = render_input(call.input)
    if not prompt.strip():
        raise CallRefused(
            "ctx.follow_up requires non-empty follow-up input",
            handle=handle,
            reason_code="empty_input",
        )

    with ctx.journal.reserve_follow_up(call.invocation):
        return await _admit_follow_up(ctx, call, handle, prompt)


async def _admit_follow_up(
    ctx: FlowContext, call: FlowCall, handle: str, prompt: str
) -> tuple[str, int, str, str]:
    """Submit only after the journal can hold the accepted turn."""
    conversations = ctx.app.state.conversations
    stopped: asyncio.CancelledError | None = None
    try:
        receipt = await conversations.submit_follow_up(
            ctx.caller,
            handle,
            prompt,
            invocation_id=call.invocation,
            input_task_ids=call.evidence or None,
            parent_handle=ctx.root_handle,
        )
        pending: asyncio.Future[dict[str, Any]] = asyncio.wrap_future(receipt)
        try:
            await asyncio.wait([pending])
        except asyncio.CancelledError as stop:
            if receipt.cancel():
                raise
            # CoreIO has started admission. Keep the slot until its real outcome
            # is known; cancelling the asyncio wrapper cannot undo that write.
            await join_retirement(pending)
            if isinstance(refusal := pending.exception(), ValueError):
                raise stop from refusal
            stopped = stop
        accepted = pending.result()
    except FollowUpError as error:
        raise _map_follow_up_error(error) from error
    except AdmissionClosed as error:
        if error.stopping:
            raise CallCancelled(str(error), handle=handle, status="cancelled") from error
        raise CallRefused(str(error), handle=handle, reason_code="admission_closed") from error
    except (TaskAccessDenied, ValueError) as error:
        raise CallRefused(str(error), handle=handle, reason_code="follow_up_refused") from error

    resolved_handle = str(accepted["handle"])
    turn = int(accepted["turn"])
    origin = ctx.journal.find_call_by_handle(resolved_handle)
    target_name = (
        str(origin[1].get("target") or resolved_handle) if origin is not None else resolved_handle
    )
    child_kind = str(origin[1].get("kind") or "subagent") if origin is not None else "subagent"
    recording = asyncio.create_task(
        ctx.journal.record_follow_up(
            resolved_handle,
            call.invocation,
            turn=turn,
            status="accepted",
            started_at=now(),
            target=target_name,
            kind=child_kind,
        )
    )
    try:
        await asyncio.wait([recording])
    except asyncio.CancelledError as stop:
        stopped = stopped or stop
        await join_retirement(recording)
    recording.result()
    if stopped is not None:
        raise stopped
    return resolved_handle, turn, target_name, child_kind


def read_settled_turn(ctx: FlowContext, handle: str, turn: int) -> dict[str, Any] | None:
    """Read an already-settled turn ``turn`` of ``handle`` without seeing later turns.

    Returns ``None`` when ``turn`` is the handle's current active (unsettled) turn so the
    caller can wait for it via ``TaskOperations.wait``.
    """
    history = ctx.app.state.task_history
    with history.serialized():
        task = TaskAccess(history, ctx.caller).require(handle, "read")
        if task.kind not in {"Session", "Subagent"}:
            return None
        details = (
            AssignmentDetails.model_validate(history.read_content(task.details))
            if task.details is not None
            else AssignmentDetails()
        )
        for entry in details.turns:
            if entry.turn == turn:
                value = history.read_content(entry.result) if entry.result is not None else None
                return {
                    "handle": task.handle,
                    "status": entry.status,
                    "result": value,
                    "completed_at": entry.terminal_at or "",
                }
        if task.turn == turn and task.terminal_at is not None:
            value = history.read_content(task.result) if task.result is not None else None
            return {
                "handle": task.handle,
                "status": task.status,
                "result": value,
                "completed_at": task.terminal_at,
            }
        if task.turn > turn:
            return {
                "handle": task.handle,
                "status": "task_state_uncertain",
                "reason": f"Turn {turn} of {task.handle} was not archived before turn {task.turn}",
                "result": None,
                "completed_at": "",
            }
        return None
