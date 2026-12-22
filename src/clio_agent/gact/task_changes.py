"""Wake the owner of an observed external task when the job changes, not when it ticks.

When CLIO starts observing an external MCP task, and again when it reattaches one
after a restart, it subscribes the owning conversation to it (:func:`watch_changes`).
Each later observation is compared with the one before it on typed fields only
(:func:`changes`): the relay job card's phase, outcome and component states
(``_meta["io.iowarp.clio-relay/job"]``), a checkpoint the job wrote (the card's
``checkpoint``: a higher count, or the newest one written again), the job's own
health turning (the card's ``health.state``: ``ok``, ``unobserved``, ``failing``),
and the task's connection recovering after it became uncertain. A change mails one ``task_change`` notice to each enabled
subscriber with read and observe rights (:func:`publish_task_change`). The status
line, counters, timestamps and the card's revision are recorded but wake nobody.
Ends, questions and lost contact already wake through ``task_result``,
``question_answer`` and ``attention``.
"""

from __future__ import annotations

import logging
from typing import Any

from clio_agent.arc.task_types import MailItem, TaskSnapshot, TaskSubscription
from clio_agent.gact.native_work import now
from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

__all__ = ["changes", "publish_task_change", "watch_changes"]

logger = logging.getLogger(__name__)

_LIVE = {"running", "input_required"}


def _card(task: TaskSnapshot) -> dict[str, Any] | None:
    card = (task.metadata or {}).get(RELAY_JOB_META)
    return card if isinstance(card, dict) else None


