"""A subagent that ends its turn waiting on nothing is reported once to the agent above it.

A subagent can end a turn without finishing: it yields, keeping its task open so a message
can still reach it (an A2A ``input-required`` child, a child that was refused something
and asks how to go on). Its parent is often inside ``wait_tasks`` on it and on its
siblings. A yield publishes no outcome, so an all-wait on a failed child and a yielded one
never returned: the parent learned the failures only when someone steered it (#1971).

When the yielded turn has released and nothing in CLIO will wake the child
(:func:`clio_agent.gact.assignment_input.waiting_for_input` reads ``awaiting_input``),
:func:`report_yield` publishes one ``attention`` notice for that turn to the child's owner,
under a :data:`~clio_agent.gact.child_wait_notice.WAITING_EPISODE` episode. That ends the
owner's ``wait_tasks`` once (or admits one turn of an idle owner), with every settled
sibling in its outcomes and this child marked as waiting. The child stays open: it is
not completed, and messaging it still resumes it. Whether to answer it, tell the person,
cancel it or wait again is the owner's decision.

Nothing here reads the child's prose. It carries a state the harness recorded (a yielded
assignment with no wake source) to the agent that depends on it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import AssignmentDetails
from clio_agent.gact.assignment_input import AWAITING_INPUT, waiting_for_input
from clio_agent.gact.child_wait_notice import WAITING_EPISODE
from clio_agent.gact.task_publication import publish_task_notice

if TYPE_CHECKING:
    from clio_agent.gact.conversations import Conversations

logger = logging.getLogger(__name__)

YIELD_MESSAGE = (
    "This subagent ended its turn without finishing and is waiting for input that nothing "
    "in CLIO will send. It is still open: its last report is on this task, and a message "
    "to it resumes it. You can message it, tell the person, cancel it, or go on waiting."
)


def tell_owner(app: Any, handle: str, turn_id: str) -> str:
    """Publish the yield notice for ``handle``'s released turn.

    Runs on the history writer. Published only for an open, non-standing Subagent whose
    yield nothing in CLIO will wake; the episode names the turn, so each yield is told
    once and a repeat call adds nothing. Returns ``"published"``, or the child's
    :func:`~clio_agent.gact.assignment_input.waiting_for_input` state when not
    (``""`` for a child that is not waiting).
    """
    history = app.state.task_history
    with history.serialized():
        task = history.task_snapshot(handle)
        if (
            task is None
            or task.kind != "Subagent"
            or task.terminal_at is not None
            or task.cancellation_requested_at is not None
        ):
            return ""
        details = (
            AssignmentDetails.model_validate(history.read_content(task.details))
            if task.details
            else AssignmentDetails()
        )
    if details.standing:
        return ""
    waiting = waiting_for_input(app, task)
    if waiting != AWAITING_INPUT:
        return waiting
    with history.serialized():
        content = history.write_content(
            task.owner.session_id,
            {
                "message": YIELD_MESSAGE,
                "session_id": task.owner.session_id,
                "waiting_on": "input",
                "source": "yield",
            },
        )
        publish_task_notice(
            history, task, episode=f"{WAITING_EPISODE}yield:{turn_id}", attention_content=content
        )
    return "published"


def report_yield(conversations: Conversations, sid: str, handle: str, turn_id: str) -> None:
    """Once ``sid``'s turn has released, tell the owner if the subagent waits on nothing."""
    loop = asyncio.get_running_loop()

    async def report() -> None:
        # The runner's pump reserves the released slot again at once to look for pending
        # input; that check is not work, so wait for it before reading the child. A check
        # that admits a turn keeps the slot, and that turn reports its own end.
        await conversations.runner.settle_admission(sid)
        told = await conversations.history.io.run(tell_owner, conversations.app, handle, turn_id)
        if told == "published":
            logger.info("Subagent yield reported handle=%s turn=%s", handle, turn_id)
        elif told == "retiring":
            logger.warning(
                "Subagent yield not reported reason=child_slot_still_reserved handle=%s turn=%s",
                handle,
                turn_id,
            )

    def start() -> None:
        conversations.retain_control(f"yield-notice:{handle}:{turn_id}", loop.create_task(report()))

    conversations.runner.run_when_released(sid, lambda: loop.call_soon_threadsafe(start))
