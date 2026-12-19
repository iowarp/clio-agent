"""An open plan at turn end: the reminder that it is still open, and its wait on running work.

A plan the person approved (``approved``) or the agent wrote to carry out (``active``) ends
in one of two ways, both through ``plan_update``: ``done``, with evidence for each acceptance
checklist item (:mod:`clio_agent.gact.plan_checklist`), or ``abandoned``, when the work
changed course from the plan. When a turn ends with the plan still open, CLIO says so to the
agent, the way a Stop hook's "not done" does, so it goes on (:func:`dispatch_plan_reminder`).

No reminder is sent when the turn ends on something else that already continues or waits:

- a question to the person (an open ``ask_user`` question or a pending permission);
- input already queued (it starts the next turn; the rule applies at that turn's end);
- an active goal (its judge already decides whether to continue, against the checklist);
- the person's Stop, an error, or plan mode;
- **wait**: the agent linked the plan to running work with ``plan_update(waiting_on=...)``.
  Only an async task CLIO holds, still running, whose outcome is mailed to this
  conversation can be linked (:func:`check_wait`): a background command, a child agent, a
  relay or MCP operation, a flow step. Its outcome wakes the agent as it always does; the
  ended task leaves the wait, and the rule applies again at the end of that turn.

The reminder is bounded without a time limit: a turn that the reminder itself started and
that ended with the plan unchanged gets one more reminder, then none until the plan changes
or the person's next turn ends (traced ``plan_reminder_unanswered``). The wait and the
reminder's own state live on ``session.metadata`` (no new store). CLIO never reads the
agent's prose here: the facts are the plan's status, its checklist evidence and task states.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from clio_agent.gact.session_plan import PlanError, plan_state

__all__ = [
    "REMINDER_KEY",
    "WAIT_KEY",
    "check_wait",
    "dispatch_plan_reminder",
    "running_waits",
    "store_wait",
]

#: ``session.metadata`` key: the running tasks the open plan waits on,
#: ``[{"handle", "kind", "label"}]``.
WAIT_KEY = "plan_waiting_on"
#: ``session.metadata`` key: ``{"fingerprint", "mail_id", "unchanged", "count"}`` of the
#: last reminder, so a reminder that changed nothing is not repeated without end.
REMINDER_KEY = "plan_reminder"
#: Plan statuses the reminder applies to: the plan is being carried out.
_OPEN = frozenset({"approved", "active"})
#: A reminder-started turn that ends with the plan unchanged this many times gets no more.
_UNCHANGED_LIMIT = 2


def _handles(value: Any) -> list[str]:
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:  # format-only repair: a handle list a provider sent as its JSON text
            value = json.loads(value)
        except ValueError:
            pass
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or any(
        not isinstance(item, str) or not item.strip() for item in values
    ):
        raise PlanError(
            "waiting_on is a task handle or a list of task handles ([] ends the wait).",
            "plan_wait_invalid",
        )
    return list(dict.fromkeys(item.strip() for item in values))


def _wakes(history: Any, task: Any, session_id: str) -> bool:
    """Whether the task's outcome is mailed to this conversation when it ends."""
    from clio_agent.gact.task_publication import task_owner_recipient  # noqa: PLC0415

    if task_owner_recipient(history, task) == session_id:
        return True
    return any(
        sub.enabled and sub.recipient_session == session_id
        for sub in history.subscriptions(task.handle)
    )


def check_wait(app: Any, session_id: str, value: Any) -> list[dict[str, str]]:
    """The rows a wait on these task handles links, or a refusal stating the fact.

    Each handle must name an async task this conversation can observe, still running, whose
    outcome is mailed to this conversation when it ends. ``[]`` is a valid (empty) wait.
    """
    from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied  # noqa: PLC0415

    handles = _handles(value)
    history = app.state.task_history
    access = TaskAccess(history, app.state.conversations.caller(session_id))
    rows: list[dict[str, str]] = []
    for handle in handles:
        try:
            task = access.require(handle, "observe")
        except TaskAccessDenied:
            raise PlanError(
                f"There is no task {handle} this conversation can observe; a wait links a "
                "running task by the handle CLIO gave for it.",
                "plan_wait_unknown_task",
            ) from None
        name = f"{task.label or task.kind} ({task.handle})"
        if task.kind == "Question":
            raise PlanError(
                f"{name} is a question to the person, not running work. A turn that ends on "
                "a question gets no plan reminder; no wait is needed.",
                "plan_wait_question",
            )
        if task.terminal_at is not None:
            raise PlanError(
                f"{name} has already ended ({task.status}); there is nothing to wait for. Its "
                "outcome is the conversation's to read.",
                "plan_wait_task_ended",
            )
        if not _wakes(history, task, session_id):
            raise PlanError(
                f"{name} reports its outcome to another conversation, so its end would not "
                "wake this one; it cannot hold this plan's wait.",
                "plan_wait_not_woken",
            )
        rows.append({"handle": task.handle, "kind": task.kind, "label": task.label or ""})
    return rows


