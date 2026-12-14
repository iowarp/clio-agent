"""A task's own status line, offered to the agent while the task runs.

Two paths carry it, both verbatim (an MCP server's ``status_message``, a native task's
progress): the turn-start digest of the session's open tasks (working state source
``open_tasks``), and the progress wake an ``observe_tasks`` subscription opts into with
``progress_every_s``. CLIO judges nothing in the line; the agent reads it. A change in an
observed external job wakes its owner separately, on typed fields (gact/task_changes.py).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from clio_agent.arc.task_types import MailItem, TaskSnapshot
from clio_agent.gact.native_work import now

__all__ = ["OPEN_TASKS_SOURCE", "open_tasks_injection", "publish_task_progress"]

logger = logging.getLogger(__name__)

#: Working-state source of the digest, and its reminder ``clio.reminder.open_tasks``.
OPEN_TASKS_SOURCE = "open_tasks"


def open_tasks_injection(app: Any, session_id: str) -> str:
    """One line per task the session started that has not finished, with its status line.

    The session's own assignment is left out: it is the turn itself.
    """
    history = getattr(getattr(app, "state", None), "task_history", None)
    if history is None or not session_id:
        return ""
    tasks = [
        task
        for handle in history.task_handles(session_id=session_id, active_only=True)
        if (task := history.task_snapshot(handle)) is not None
        and task.terminal_at is None
        and task.kind != "Session"
    ]
    if not tasks:
        return ""
    from clio_agent.gact.relay_run_views import view_evidence, view_evidence_line  # noqa: PLC0415

    rows = []
    for task in sorted(tasks, key=lambda task: (task.created_at, task.handle)):
        status = task.status
        msg = task.progress.message or ""
        if status == "input_required" and task.kind == "MCP" and task.details is not None:
            # If every recorded input request already has a confirmed answer, do not
            # keep advertising the task as waiting for the person to answer.
            details = history.read_content(task.details)
            if isinstance(details, dict):
                reqs = details.get("requests") or {}
                answers = details.get("answers") or {}
                if reqs and all(k in answers for k in reqs):
                    status = "running"
                    if "waiting for the person" in msg.lower():
                        msg = "answer submitted; resuming"
        ev_line = view_evidence_line(app, task.handle)
        if ev_line:
            msg = f"{msg} | {ev_line}" if msg else ev_line
        row: dict[str, Any] = {
            "kind": task.kind,
            "handle": task.handle,
            "label": task.label,
            "status": status,
            "message": msg,
        }
        ev = view_evidence(app, task.handle)
        if ev:
            row["views"] = ev
        rows.append(row)
    from clio_agent import injections  # noqa: PLC0415

    return (
        injections.render(OPEN_TASKS_SOURCE, {"tasks": rows}, app=app, session_id=session_id) or ""
    )


def publish_task_progress(history: Any, current: TaskSnapshot) -> None:
    """Mail a changed status line to each subscriber that asked for progress wakes.

    At most one mail per subscriber per ``progress_every_s`` window, and none while an
    earlier one is still unread: the turn it wakes reads every open task's latest line in
    the digest. A finished task's result notice carries its outcome, so none is sent then.
    """
    if current.terminal_at is not None or not current.progress.message:
        return
    try:
        _publish(history, current)
    except Exception:  # noqa: BLE001 - a wake is advisory; the observation stays recorded
        logger.exception("Task progress mail failed handle=%s", current.handle)


def _publish(history: Any, current: TaskSnapshot) -> None:
    from clio_agent.gact.task_access import TaskAccess  # noqa: PLC0415 - import cycle
    from clio_agent.gact.task_publication import subscription_caller  # noqa: PLC0415

    with history.serialized():
        for subscription in history.subscriptions(current.handle):
            every = subscription.progress_every_s
            caller = subscription_caller(history, subscription)
            if (
                not subscription.enabled
                or not every
                or caller is None
                or not {"read", "observe"} <= TaskAccess(history, caller).rights(current)
            ):
                continue
            recipient = subscription.recipient_session
            identity = (
                f"progress:{current.handle}:subscriber:{recipient}:"
                f"{subscription.generation}:{every:g}:{int(time.time() // every)}"
            )
            if history.mail_item(recipient, identity) is not None or any(
                item.kind == "task_progress" and item.handle == current.handle
                for item in history.pending_mail(recipient)
            ):
                continue
            from clio_agent.gact.relay_run_views import view_evidence_line  # noqa: PLC0415

            ev_line = view_evidence_line(history, current.handle)
            body = current.progress.message
            if ev_line:
                body = f"{body}\n{ev_line}" if body else ev_line
            content = history.write_content(current.owner.session_id, body)
            history.record_mail(
                MailItem(
                    id=identity,
                    recipient_session=recipient,
                    kind="task_progress",
                    content=content,
                    created_at=now(),
                    handle=current.handle,
                )
            )
