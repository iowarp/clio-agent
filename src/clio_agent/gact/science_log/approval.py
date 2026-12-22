"""Asking the person before a check is waived or its criterion changed (CK4, CK5).

The question goes out on the path a workflow's ``approve_edits`` uses for a fork
(:mod:`clio_agent.gact.agent_fork`): a Question task owned by the writing session's
assignment, with Yes and No, which the tool waits on. The answer comes back with who
gave it. In a run with no person the session's question policy answers
(:mod:`clio_agent.gact.unattended`), and the record says that it did.
"""

from __future__ import annotations

import hashlib
from typing import Any

_YES = frozenset({"yes", "true", "approve", "approved", "allow", "y"})
#: ``QuestionDefinition.source`` of a science log decision; the tab reads it to show
#: the question in the study it belongs to.
SOURCE = "science_log"


async def ask_person(
    app: Any, session_id: str, ask: dict[str, Any], invocation: str
) -> dict[str, Any] | None:
    """Post ``ask`` (``{"prompt", "decision", "check", "study"}``) and wait for the answer.

    Returns ``{"approved", "answered_by", "question"}``, or ``None`` when the wait ended
    (Stop) before an answer came.
    """

    from clio_agent.arc.task_types import QuestionDefinition, TaskOwner  # noqa: PLC0415

    history = app.state.task_history
    caller = await history.io.run(app.state.conversations.caller, session_id)
    handle = (
        "task_"
        + hashlib.sha256((session_id + "\0science-approval\0" + invocation).encode()).hexdigest()
    )

    def post() -> None:
        if history.task_snapshot(handle) is not None:
            return
        assignment = history.latest_assignment(session_id)
        if assignment is None:
            raise ValueError("a decision on a check needs the conversation it is asked in")
        definition = QuestionDefinition.model_validate(
            {
                "prompt": ask["prompt"],
                "kind": "choice",
                "options": [{"label": "Yes", "value": "yes"}, {"label": "No", "value": "no"}],
                "allow_freeform": False,
                "source": SOURCE,
                "metadata": {
                    "science_decision": ask["decision"],
                    "science_check": ask["check"],
                    "science_study": ask["study"],
                },
            }
        )
        app.state.questions.create(
            TaskOwner(
                human_id=caller.human_id,
                session_id=session_id,
                assignment_id=assignment.handle,
                parent_handle=assignment.handle,
            ),
            definition,
            invocation_id="science-approval:" + invocation,
            handle=handle,
        )

    await history.io.run(post)
    waited = await app.state.task_operations.wait(caller, handle, "all")
    if waited.get("unfinished"):
        return None

    def collect() -> None:
        # The tool consumed the answer: its notice must not also wake this session.
        with history.serialized():
            for item in history.pending_mail(session_id):
                if item.handle == handle and item.kind in {"question_answer", "task_result"}:
                    history.withdraw_mail(session_id, item.id)

    await history.io.run(collect)
    outcome = (waited.get("outcomes") or [{}])[0]
    reply = outcome.get("result") or {}
    reply = reply if isinstance(reply, dict) else {"answer": str(reply)}
    selected = list(reply.get("selected_options") or [])
    answer = str(reply.get("answer") or (selected or [""])[0]).strip().lower()
    accepted = str(reply.get("action") or "accept") == "accept"
    from clio_agent.gact.unattended import UNATTENDED_KEY  # noqa: PLC0415

    by_policy = bool((reply.get("metadata") or {}).get(UNATTENDED_KEY))
    answered_by = (
        {"kind": "policy", "policy": "unattended"}
        if by_policy
        else {
            "kind": "person",
            "id": str(reply.get("responder_human") or caller.human_id or ""),
        }
    )
    return {
        "approved": accepted and answer in _YES,
        "answered_by": answered_by,
        "question": str(ask["prompt"]),
    }


__all__ = ["SOURCE", "ask_person"]