def _components(card: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = card.get("components")
    return {
        str(item["id"]): item
        for item in (found if isinstance(found, list) else ())
        if isinstance(item, dict) and item.get("id") is not None
    }


def changes(previous: TaskSnapshot | None, current: TaskSnapshot) -> list[dict[str, Any]]:
    """The typed changes from ``previous`` to ``current`` that should wake the owner.

    Empty for the first observation, a finished task (its result wakes), and anything
    that is only routine progress.
    """
    if (
        previous is None
        or current.kind != "MCP"
        or current.terminal_at is not None
        or current.status not in _LIVE
    ):
        return []
    found: list[dict[str, Any]] = []
    if previous.status == "task_state_uncertain":
        found.append({"field": "health", "from": "uncertain", "to": "reachable"})
    before, after = _card(previous), _card(current)
    if before is None or after is None:
        return found
    for field in ("phase", "outcome"):
        if after.get(field) != before.get(field):
            found.append({"field": field, "from": before.get(field), "to": after.get(field)})
    old = _components(before)
    for key, item in _components(after).items():
        was = old.get(key)
        if was is None or was.get("state") == item.get("state"):
            continue
        change = {
            "field": "component",
            "component": key,
            "label": item.get("label") or key,
            "from": was.get("state"),
            "to": item.get("state"),
        }
        if item.get("reason"):
            change["reason"] = item["reason"]
        found.append(change)
    found.extend(_checkpoint_change(before, after))
    found.extend(_health_change(before, after))
    found.extend(_view_changes(before, after))
    return found


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _checkpoint_change(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """A checkpoint written since the last observation: a higher count, or the newest
    one written again (its revision or write time moved)."""
    old, new = _dict(before.get("checkpoint")), _dict(after.get("checkpoint"))
    if not new:
        return []
    latest, was = _dict(new.get("latest")), _dict(old.get("latest"))
    count, had = new.get("count") or 0, old.get("count") or 0
    rewritten = (latest.get("revision"), latest.get("written_at"), latest.get("path")) != (
        was.get("revision"),
        was.get("written_at"),
        was.get("path"),
    )
    if count <= had and not rewritten:
        return []
    return [
        {
            "field": "checkpoint",
            "from": had,
            "to": count,
            "name": latest.get("name"),
            "path": latest.get("path"),
            "written_at": latest.get("written_at"),
        }
    ]


def _health_change(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """The job's own health turning, from the card's typed ``health.state``."""
    old, new = _dict(before.get("health")), _dict(after.get("health"))
    if not new or not old or new.get("state") == old.get("state"):
        return []
    change = {"field": "job_health", "from": old.get("state"), "to": new.get("state")}
    if new.get("reason"):
        change["reason"] = new["reason"]
    if new.get("message"):
        change["message"] = new["message"]
    return [change]


def _view_snapshot_map(card: dict[str, Any]) -> dict[str, tuple[int | None, str | None, str]]:
    """Map each declared view output on ``card`` to ``(frame_count, mtime, path)``."""
    from clio_agent.gact.relay_run_view_evidence import (  # noqa: PLC0415
        _card_view_outputs,
        _extract_view_descriptor,
        _output_frame_signals,
    )

    outputs = _card_view_outputs(card)
    if not outputs:
        return {}
    found: dict[str, tuple[int | None, str | None, str]] = {}
    for item in outputs:
        desc = _extract_view_descriptor(item)
        if desc is None:
            continue
        name = str(item.get("name") or item.get("path") or "view").strip()
        count, mtime = _output_frame_signals(item, desc)
        found[name] = (count, mtime, str(desc.get("path") or item.get("path") or ""))
    return found


def _view_changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Typed view-frame advances carried on the relay job card (``views`` / ``outputs``)."""
    old = _view_snapshot_map(before)
    new = _view_snapshot_map(after)
    if not new:
        return []
    found: list[dict[str, Any]] = []
    for name, (count, mtime, path) in new.items():
        prev_count, prev_mtime, _ = old.get(name, (0, None, ""))
        had = prev_count or 0
        if count is not None and count > had:
            found.append(
                {
                    "field": "view_frame",
                    "view": name,
                    "from": had,
                    "to": count,
                    "path": path,
                }
            )
        elif count is None and mtime is not None and prev_mtime is not None and mtime != prev_mtime:
            found.append(
                {
                    "field": "view_frame",
                    "view": name,
                    "from": prev_mtime,
                    "to": mtime,
                    "path": path,
                }
            )
    return found


def _sentence(change: dict[str, Any]) -> str:
    if change["field"] == "health":
        return "contact with the task's server recovered"
    if change["field"] == "checkpoint":
        where = change.get("name") or change.get("path") or "a checkpoint"
        return f"checkpoint written: {where} at {change.get('written_at')} ({change['to']} so far)"
    if change["field"] == "job_health":
        text = f"job health {change.get('from')} -> {change.get('to')}"
        return f"{text} ({change['message']})" if change.get("message") else text
    if change["field"] == "view_frame":
        view = change.get("view") or "view"
        to_val = change.get("to")
        if isinstance(to_val, int):
            if to_val == 1 and (change.get("from") or 0) == 0:
                return f"view {view}: first frame written"
            return f"view {view}: {to_val} frames written"
        return f"view {view}: frame updated ({to_val})"
    name = change.get("label") if change["field"] == "component" else change["field"]
    text = f"{name} {change.get('from')} -> {change.get('to')}"
    return f"{text} ({change['reason']})" if change.get("reason") else text


def watch_changes(history: Any, task: TaskSnapshot | str) -> None:
    """Subscribe the task's owner to its change wakes, once.

    An existing record for the owner is kept as it is: a disabled one is the agent's
    own ``observe_tasks(notify=False)``. Advisory: a failure is logged, not raised.
    """
    from clio_agent.gact.task_publication import task_owner_recipient  # noqa: PLC0415

    handle = task if isinstance(task, str) else task.handle
    try:
        with history.serialized():
            current = history.task_snapshot(handle)
            if current is None or current.terminal_at is not None:
                return
            recipient = task_owner_recipient(history, current)
            if recipient is None or any(
                subscription.recipient_session == recipient
                for subscription in history.subscriptions(handle)
            ):
                return
            history.record_subscription(
                TaskSubscription(
                    handle=handle,
                    recipient_session=recipient,
                    recipient_human=current.owner.human_id,
                    enabled=True,
                    updated_at=now(),
                )
            )
    except Exception:  # noqa: BLE001 - the task stays observed; only its change wakes are lost
        logger.exception("Task change subscription failed handle=%s", handle)


def publish_task_change(history: Any, previous: TaskSnapshot, current: TaskSnapshot) -> None:
    """Mail one ``task_change`` notice per subscriber for this observation's changes."""
    found = changes(previous, current)
    if not found:
        return
    try:
        _publish(history, current, found)
    except Exception:  # noqa: BLE001 - a wake is advisory; the observation stays recorded
        logger.exception("Task change mail failed handle=%s", current.handle)


def _publish(history: Any, current: TaskSnapshot, found: list[dict[str, Any]]) -> None:
    from clio_agent.gact.task_access import TaskAccess  # noqa: PLC0415 - import cycle
    from clio_agent.gact.task_publication import subscription_caller  # noqa: PLC0415

    with history.serialized():
        content = None
        for subscription in history.subscriptions(current.handle):
            caller = subscription_caller(history, subscription)
            if (
                not subscription.enabled
                or caller is None
                or not {"read", "observe"} <= TaskAccess(history, caller).rights(current)
            ):
                continue
            recipient = subscription.recipient_session
            identity = (
                f"change:{current.handle}:{current.updated_at}:subscriber:{recipient}:"
                f"{subscription.generation}"
            )
            if history.mail_item(recipient, identity) is not None or any(
                item.kind == "task_change" and item.handle == current.handle
                for item in history.pending_mail(recipient)
            ):
                continue
            if content is None:
                from clio_agent.gact.relay_run_views import (  # noqa: PLC0415
                    view_evidence,
                    view_evidence_line,
                )

                ev = view_evidence(history, current.handle)
                ev_line = view_evidence_line(history, current.handle)
                details = current.progress.message or ""
                if ev_line:
                    details = f"{details}\n{ev_line}" if details else ev_line
                payload: dict[str, Any] = {
                    "handle": current.handle,
                    "status": current.status,
                    "message": "Task changed: " + "; ".join(map(_sentence, found)) + ".",
                    "changes": found,
                    "details": details,
                }
                if ev:
                    payload["views"] = ev
                content = history.write_content(current.owner.session_id, payload)
            history.record_mail(
                MailItem(
                    id=identity,
                    recipient_session=recipient,
                    kind="task_change",
                    content=content,
                    created_at=current.updated_at,
                    handle=current.handle,
                )
            )
