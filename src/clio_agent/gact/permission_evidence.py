"""Assignment ownership of live permission waits and durable decision receipts."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from clio_agent.arc.loop_guard import on_server_loop
from clio_agent.arc.task_types import TaskSnapshot
from clio_agent.gact.context import (
    active_app,
    active_assignment_handle,
    active_session_id,
    active_turn_id,
)

logger = logging.getLogger(__name__)


def permission_identity(app: Any, session_id: str) -> dict[str, str]:
    """Capture the admitted assignment now; HTTP resolution has no such context."""
    from clio_agent.gact.code_task_context import active_background_task  # noqa: PLC0415

    sessions = getattr(app.state, "sessions", None)
    session = sessions.get(session_id) if sessions is not None else None
    same_turn = active_app() is app and active_session_id() == session_id
    identity = {
        "assignment_id": active_assignment_handle() if same_turn else "",
        "workspace_id": str(getattr(session, "workspace_id", "") or ""),
    }
    if same_turn and (tid := active_turn_id()):
        identity["turn_id"] = tid
    task = active_background_task()
    if task is not None:  # the question is the background script's, shown as its task's
        identity["task_handle"] = task.handle
        task.questions[0] += 1
    owner_task_id = identity.get("task_handle") or identity.get("assignment_id") or ""
    if owner_task_id:
        identity["task_id"] = owner_task_id
    return identity


def pending_approval_assignments(app: Any) -> dict[str, set[str]]:
    """Group open permission gates by their owning session and assignment.

    Read only parked calls, not historical decisions, standalone cards or a
    background script's own permission. Several calls may hold one assignment.
    """
    waiting: dict[str, set[str]] = {}
    if app is None:
        return waiting
    state = app.state
    for pid in tuple(getattr(state, "permission_events", ())):
        row = state.permissions.get(pid)
        if not row or row.get("status") != "pending" or row.get("task_handle"):
            continue
        sid, handle = row.get("session_id"), row.get("assignment_id")
        if sid and handle:
            waiting.setdefault(sid, set()).add(handle)
    return waiting


def waiting_for_approval(task: TaskSnapshot | None, approvals: dict[str, set[str]]) -> bool:
    """Only a live, executing assignment can be parked by one of its own calls."""
    return (
        task is not None
        and task.kind in {"Session", "Subagent"}
        and task.terminal_at is None
        and not task.cancellation_requested_at
        and task.activity in {"busy", "executing"}
        and task.handle in approvals.get(task.owner.session_id, ())
    )


def emit_permission_resolution(app: Any, row: Mapping[str, Any]) -> None:
    """Record terminal attribution without copying arguments, paths or credentials.

    Failure to record is reported and never changes an authorization decision.
    Missing historical attribution stays missing; current policy is not history.
    """
    from clio_agent.gact.hook_question import choices_of  # noqa: PLC0415 - import cycle
    from clio_agent.gact.off_loop import schedule_off_loop  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    tool = row.get("tool_call")
    tool = tool if isinstance(tool, Mapping) else {}
    policy = row.get("policy")
    policy = policy if isinstance(policy, Mapping) else {}
    reason = str(row.get("reason") or "")
    turn_id = str(row.get("turn_id") or "")
    call_id = str(tool.get("call_id") or row.get("call_id") or "")
    # The answers a behavior offered; its question is in its own record (``hook.invoked``).
    choices = [{"hook": q["hook"], "choice": q["choice"]} for q in choices_of(row)]
    choices += [{"hook": hook, "choice": ""} for hook in row.get("answers_hooks") or ()]
    payload = {
        "permission_id": str(row.get("id") or ""),
        "assignment_id": str(row.get("assignment_id") or ""),
        "workspace_id": str(row.get("workspace_id") or ""),
        "tool_name": str(tool.get("tool_name") or ""),
        **({"call_id": call_id} if call_id else {}),
        "kind": str(row.get("kind") or "tool"),
        "action": str(row.get("action") or ""),
        "decision_status": str(row.get("status") or ""),
        "grantor": str(row.get("grantor") or "system"),
        "resolved_at": str(row.get("resolved_at") or ""),
        "reason": reason if re.fullmatch(r"[a-z][a-z0-9_]*", reason) else "",
        "policy_refresh_source": str(row.get("policy_refresh_source") or ""),
        "policy_scope": str(
            policy.get("scope")
            or ("policy_refresh" if row.get("policy_refresh_source") else "invocation")
        ),
        "policy_scope_id": str(policy.get("scope_id") or ""),
        "resource_restricted": bool(policy.get("path_pattern") or policy.get("host_pattern")),
        **({"choices": choices} if choices else {}),
    }
    subject: dict[str, Any] = {
        "permission_id": payload["permission_id"],
        "action": payload["action"],
    }
    if call_id:
        subject["call_id"] = call_id

    def record() -> None:
        try:
            _emit_semantic_event(
                app,
                str(row.get("session_id") or ""),
                "permission.resolved",
                turn_id=turn_id,
                status="completed",
                summary=f"Permission {payload['permission_id']} resolved: {payload['action']}.",
                actor={"role": payload["grantor"]},
                subject=subject,
                payload=payload,
            )
        except Exception:  # noqa: BLE001 - recording cannot alter the decision
            logger.exception(
                "permission receipt unavailable reason=permission_receipt_unrecorded "
                "permission_id=%s",
                payload["permission_id"],
            )

    if on_server_loop():
        # A route resolving on the server loop must not wait on the store write (#1334).
        schedule_off_loop(record, label="permission.resolved")
    else:
        record()


def permission_receipts(app: Any, session_id: str, root_handle: str) -> dict[str, Any]:
    """Read this assignment's permission history from ARC, not the bounded ledger.

    Only confirmed descendants and their original human are admitted. Permission
    events from unrelated assignments in a reused session remain excluded. No
    raw request input or policy patterns leave this boundary. Receipts describe
    past decisions; they cannot authorize a call or prove present permission.
    """
    history = app.state.task_history
    root = history.task_snapshot(root_handle)
    if root is None or root.owner.session_id != session_id:
        raise ValueError("Permission evidence requires the flow's own confirmed assignment")
    handles = history.descendant_handles(root_handle)
    owners = {}
    for handle in handles:
        task = history.task_snapshot(handle)
        if task is not None and task.owner.human_id == root.owner.human_id:
            owners[handle] = task.owner.session_id
    observer = getattr(history.arc, "_live", None)
    iterator = getattr(observer, "iter_session_event_segments", None)
    session = app.state.sessions.get(session_id)
    scope = {
        "assignment_id": root_handle,
        "session_id": session_id,
        "workspace_id": str(getattr(session, "workspace_id", "") or ""),
    }
    if not callable(iterator):
        return {
            "status": "unavailable",
            "reason": "durable_permission_events_unavailable",
            "receipts": [],
            "scope": scope,
        }
    receipts = []
    fields = (
        "permission_id",
        "assignment_id",
        "workspace_id",
        "tool_name",
        "kind",
        "action",
        "decision_status",
        "grantor",
        "resolved_at",
        "reason",
        "policy_refresh_source",
        "policy_scope",
        "policy_scope_id",
        "resource_restricted",
    )
    for sid in sorted(set(owners.values())):
        for segment in iterator(sid):
            event = segment.content
            if event.get("event_type") != "permission.resolved":
                continue
            payload = event.get("payload") or {}
            assignment = payload.get("assignment_id")
            if assignment not in owners or owners[assignment] != sid:
                continue
            if not payload.get("permission_id") or not payload.get("resolved_at"):
                continue
            receipt = {key: payload.get(key) for key in fields}
            receipt["session_id"] = sid
            receipt["receipt_id"] = (
                "permission_"
                + hashlib.sha256(
                    json.dumps(receipt, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
            )
            receipts.append(receipt)
    receipts.sort(key=lambda row: (row["resolved_at"], row["receipt_id"]))
    return {
        "status": "available",
        "coverage": "decisions_with_confirmed_assignment_identity",
        "absence_proves_no_decision": False,
        "receipts": receipts,
        "scope": scope,
    }
