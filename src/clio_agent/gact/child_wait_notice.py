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

Nothing here reads a model's prose or decides for the agent. It carries a state the
harness itself created (a pending question) to the agent that depends on it.
"""

from __future__ import annotations

from uuid import uuid4

from clio_agent.arc.task_types import QuestionDefinition, TaskSnapshot
from clio_agent.gact.native_work import now
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.task_publication import publish_task_notice

WAITING_EPISODE = "waiting:"
"""Prefix of the attention episode a child's wait on the person is published under."""
PROMPT_CHARS = 240


def waiting_message(definition: QuestionDefinition) -> str:
    """What the parent reads: that the child waits on the person, and for what."""
    prompt = " ".join(definition.prompt.split())
    if len(prompt) > PROMPT_CHARS:
        prompt = prompt[: PROMPT_CHARS - 1].rstrip() + "…"
    asked_by = "a tool it called" if definition.source != "ask_user" else "it"
    return (
        f"Waiting for the person: {asked_by} asked “{prompt}”. Nothing it is doing "
        "goes on until the person answers. The question is shown in this conversation; "
        "you can tell the person it is waiting, inspect this task, or cancel it."
    )


def question_posted(
    history: TaskHistory, question: TaskSnapshot, definition: QuestionDefinition
) -> bool:
    """Report a child's new pending question to its parent; whether a notice was published.

    ``question`` is the posted Question task. Only a session that was started by another
    task (a subagent, a flow's step) has a parent to tell: a root conversation's question
    is already in front of the person and wakes nobody.
    """
    child = history.latest_assignment(question.owner.session_id)
    if child is None or child.terminal_at is not None or child.kind != "Subagent":
        return False
    message = waiting_message(definition)
    observed = child
    if child.progress.message != message:
        observed = child.model_copy(
            update={
                "progress": child.progress.model_copy(update={"message": message}),
                "updated_at": now(),
            }
        )
        history.record_snapshot(observed, observation_id=uuid4().hex)
    content = history.write_content(
        child.owner.session_id,
        {
            "message": message,
            "session_id": question.owner.session_id,
            "waiting_on": "person",
            "question": question.handle,
            "source": definition.source,
        },
    )
    publish_task_notice(
        history, observed, episode=WAITING_EPISODE + question.handle, attention_content=content
    )
    return True


def is_waiting_notice(kind: str, episode: str | None) -> bool:
    """Whether a mail item is a child's wait on the person (it ends a ``wait_tasks``)."""
    return kind == "attention" and (episode or "").startswith(WAITING_EPISODE)