def store_wait(app: Any, session_id: str, rows: list[dict[str, str]]) -> None:
    """Record what the plan waits on (``[]``: nothing, as when it closes)."""
    app.state.sessions.update(session_id, metadata_patch={WAIT_KEY: rows})


def running_waits(app: Any, session: Any) -> list[dict[str, str]]:
    """The linked tasks still running, each with its live status (ended ones are left out)."""
    stored = (getattr(session, "metadata", None) or {}).get(WAIT_KEY)
    if not isinstance(stored, list) or not stored:
        return []
    history = app.state.task_history
    rows = []
    for row in stored:
        task = (
            history.task_snapshot(str(row.get("handle") or "")) if isinstance(row, dict) else None
        )
        if task is not None and task.terminal_at is None:
            rows.append({**row, "status": task.status})
    return rows


def _fingerprint(state: dict[str, Any], evidence: dict[str, str]) -> str:
    raw = json.dumps([state["status"], state["text"].strip(), sorted(evidence.items())])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _reminder_text(
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    again: bool,
    open_checks: list[dict[str, Any]] | None = None,
) -> str:
    from clio_agent.gact import plan_checklist as checklist  # noqa: PLC0415

    missing = checklist.unanswered_items(rows)
    head = f"The turn ended with the plan still open ({state['status']}, {state['path']})."
    if again:
        head += " This is the second reminder; the plan has not changed since the first."
    if not rows:
        items = " It has no acceptance checklist."
    elif missing:
        listed = checklist.missing_lines(rows)
        items = (
            f" {len(missing)} of {len(rows)} acceptance checklist item"
            f"{'s have' if len(missing) != 1 else ' has'} no evidence yet:\n{listed}\n"
        )
    else:
        items = f" All {len(rows)} acceptance checklist items have evidence."
    if open_checks:
        from clio_agent.gact import plan_checks  # noqa: PLC0415

        items += (
            f"\nThis conversation is in a study, and {len(open_checks)} of its checks "
            f"{'are' if len(open_checks) != 1 else 'is'} still open (no outcome, or a target "
            "with no passing run), which keeps the plan open:\n"
            f"{plan_checks.open_study_checks_text(open_checks)}"
        )
    return (
        f"{head}{items}\n"
        "A plan ends in one of two ways, with plan_update: status done, with evidence for "
        'every checklist item (evidence=[{"item": <number>, "evidence": "..."}]); or status '
        "abandoned, when the work changed course from the plan (findings changed the "
        "question, or the person told you to stop or set a different goal; a no to one "
        "request is not that), recording what was reached and why the plan "
        "no longer holds. Abandoning is not a way out of unfinished items.\n"
        "Until then: keep working on the open items; ask the person about a real blocker "
        "with ask_user; or, when running work must finish first (a background command, a "
        "child agent, a relay operation, a flow), link it with "
        'plan_update(waiting_on=["<task handle>"]) and end the turn: its outcome wakes this '
        "conversation."
    )


def _skip(session_id: str, reason: str) -> None:
    from clio_agent.runtime import trace  # noqa: PLC0415

    trace.event("PLAN", "plan_reminder_skipped reason=%s session=%s", reason, session_id)


def _latest_human_origin(messages: list[Any]) -> str:
    """Latest timestamp of a human user message or answered question/approval."""
    latest = ""
    for message in messages:
        role = str(getattr(message, "role", "") or "")
        created = str(getattr(message, "created_at", "") or "")
        if role == "user":
            if created > latest:
                latest = created
            continue
        if role == "assistant":
            for part in getattr(message, "parts", None) or ():
                if getattr(part, "type", "") != "injection":
                    continue
                text = str(getattr(part, "text", "") or "")
                if text.startswith(("[CLIO; question_answer;", "[CLIO; approval;")):
                    if created > latest:
                        latest = created
                    break
    return latest


