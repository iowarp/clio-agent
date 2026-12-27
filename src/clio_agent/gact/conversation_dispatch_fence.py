"""Exact invocation fences for accepted flow calls whose receipt raced an error."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from clio_agent.gact.task_access import TaskCaller
from clio_agent.gact.task_history_queries import direct_child_by_invocation

if TYPE_CHECKING:
    from concurrent.futures import Future

    from clio_agent.arc.task_types import TaskSnapshot
    from clio_agent.gact.conversations import Conversations

logger = logging.getLogger(__name__)


def close_spawn_invocations(
    owner: Conversations,
    parent_handle: str,
    invocation_ids: tuple[str, ...],
) -> dict[str, tuple[TaskSnapshot, ...]] | None:
    """Fence exact not-yet-accepted calls and return their committed child snapshots.

    Runs on CoreIO's serialized queue after any earlier create transaction.
    A reopened child still names its original spawn; it is not that spawn's turn.
    """
    owner._closed_spawn_invocations.update(
        (parent_handle, invocation_id) for invocation_id in invocation_ids
    )
    root = owner.history.task_snapshot(parent_handle)
    if root is None:
        return None
    matches: dict[str, tuple[TaskSnapshot, ...]] = {}
    for invocation_id in invocation_ids:
        rows = direct_child_by_invocation(
            owner.history,
            parent_handle,
            invocation_id,
            session_id=root.owner.session_id,
            human_id=root.owner.human_id,
        )
        matches[invocation_id] = rows
    return matches


def release_spawn_invocations(
    owner: Conversations, parent_handle: str, invocation_ids: tuple[str, ...]
) -> None:
    """Retire fences after the associated dispatch coroutines have ended."""
    owner._closed_spawn_invocations.difference_update(
        (parent_handle, invocation_id) for invocation_id in invocation_ids
    )


def schedule_spawn_cleanup(
    owner: Conversations,
    caller: TaskCaller,
    fence: Future[dict[str, tuple[TaskSnapshot, ...]] | None],
) -> None:
    """Retire late commits even after the flow's own event loop has closed."""
    try:
        matches = fence.result()
    except Exception:
        logger.exception("gather cleanup reason=late_gather_fence_failed")
        return
    loop = owner._loop
    if not matches or loop is None or loop.is_closed():
        return

    async def request(child: TaskSnapshot, invocation: str) -> None:
        result = await owner.cancel_task(caller, child, flow_invocation=invocation)
        if result.get("error"):
            logger.warning(
                "late flow child cleanup handle=%s reason=%s", child.handle, result["error"]
            )

    def schedule() -> None:
        if owner._closing:
            return
        for invocation, children in matches.items():
            for child in children:
                if child.turn == 1 and child.terminal_at is None:
                    task = asyncio.create_task(request(child, invocation))
                    owner.retain_control("flow-child-cleanup:" + child.handle, task)

    loop.call_soon_threadsafe(schedule)
