"""A child that starts waiting on the person is reported to the agent that started it.

A subagent or a flow's step can post a question (its own, or a tool's input round such
as a search-source consent) and then wait for the person. The agent that started it is
usually inside ``wait_tasks`` on that child and, until now, learned nothing: the wait
showed in the child's own conversation and in the server log only.

:func:`question_posted` records the wait on the child's task (``progress.message``) and
publishes one ``attention`` notice for it through the ordinary owner/subscriber path
(:func:`clio_agent.gact.task_publication.publish_task_notice`), under an episode that
starts with :data:`WAITING_EPISODE`. :mod:`clio_agent.gact.session_mail` lets that
episode end a ``wait_tasks``, so the parent reads who is waiting on what and decides:
tell the person, look at the child, cancel it, or go on waiting.
Once the question closes, only its unread notices are withdrawn. A notice already
committed to a model iteration remains part of that iteration's history.

A subagent's tool call that gets no reply is carried up the same way
(:func:`call_stalled`, from the call's own silence watcher), so the agent waiting on that
subagent knows what it is waiting behind.

A task of the agent's own can do the same after its call has returned a handle (a run
held for the person's approval): :func:`asking_task` finds it and the agent that holds
the handle is told the same way.

Nothing here reads a model's prose or decides for the agent. It carries a state the
harness itself created (a pending question) to the agent that depends on it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from uuid import uuid4

from clio_agent.arc.task_types import MailItem, QuestionDefinition, TaskSnapshot
from clio_agent.gact.native_work import now
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.task_publication import publish_task_notice, task_owner_recipient

WAITING_EPISODE = "waiting:"
"""Prefix of the attention episode a child's wait on the person is published under."""
WAITING_CLOSED_PREFIX = "waiting_closed:"
"""Prefix of the progress-clearing observation_id emitted when a question closes."""
WAITING_RESTORED_MARKER = ":restored:"
"""Separator naming a concurrent question restored when another question closes."""
PROMPT_CHARS = 240


_CONVERSATIONS = frozenset({"Session", "Subagent", "Question"})

MAX_ANCESTORS = 8
"""How far up the notice travels; spawn depth is bounded at the same number."""


def waiting_message(definition: QuestionDefinition, *, through: str = "") -> str:
    """What an agent reads: who waits on the person, and for what.

    ``through`` names the subagent in between when the reader is further up than the
    session that asked.
    """
    prompt = " ".join(definition.prompt.split())
    if len(prompt) > PROMPT_CHARS:
        prompt = prompt[: PROMPT_CHARS - 1].rstrip() + "…"
    tool_round = definition.source != "ask_user"
    asked_by = "a tool it called" if tool_round else "it"
    where = f"A subagent under it ({through}) is waiting" if through else "Waiting"
    shared = (
        " Every other call that needs the same answer, in any subagent, waits on this one"
        " question too."
        if tool_round
        else ""
    )
    return (
        f"{where} for the person: {asked_by} asked “{prompt}”. Nothing that depends on "
        f"the answer goes on until the person gives it.{shared} The question is shown in "
        "the person's conversation; you can tell the person it is waiting, inspect this "
        "task, or cancel it."
    )


def _asking_task(
    history: TaskHistory,
    question: TaskSnapshot,
    definition: QuestionDefinition,
    *,
    include_terminal: bool = False,
) -> TaskSnapshot | None:
    handle = question.owner.parent_handle
    elicitation = definition.metadata.get("elicitation")
    key = str(elicitation.get("input_key") or "") if isinstance(elicitation, Mapping) else ""
    if not handle or not key or key.startswith("inline:"):
        return None
    task = history.task_snapshot(handle)
    if task is None or task.kind in _CONVERSATIONS:
        return None
    if not include_terminal and task.terminal_at is not None:
        return None
    return task


def asking_task(
    history: TaskHistory, question: TaskSnapshot, definition: QuestionDefinition
) -> TaskSnapshot | None:
    """The running task that asked, when the agent is not blocked inside its call.

    A server's task (a job being submitted, an install) can stop to ask the person
    after its call has returned a handle to the agent. The question then names that
    task as its parent and its input key is the task's own, not an ``inline:`` one
    (an inline request belongs to a call the agent is still inside, which hears the
    answer as the call's result).
    """
    return _asking_task(history, question, definition, include_terminal=False)


def task_waiting_message(definition: QuestionDefinition) -> str:
    """What the agent reads when a task of its own stopped to ask the person."""
    prompt = " ".join(definition.prompt.split())
    if len(prompt) > PROMPT_CHARS:
        prompt = prompt[: PROMPT_CHARS - 1].rstrip() + "…"
    return (
        f"This task is waiting for the person: it asked “{prompt}”. It has not gone on, "
        "and nothing it would start (a job, an install) exists yet. The question is shown "
        "in the person's conversation; you can tell the person it is waiting, or cancel "
        "the task."
    )


