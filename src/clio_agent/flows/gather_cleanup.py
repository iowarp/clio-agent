"""Bounded cleanup of exact child dispatches after an unexpected gather failure."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from clio_agent.flows.call_wait import cancel_pending
from clio_agent.gact.conversation_dispatch_fence import (
    close_spawn_invocations,
    release_spawn_invocations,
)

if TYPE_CHECKING:
    from clio_agent.flows.context import FlowCall, FlowContext

logger = logging.getLogger(__name__)


def _matches_receipt(ctx: FlowContext, call: FlowCall, handle: str, turn: int) -> bool:
    """Check a journal handle against the current child, even if the parent is gone."""
    history = ctx.app.state.task_history
    child = history.task_snapshot(handle)
    if child is None or child.kind != "Subagent" or child.owner.human_id != ctx.caller.human_id:
        return False
    if call.kind != "follow_up":
        return (
            child.owner.parent_handle == ctx.root_handle
            and child.invocation_id == call.invocation
            and child.turn == 1
        )

    # A follow-up reuses the original spawn handle and invocation on the snapshot.
    from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

    if child.turn != turn or child.details is None:
        return False
    if child.owner.parent_handle != ctx.root_handle:
        roots = [ctx.root_handle, *(root for root, _ in ctx.journal.resume_from)]
        if not any(handle != root and handle in history.descendant_handles(root) for root in roots):
            return False
    details = AssignmentDetails.model_validate(history.read_content(child.details))
    return details.active_turn_invocation == call.invocation


async def quiesce_gather(
    ctx: FlowContext, calls: list[FlowCall], tasks: Sequence[asyncio.Task[Any]]
) -> None:
    """Cancel and confirm only accepted direct children of a failed all-gather."""
    history = ctx.app.state.task_history
    # Repeated awaits have separate local tasks but share one dispatch and receipt.
    dispatches = {call.invocation: call for call in calls if call.kind != "tool"}
    invocation_ids = tuple(dispatches)
    try:
        fence_future = history.io.submit(
            close_spawn_invocations,
            ctx.app.state.conversations,
            ctx.root_handle,
            invocation_ids,
        )
        confirmed_children = await asyncio.wait_for(
            asyncio.shield(asyncio.wrap_future(fence_future)),
            timeout=5,
        )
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

    caller = ctx.caller
    for call in dispatches.values():
        try:
            row = ctx.journal.call(call.invocation) or {}
            handles = children.get(call.invocation, ())
            if not handles and row.get("handle"):
                if row.get("status") == "completed":
                    continue
                handle = str(row["handle"])
                turn = int(row.get("turn") or 1)
                if not await asyncio.wait_for(
                    history.io.run(_matches_receipt, ctx, call, handle, turn), timeout=5
                ):
                    await ctx._settle(
                        call.invocation,
                        "cleanup_uncertain",
                        handle=handle,
                        turn=turn,
                        follow_up=call.kind == "follow_up",
                    )
                    continue
                handles = (handle,)
            if not handles:
                if row.get("status") in {"dispatching", "cleanup_uncertain"}:
                    await ctx.journal.record_call(
                        call.invocation,
                        {
                            **row,
                            "status": "not_accepted" if fence_confirmed else "cleanup_uncertain",
                        },
                    )
                continue
            outcomes = []
            for handle in handles:
                await asyncio.wait_for(
                    ctx.app.state.conversations.cancel(caller, handle, cascade=True), timeout=5
                )
                outcomes.append(
                    await asyncio.wait_for(
                        ctx.app.state.task_operations.wait(
                            caller, handle, "all", settle_awaiting_input=True
                        ),
                        timeout=10,
                    )
                )
            terminal = (outcomes[0].get("outcomes") or [{}])[0]
            uncertain = len(handles) != 1 or any(item.get("pending") for item in outcomes)
            row = ctx.journal.call(call.invocation) or {}
            await ctx.journal.record_call(
                call.invocation,
                {
                    **row,
                    "kind": call.kind,
                    "target": call.name,
                    **({"handle": handles[0]} if len(handles) == 1 else {}),
                    "status": "cleanup_uncertain"
                    if uncertain
                    else str(terminal.get("status") or "cleanup_uncertain"),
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
                await ctx._settle(call.invocation, "cleanup_uncertain")
            except Exception:
                logger.exception(
                    "gather cleanup reason=gather_cleanup_unrecorded invocation=%s",
                    call.invocation,
                )
    if not pending_calls:
        try:
            history.io.submit(
                release_spawn_invocations,
                ctx.app.state.conversations,
                ctx.root_handle,
                invocation_ids,
            )
        except Exception:
            # The queued release is not required for safety: terminal parents
            # reject future work, and a delayed release stays ordered after closure.
            logger.exception(
                "gather cleanup reason=gather_release_deferred root=%s", ctx.root_handle
            )