def _waits_on_person(app: Any, session_id: str) -> bool:
    history = app.state.task_history
    if history.task_handles(kind="Question", session_id=session_id, active_only=True):
        return True
    return any(
        str(row.get("session_id") or "") == session_id and row.get("status") == "pending"
        for row in list(app.state.permissions.values())
        if isinstance(row, dict)
    )


def dispatch_plan_reminder(app: Any, session_id: str, turn_id: str, *, failed: bool) -> bool:
    """At turn end, remind the agent of its open plan when nothing else continues or waits.

    Runs off the loop, inside the turn coroutine, so the reminder is queued before the
    turn runner drains the next input. Returns whether a reminder was queued.
    """
    from clio_agent.gact import plan_checklist as checklist  # noqa: PLC0415
    from clio_agent.gact.session_input import (  # noqa: PLC0415
        accept_session_input,
        stopped_by_person,
    )

    session = app.state.sessions.get(session_id)
    if session is None:
        return False
    metadata = session.metadata or {}
    state = plan_state(session)
    if not state["exists"] or state["status"] not in _OPEN:
        return False
    if failed or str(getattr(session, "mode", "") or "") == "plan":
        _skip(session_id, "turn_failed" if failed else "plan_mode")
        return False
    history = app.state.task_history
    if stopped_by_person(history.latest_assignment(session_id)):
        _skip(session_id, "stopped_by_person")
        return False
    goal = metadata.get("goal")
    if isinstance(goal, dict) and goal.get("active") and not goal.get("cleared"):
        _skip(session_id, "goal_active")
        return False
    if any(item.admission is None for item in history.pending_mail(session_id)):
        _skip(session_id, "input_queued")
        return False
    if _waits_on_person(app, session_id):
        _skip(session_id, "waiting_on_person")
        return False
    stored = metadata.get(WAIT_KEY)
    waits = running_waits(app, session)
    if isinstance(stored, list) and len(waits) != len(stored):
        app.state.sessions.update(
            session_id,
            metadata_patch={
                WAIT_KEY: [{k: v for k, v in w.items() if k != "status"} for w in waits]
            },
        )
    if waits:
        _skip(session_id, "waiting_on_task")
        return False
    from clio_agent.gact import plan_checks  # noqa: PLC0415

    items = checklist.checklist_items(state["text"])
    rows = checklist.rows_with(
        items, checklist.evidence_of(session), plan_checks.bound_items(app, session_id, items)
    )
    open_checks = plan_checks.open_study_checks(app, session_id)
    fingerprint = _fingerprint(
        state,
        {
            **checklist.evidence_of(session),
            **{f"check:{row['item']}": row["evidence"] for row in rows if row.get("check")},
            **{f"open:{row['id']}": row["missing"] for row in open_checks},
        },
    )
    session_messages = (
        list(app.state.messages.get(session_id, []))
        if hasattr(getattr(app.state, "messages", None), "get")
        else []
    )
    origin = _latest_human_origin(session_messages)
    stored_reminder = metadata.get(REMINDER_KEY)
    prior: dict[str, Any] = stored_reminder if isinstance(stored_reminder, dict) else {}
    previous = history.mail_item(session_id, str(prior.get("mail_id") or "")) if prior else None
    started_by_reminder = bool(
        previous is not None
        and previous.admission is not None
        and previous.admission.turn_id == turn_id
    )
    same_origin = bool(prior and "origin" in prior and prior.get("origin") == origin)
    continuing = started_by_reminder or same_origin
    unchanged = (
        int(prior.get("unchanged") or 0) + 1
        if continuing and prior.get("fingerprint") == fingerprint
        else 0
    )
    count = int(prior.get("count") or 0) + 1 if continuing else 1
    if unchanged >= _UNCHANGED_LIMIT:
        app.state.sessions.update(
            session_id,
            metadata_patch={
                REMINDER_KEY: {**prior, "origin": origin, "unchanged": unchanged, "mail_id": ""}
            },
        )
        _skip(session_id, "plan_reminder_unanswered")
        return False
    mail_id = f"plan_reminder:{session_id}:{turn_id}"
    app.state.sessions.update(
        session_id,
        metadata_patch={
            REMINDER_KEY: {
                "fingerprint": fingerprint,
                "mail_id": mail_id,
                "origin": origin,
                "unchanged": unchanged,
                "count": count,
            }
        },
    )
    accept_session_input(
        app,
        session_id,
        _reminder_text(state, rows, unchanged > 0, open_checks),
        metadata={"stop_loop_redrive": True, "plan_reminder": count},
        steer_message_id=mail_id,
        source="hook",
    )
    return True
