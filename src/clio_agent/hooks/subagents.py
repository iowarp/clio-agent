"""The hooks around a subagent: before it is admitted, and before its answer is delivered.

Both fire in the conversation that gives the work out, since it is that work which starts and
that conversation which reads the answer. So its plugins guard what it delegates, whoever does
the work, and a question about a subagent reaches the person where they are.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from clio.hooks import On
from clio.hooks.events import SubagentStartEvent, SubagentStopEvent
from clio.hooks.words import Power, TurnStatus
from clio_agent.hooks import engine
from clio_agent.hooks._conversation import HOOK_DENIED, in_conversation, name_of, refusal_of
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.tools.harness_notes import HOOK_MARKER

if TYPE_CHECKING:
    from clio_agent.arc.task_types import TaskSnapshot
    from clio_agent.gact.conversation_assignments import ConversationOutcome

#: How often hooks sent the subagent back since its last answer, on its conversation.
SENT_BACK_KEY = "subagent_sent_back"
#: The key of a subagent's result that names the behaviors which changed it.
CHANGED_KEY = "changed_by"
#: Of a task that did not complete there is no answer to work on.
_NO_ANSWER = frozenset({Power.deny, Power.change, Power.add})


@dataclass(frozen=True)
class Starting:
    """A subagent as the hooks let it start."""

    task: str
    #: What it reads with its task.
    context: str = ""
    #: Why it does not start; ``None``: it does.
    refusal: str | None = None

    def refused(self) -> dict[str, Any]:
        """The answer to the call that would have started it."""

        return {"accepted": False, "error": self.refusal, "reason": HOOK_DENIED}


def starting(app: Any, *, session_id: str, subagent: str, task: str, task_id: str) -> Starting:
    """Fire ``subagent_start`` for the work the conversation ``session_id`` gives out.

    For a thread of its own: it waits for the person when a hook asks.
    """

    dispatcher = engine.installed()
    with in_conversation(app, session_id):
        if dispatcher is None or not dispatcher.runs_on(On.subagent_start, session_id):
            return Starting(task)
        outcome = engine.fire(
            On.subagent_start,
            SubagentStartEvent(
                session_id=session_id,
                cwd=_folder(app, session_id),
                subagent=subagent,
                task=task,
                task_id=task_id,
            ),
            check=_has_task,
        )
        if outcome.stopped:
            return Starting(task, refusal="The turn was stopped before the subagent started.")
        refusal = outcome.denied.reason if outcome.denied is not None else None
        if refusal is None:
            refusal = refusal_of(app, session_id, outcome.questions)
        elif not refusal:
            refusal = f"{name_of(outcome.ended)} stopped it"
    event = outcome.event
    assert isinstance(event, SubagentStartEvent)
    return Starting(event.task, outcome.added(), refusal)


def _has_task(event: Any) -> None:
    if not event.task.strip():
        raise ValueError("a subagent needs a task: refuse it instead")


def finished(app: Any, task: TaskSnapshot, outcome: ConversationOutcome) -> ConversationOutcome:
    """Fire ``subagent_stop`` for a subagent whose work is over, before that is recorded.

    Returns:
        The outcome its caller gets; one that yields when a hook sent the subagent back, whose
        reason waits for it as its next input.
    """

    parent = _parent_of(app, task)
    dispatcher = engine.installed()
    if dispatcher is None or not parent:
        return outcome
    with in_conversation(app, parent):
        if not dispatcher.runs_on(On.subagent_stop, parent):
            return outcome
        session = app.state.sessions.get(task.owner.session_id)
        sent_back = int((getattr(session, "metadata", None) or {}).get(SENT_BACK_KEY) or 0)
        failed = outcome.error is not None
        given = outcome.outputs.get("answer") if isinstance(outcome.outputs, dict) else None
        event = _stop_event(app, task, parent, TurnStatus.failed if failed else None)
        fired = engine.fire(
            On.subagent_stop,
            replace(event, output=_error_of(outcome) if failed else given, sent_back=sent_back),
            lacks=_NO_ANSWER if failed else frozenset(),
        )
    if fired.stopped or failed:
        return outcome
    if fired.denied is not None:
        if _send_back(app, task, fired.denied.reason, sent_back):
            return replace(outcome, disposition="yield")
        record_hook_reason(
            "subagent_sent_back_cap",
            hook_id=fired.ended.hook if fired.ended is not None else "",
            event=event.event,
            session_id=parent,
        )
    if sent_back:
        app.state.sessions.update(task.owner.session_id, metadata_patch={SENT_BACK_KEY: 0})
    after = fired.event
    assert isinstance(after, SubagentStopEvent)
    changed, added = after.output != given, fired.added()
    if not changed and not added:
        return outcome
    answer = after.output if isinstance(after.output, str) else json.dumps(after.output)
    if added:
        answer = f"{answer}\n\n{HOOK_MARKER}{added}"
    by = [r.title or r.plugin or r.hook for r in fired.records if {"change", "add"} & {*r.applied}]
    return replace(outcome, outputs=_with_answer(outcome.outputs, answer, by, changed=changed))


def stopped(app: Any, task: TaskSnapshot) -> None:
    """Fire ``subagent_stop`` for a subagent that somebody stopped: hooks only look."""

    parent = _parent_of(app, task)
    if not parent:
        return
    with in_conversation(app, parent):
        event = _stop_event(app, task, parent, TurnStatus.stopped)
        engine.fire(On.subagent_stop, event, lacks=_NO_ANSWER)


def _parent_of(app: Any, task: TaskSnapshot) -> str:
    handle = task.owner.parent_handle
    parent = app.state.task_history.task_snapshot(handle) if handle else None
    return parent.owner.session_id if parent is not None else ""


def _stop_event(
    app: Any, task: TaskSnapshot, parent: str, status: TurnStatus | None
) -> SubagentStopEvent:
    session = app.state.sessions.get(task.owner.session_id)
    metadata = getattr(session, "metadata", None) or {}
    agent = getattr(session, "agent", None) or {}
    return SubagentStopEvent(
        session_id=parent,
        cwd=_folder(app, parent),
        subagent=str(metadata.get("spawn_target") or agent.get("id") or ""),
        task=task.description or "",
        task_id=task.handle,
        status=status or TurnStatus.completed,
    )


def _folder(app: Any, session_id: str) -> str:
    session = app.state.sessions.get(session_id)
    return str(getattr(session, "workspace_root", "") or "")


def _error_of(outcome: ConversationOutcome) -> str:
    error = outcome.error or {}
    return str(error.get("message") or error.get("error") or "")


def _send_back(app: Any, task: TaskSnapshot, reason: str, sent_back: int) -> bool:
    """Have the subagent go on with ``reason``; ``False``: it was sent back often enough."""

    from clio_agent.gact.session_input import accept_session_input  # noqa: PLC0415 - app layer
    from clio_agent.hooks.stop_loop import global_cap  # noqa: PLC0415

    if sent_back >= global_cap():
        return False
    sid = task.owner.session_id
    app.state.sessions.update(sid, metadata_patch={SENT_BACK_KEY: sent_back + 1})
    accept_session_input(app, sid, reason, metadata={"stop_loop_redrive": True})
    return True


def _with_answer(outputs: Any, answer: str, by: list[str], *, changed: bool) -> dict[str, Any]:
    """``outputs`` with ``answer`` as what the caller reads, wherever it reads it."""

    names = list(dict.fromkeys(by))
    part = {
        "id": "hook_answer",
        "type": "text",
        "agent_id": "",
        "text": answer,
        "metadata": {"reason": f"changed by {', '.join(names)}"},
    }
    kept = {key: value for key, value in outputs.items() if not changed or key != "reasoning"}
    return {**kept, "answer": answer, "response_parts": [part], CHANGED_KEY: names}


__all__ = ["CHANGED_KEY", "Starting", "finished", "starting", "stopped"]