def _progress(
    history: TaskHistory,
    task: TaskSnapshot,
    message: str,
    *,
    question: bool,
    observation_id: str | None = None,
) -> TaskSnapshot:
    if task.progress.message == message:
        return task
    observed = task.model_copy(
        update={
            "progress": task.progress.model_copy(update={"message": message}),
            "updated_at": now(),
        }
    )
    # Subscribers already get the exact attention episode. A second, unkeyed progress
    # wake would outlive it when the person answers.
    history.record_snapshot(
        observed, observation_id=observation_id or uuid4().hex, notify_progress=not question
    )
    return observed


def _ancestors(
    history: TaskHistory,
    child: TaskSnapshot | None,
    *,
    include_terminal: bool = False,
) -> Iterator[tuple[TaskSnapshot, str]]:
    """Yield each subagent and the intervening child's name, starting at the asker."""
    through = ""
    for _ in range(MAX_ANCESTORS):
        if child is None or child.kind != "Subagent":
            break
        if not include_terminal and child.terminal_at is not None:
            break
        yield child, through
        parent_handle = child.owner.parent_handle
        through = child.label or child.owner.session_id
        child = history.task_snapshot(parent_handle) if parent_handle else None


def question_posted(
    history: TaskHistory, question: TaskSnapshot, definition: QuestionDefinition
) -> int:
    """Report a new pending question to whoever depends on the asker; how many were told.

    ``question`` is the posted Question task. A task of the session's own that asked after
    its call returned is reported to the session; a subagent's question is reported up its
    chain of parents, so the root agent learns of it as well as the agent in between. A
    root conversation's own question is already in front of the person and wakes nobody.
    """
    told = 0
    for task, message in _question_targets(history, question, definition):
        observed = _progress(
            history,
            task,
            message,
            question=True,
            observation_id=f"{WAITING_EPISODE}{question.handle}:{uuid4().hex}",
        )
        content = history.write_content(
            task.owner.session_id,
            {
                "message": message,
                "session_id": question.owner.session_id,
                "waiting_on": "person",
                "question": question.handle,
                "source": definition.source if task.kind == "Subagent" else "mcp_elicitation",
            },
        )
        publish_task_notice(
            history, observed, episode=WAITING_EPISODE + question.handle, attention_content=content
        )
        told += 1
    return told


def _question_targets(
    history: TaskHistory,
    question: TaskSnapshot,
    definition: QuestionDefinition,
    *,
    include_terminal: bool = False,
) -> Iterator[tuple[TaskSnapshot, str]]:
    asker = _asking_task(history, question, definition, include_terminal=include_terminal)
    if asker is not None:
        yield asker, task_waiting_message(definition)
    assignment = history.task_snapshot(question.owner.assignment_id)
    for child, through in _ancestors(history, assignment, include_terminal=include_terminal):
        yield child, waiting_message(definition, through=through)


def historical_question_targets(
    history: TaskHistory, question: TaskSnapshot, definition: QuestionDefinition
) -> Iterator[tuple[TaskSnapshot, str]]:
    """Yield ``(target_task, waiting_message)`` for provenance, including finished tasks."""
    yield from _question_targets(history, question, definition, include_terminal=True)


def is_waiting_progress_message(message: str) -> bool:
    """Return True when ``message`` matches a canonical Question waiting progress frame."""
    if not message:
        return False
    return message.startswith(
        ("Waiting for the person: ", "This task is waiting for the person: ")
    ) or (
        message.startswith("A subagent under it (") and ") is waiting for the person: " in message
    )


def is_legacy_wait_observation_id(observation_id: str) -> bool:
    """Return True when an observation ID lacks full current-format Question handle tags.

    Current-format ``waiting:<q>:<uuid>`` and ``waiting_closed:<q1>:restored:<q2>:<uuid>``
    observations already carry every involved Question handle, and stall notices
    (``waiting:stall:...``) do not belong to a Question. Untagged random-UUID observations
    and single-handle ``waiting_closed:<q1>:<uuid>`` observations that still carry a
    waiting ``progress.message`` require Question provenance lookup.
    """
    if observation_id.startswith(WAITING_EPISODE):
        return False
    if observation_id.startswith(WAITING_CLOSED_PREFIX):
        return WAITING_RESTORED_MARKER not in observation_id
    return True


def _remaining_wait(history: TaskHistory, task: TaskSnapshot) -> tuple[str, str]:
    """Restore a concurrent question's handle and line, even if its attention was already read."""
    pending = (
        other
        for handle in history.tree_handles(task.owner.session_id, active_only=True)
        if (other := history.task_snapshot(handle)) is not None
        and other.kind == "Question"
        and other.raw_status == "pending"
    )
    for other in sorted(pending, key=lambda item: item.created_at, reverse=True):
        if other.details is None:
            continue
        definition = QuestionDefinition.model_validate(history.read_content(other.details))
        for target, message in _question_targets(history, other, definition):
            if target.handle == task.handle:
                return other.handle, message
    return "", ""


