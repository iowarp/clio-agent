"""Bounded cleanup of exact child dispatches after an unexpected gather failure."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from clio_agent.flows.call_wait import cancel_pending, join_retirement
from clio_agent.flows.follow_up import resolve_legacy_turn
from clio_agent.gact.conversation_dispatch_fence import (
    close_spawn_invocations,
    release_spawn_invocations,
    schedule_spawn_cleanup,
)

if TYPE_CHECKING:
    from clio_agent.arc.task_types import TaskSnapshot
    from clio_agent.flows.context import FlowCall, FlowContext

logger = logging.getLogger(__name__)


def _select_receipt(
    ctx: FlowContext, call: FlowCall, handle: str, turn: int
) -> TaskSnapshot | None:
    """Check a journal handle against the current child, even if the parent is gone."""
    history = ctx.app.state.task_history
    child = history.task_snapshot(handle)
    if child is None or child.kind != "Subagent" or child.owner.human_id != ctx.caller.human_id:
        return None
    if call.kind != "follow_up":
        if child.owner.parent_handle != ctx.root_handle or child.invocation_id != call.invocation:
            return None
        return child if child.turn == 1 else None
    if child.turn != turn:
        return None
    if child.owner.parent_handle != ctx.root_handle:
        roots = [ctx.root_handle, *(root for root, _ in ctx.journal.resume_from)]
        if not any(handle != root and handle in history.descendant_handles(root) for root in roots):
            return None
    return child


async def quiesce_gather(
    ctx: FlowContext, calls: list[FlowCall], tasks: Sequence[asyncio.Task[Any]]
) -> None:
    """Cancel and confirm only accepted direct children of a failed all-gather."""
    history = ctx.app.state.task_history
    owner = ctx.app.state.conversations
    caller = ctx.caller
    # Repeated awaits have separate local tasks but share one dispatch and receipt.
    dispatches = {call.invocation: call for call in calls if call.kind != "tool"}
    invocation_ids = tuple(dispatches)
    try:
        fence_future = history.io.submit(
            close_spawn_invocations,
            owner,
            ctx.root_handle,
            invocation_ids,
        )
        fence = asyncio.wrap_future(fence_future)
        done, _ = await asyncio.wait([fence], timeout=5)
        if not done:
            # Only the timed-out path needs a second owner to take the receipt.
            fence_future.add_done_callback(partial(schedule_spawn_cleanup, owner, caller))
            fence.add_done_callback(
                lambda result: None if result.cancelled() else result.exception()
            )
            raise TimeoutError("gather dispatch fence did not settle")
        confirmed_children = fence.result()
        if confirmed_children is None:
            logger.warning(
                "gather cleanup reason=gather_parent_unavailable root=%s", ctx.root_handle
            )
    except Exception:
        # Unconfirmed fence: children without a receipt are recorded cleanup_uncertain.
        logger.exception("gather cleanup reason=gather_fence_unconfirmed root=%s", ctx.root_handle)
        confirmed_children = None
    fence_confirmed = confirmed_children is not None
    children = confirmed_children or {}
    cancel_pending(tasks)
    _, pending_calls = await asyncio.wait(tasks, timeout=5)
    # A committing follow-up owns its receipt until the folded row is recorded.
    # Do not inspect the journal or release its fence ahead of that handoff.
    committing = [
        task
        for call, task in zip(calls, tasks, strict=True)
        if call.kind == "follow_up" and task in pending_calls
    ]
    if committing:
        await join_retirement(*committing)
        pending_calls = {task for task in pending_calls if not task.done()}

    for call in dispatches.values():
        follow_up = call.kind == "follow_up"
        row = ctx.journal.call(call.invocation) or {}
        if row.get("status") == "completed" or (not follow_up and row.get("turns")):
            continue
        recorded = row.get("turn") if follow_up else 1
        handle = str(row.get("handle") or "")
        if follow_up and not handle:
            continue  # No journaled turn to settle or authorize by handle.
        if not isinstance(recorded, int) or recorded < 1:
            logger.error("gather cleanup reason=missing_turn invocation=%s", call.invocation)
            continue
        turn: int = recorded
        try:
            if follow_up and turn == 1:
                turn = await asyncio.wait_for(
                    history.io.run(resolve_legacy_turn, ctx, handle, call.invocation), timeout=5
                )
            selected = children.get(call.invocation, ())
            if not selected and handle:
                receipt = await asyncio.wait_for(
                    history.io.run(_select_receipt, ctx, call, handle, turn), timeout=5
                )
                if receipt is None:
                    raise ValueError("Unconfirmed gather child or stale turn")
                selected = (receipt,)
            if not selected:
                if row.get("status") in {"dispatching", "cleanup_uncertain"}:
                    await ctx.journal.record_call(
                        call.invocation,
                        {
                            **row,
                            "status": "not_accepted" if fence_confirmed else "cleanup_uncertain",
                        },
                    )
                continue
            outcomes: list[dict[str, Any]] = []
            for child in selected:
                if child.turn != turn:
                    raise ValueError("Gather child has moved to a different turn")
                control = await asyncio.wait_for(
                    owner.cancel_task(caller, child, flow_invocation=call.invocation), timeout=5
                )
                if control.get("error"):
                    raise ValueError(control["error"])
                if control.get("cancellation_requested") is False:
                    outcomes.append({"outcomes": [control]})
                    continue
                outcomes.append(
                    await asyncio.wait_for(
                        ctx.app.state.task_operations.wait(
                            caller, child.handle, "all", settle_awaiting_input=True
                        ),
                        timeout=10,
                    )
                )
            terminal = (outcomes[0].get("outcomes") or [{}])[0]
            uncertain = (
                len(selected) != 1 or terminal.get("pending") or outcomes[0].get("unfinished")
            )
            status = (
                "cleanup_uncertain"
                if uncertain
                else str(terminal.get("status") or "cleanup_uncertain")
            )
            if follow_up:
                await ctx.journal.record_follow_up(
                    handle, call.invocation, turn=turn, status=status, cleanup_outcome=outcomes
                )
                continue
            row = ctx.journal.call(call.invocation) or {}
            if row.get("turns"):
                continue
            await ctx.journal.record_call(
                call.invocation,
                {
                    **row,
                    "kind": call.kind,
                    "target": call.name,
                    **({"handle": selected[0].handle} if len(selected) == 1 else {}),
                    "status": status,
                    "cleanup_outcome": outcomes,
                    **call.group(),
                },
            )
        except Exception:
            # The owning flow still fails with its original error. A missing
            # control/settlement receipt is represented as unresolved history.
            logger.exception(
                "gather cleanup reason=gather_child_cleanup_failed invocation=%s", call.invocation
            )
            try:
                await ctx._settle(
                    call.invocation,
                    "cleanup_uncertain",
                    handle=handle,
                    turn=turn,
                    follow_up=follow_up,
                )
            except Exception:
                logger.exception(
                    "gather cleanup reason=gather_cleanup_unrecorded invocation=%s",
                    call.invocation,
                )
    if not pending_calls:
        try:
            history.io.submit(
                release_spawn_invocations,
                owner,
                ctx.root_handle,
                invocation_ids,
            )
        except Exception:
            # The queued release is not required for safety: terminal parents
            # reject future work, and a delayed release stays ordered after closure.
            logger.exception(
                "gather cleanup reason=gather_release_deferred root=%s", ctx.root_handle
            )
