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

from clio_agent.arc.task_types import AssignmentDetails, MailItem, TaskSnapshot
from clio_agent.gact.assignment_input import AWAITING_INPUT, waiting_for_input
from clio_agent.gact.child_wait_notice import WAITING_EPISODE
from clio_agent.gact.conversation_stop_hold import STOPPED_KEY
from clio_agent.gact.task_publication import publish_task_notice

if TYPE_CHECKING:
    from clio_agent.gact.conversations import Conversations

logger = logging.getLogger(__name__)

YIELD_EPISODE = f"{WAITING_EPISODE}yield:"

YIELD_MESSAGE = (
    "This subagent ended its turn without finishing and is waiting for input that nothing "
    "in CLIO will send. It is still open: its last report is on this task, and a message "
    "to it resumes it. You can message it, tell the person, cancel it, or go on waiting."
)


def _episode_prefix(task: TaskSnapshot) -> str:
    # The content-addressed details include the segment ID, even for identical answers.
    assert task.details is not None
    return f"{YIELD_EPISODE}{task.turn}:{task.details.content_id}:"


def _current_yield(app: Any, task: TaskSnapshot | None, episode: str) -> bool:
    if (
        task is None
        or task.kind != "Subagent"
        or task.details is None
        or not episode.startswith(_episode_prefix(task))
        or task.activity not in {"yielded", "waiting_for_input"}
        or task.terminal_at is not None
        or app.state.conversations.cancelling(task)
        or app.state.conversations.cancellation_job(task)
    ):
        return False
    session = app.state.sessions.get(task.owner.session_id)
    return session is not None and not session.metadata.get(STOPPED_KEY)


def is_stale(app: Any, item: MailItem) -> bool:
    """A queued yield must not wake the parent for a newer or stopped child turn."""
    episode = item.episode or ""
    if item.kind != "attention" or not episode.startswith(YIELD_EPISODE):
        return False
    task = app.state.task_history.task_snapshot(item.handle) if item.handle else None
    return not _current_yield(app, task, episode)


def tell_owner(app: Any, task: TaskSnapshot, turn_id: str) -> str:
    """Publish the yield notice for the exact snapshot captured before slot release.

    Runs on the history writer. Published only for an open, non-standing Subagent whose
    yield nothing in CLIO will wake; the episode names the turn, so each yield is told
    once and a repeat call adds nothing. Returns ``"published"``, or the child's
    :func:`~clio_agent.gact.assignment_input.waiting_for_input` state when not
    (``""`` for a child that is not waiting).
    """
    history = app.state.task_history
    if task.details is None:
        return ""
    episode = _episode_prefix(task) + turn_id
    with history.serialized():
        if not _current_yield(app, history.task_snapshot(task.handle), episode):
            return ""
        details = AssignmentDetails.model_validate(history.read_content(task.details))
        if details.standing or details.yield_turn_id != turn_id:
            return ""
        waiting = waiting_for_input(app, task)
        if waiting != AWAITING_INPUT:
            return waiting
        content = history.write_content(
            task.owner.session_id,
            {
                "message": YIELD_MESSAGE,
                "session_id": task.owner.session_id,
                "waiting_on": "input",
                "source": "yield",
            },
        )
        # A Stop can take effect before its cancellation snapshot reaches Core.
        if not _current_yield(app, history.task_snapshot(task.handle), episode):
            return ""
        publish_task_notice(history, task, episode=episode, attention_content=content)
    return "published"


def report_yield(conversations: Conversations, task: TaskSnapshot, turn_id: str) -> None:
    """After the turn releases, tell the owner if the subagent waits on nothing."""
    if task.activity not in {"yielded", "waiting_for_input"}:
        return
    sid, handle = task.owner.session_id, task.handle
    identity = f"yield-notice:{handle}:{turn_id}"
    loop = asyncio.get_running_loop()

    async def report() -> None:
        # The runner's pump reserves the released slot again at once to look for pending
        # input; that check is not work, so wait for it, however long it queues, before
        # reading the child. A check that admits a turn keeps the slot, and that turn
        # reports its own end.
        await conversations.runner.settle_admission(sid, None)
        told = await conversations.history.io.run(tell_owner, conversations.app, task, turn_id)
        if told == "published":
            logger.info("Subagent yield reported handle=%s turn=%s", handle, turn_id)
        elif told == "retiring":
            logger.info(
                "Subagent yield not reported reason=child_turn_admitted handle=%s turn=%s",
                handle,
                turn_id,
            )

    async def send() -> None:
        try:
            await report()
        except Exception:
            if not conversations.history.requires_recovery:
                raise
            # Retry only this notice, never the already confirmed segment.
            logger.warning("Subagent yield deferred reason=core_recovery id=%s", identity)
            conversations.recovery.defer(identity, report)

    def start() -> None:
        conversations.retain_control(identity, loop.create_task(send()))

    conversations.runner.run_when_released(sid, lambda: loop.call_soon_threadsafe(start))