def question_closed(
    history: TaskHistory, question: TaskSnapshot, definition: QuestionDefinition
) -> None:
    """Retire only this question's unread notices under the Question writer lock."""
    episode = WAITING_EPISODE + question.handle
    for task, message in _question_targets(history, question, definition):
        recipients = {
            sub.recipient_session for sub in history.subscriptions(task.handle) if sub.enabled
        }
        if owner := task_owner_recipient(history, task):
            recipients.add(owner)
        for sid in recipients:
            for item in history.pending_mail(sid):
                if (
                    item.kind == "attention"
                    and item.sender_human is None
                    and item.sender_session is None
                    and item.handle == task.handle
                    and item.episode == episode
                ):
                    history.withdraw_mail(sid, item.id)
        # Only undo our own status line, never newer work or a separate call stall.
        if task.progress.message == message:
            restored_handle, restored_message = _remaining_wait(history, task)
            if restored_handle:
                observation_id = (
                    f"{WAITING_CLOSED_PREFIX}{question.handle}"
                    f"{WAITING_RESTORED_MARKER}{restored_handle}:{uuid4().hex}"
                )
            else:
                observation_id = f"{WAITING_CLOSED_PREFIX}{question.handle}:{uuid4().hex}"
            _progress(
                history,
                task,
                restored_message,
                question=True,
                observation_id=observation_id,
            )


def waiting_question_handle(kind: str, episode: str | None) -> str:
    """Return the Question handle carried by a child waiting notice, else ``""``."""
    if not is_waiting_notice(kind, episode):
        return ""
    handle = (episode or "").removeprefix(WAITING_EPISODE)
    if not handle or handle.startswith("stall:"):
        return ""
    return handle


def waiting_observation_handles(observation_id: str) -> tuple[str, ...]:
    """Return every Question handle carried by a waiting progress observation ID."""
    if observation_id.startswith(WAITING_EPISODE):
        rest = observation_id.removeprefix(WAITING_EPISODE)
        if rest.startswith("stall:") or ":" not in rest:
            return ()
        handle = rest.rsplit(":", 1)[0]
        return (handle,) if handle else ()
    if observation_id.startswith(WAITING_CLOSED_PREFIX):
        rest = observation_id.removeprefix(WAITING_CLOSED_PREFIX)
        if ":" not in rest:
            return ()
        body = rest.rsplit(":", 1)[0]
        if WAITING_RESTORED_MARKER in body:
            closed_h, restored_h = body.split(WAITING_RESTORED_MARKER, 1)
            return tuple(h for h in (closed_h, restored_h) if h)
        return (body,) if body else ()
    return ()


def waiting_observation_handle(observation_id: str) -> str:
    """Return the primary Question handle carried by a waiting progress observation ID."""
    handles = waiting_observation_handles(observation_id)
    return handles[0] if handles else ""


def resolved_wait(history: TaskHistory, item: MailItem) -> bool:
    """Recheck retained mail after recovery and when an answer races model staging."""
    if item.sender_human or item.sender_session:
        return False
    handle = waiting_question_handle(item.kind, item.episode)
    if not handle:
        return False
    question = history.task_snapshot(handle)
    return question is not None and question.kind == "Question" and question.terminal_at is not None


def stalled_message(server: str, tool: str, silent_s: float, *, through: str = "") -> str:
    """What an agent reads when a call under it has had no reply."""
    minutes, rest = divmod(int(silent_s), 60)
    waited = f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"
    where = f"A subagent under it ({through}) has" if through else "It has"
    return (
        f"{where} a tool call with no reply: {server} {tool} has been silent for {waited} "
        "and is still waiting. Nothing has failed and there is no time limit on the call. "
        "You can go on waiting, inspect this task, tell the person, or cancel it."
    )


def call_stalled(
    history: TaskHistory, session_id: str, server: str, tool: str, silent_s: float, call: str
) -> int:
    """Report a subagent's silent tool call up its chain of parents; how many were told.

    ``call`` names the one call (its notices repeat as the silence grows; each parent is
    told once per call). The session that made the call reads the notice on the call's
    own row, so only the agents above it are told here.
    """
    told = 0
    episode = f"{WAITING_EPISODE}stall:{server}:{tool}:{call}"
    for child, through in _ancestors(history, history.latest_assignment(session_id)):
        message = stalled_message(server, tool, silent_s, through=through)
        observed = _progress(history, child, message, question=False)
        content = history.write_content(
            child.owner.session_id,
            {
                "message": message,
                "session_id": session_id,
                "waiting_on": "tool",
                "server": server,
                "tool": tool,
                "silent_s": str(round(silent_s)),
            },
        )
        publish_task_notice(history, observed, episode=episode, attention_content=content)
        told += 1
    return told


async def report_stalled_call(server: str, tool: str, silent_s: float, call: str) -> None:
    """From the call's own watcher: tell the agents above the calling session, if any."""
    from clio_agent.gact import context  # noqa: PLC0415

    app, session_id = context.active_app(), context.active_session_id()
    history = getattr(getattr(app, "state", None), "task_history", None)
    if history is None or not session_id:
        return
    await history.io.run(call_stalled, history, session_id, server, tool, silent_s, call)


def is_waiting_notice(kind: str, episode: str | None) -> bool:
    """Whether a mail item is a child's wait on the person (it ends a ``wait_tasks``)."""
    return kind == "attention" and (episode or "").startswith(WAITING_EPISODE)
