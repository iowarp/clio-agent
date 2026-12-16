"""Policy matching for tool calls and the guard on direct destructive route actions.

Moved verbatim from :mod:`clio_agent.gact.permission_gate`, which re-exports every name
here, so callers that import them from there keep working.

* :func:`_policy_action_for_tool` / :func:`_policy_detail_for_tool` match the active
  permission policies (thin shims over
  :func:`~clio_agent.gact.runtime.grant_resolver.resolve`).
* :func:`_direct_permission_denied` / :func:`_guard_direct_destructive_action` apply
  policy and audit semantics to explicit direct (route-initiated) destructive actions.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio_agent.gact.permission_delivery import (
    record_resolved_permission as _record_resolved_permission,
)
from clio_agent.gact.planning import active_playbook_allowed_tools
from clio_agent.gact.runtime.grant_resolver import resolve, resolve_detail
from clio_agent.gact.runtime.permission_actions import POLICY_ALLOWING
from clio_agent.gact.runtime.permission_policies import _permission_path_from_args
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from fastapi import FastAPI


def _policy_action_for_tool(
    app: "FastAPI",
    *,
    session_id: str,
    session: Any | None,
    tool_name: str,
    args: Mapping[str, Any],
    mode: str = "",
) -> str:
    """Return the winning permission policy action for a tool call.

    A thin shim over :func:`~clio_agent.gact.runtime.grant_resolver.resolve`
    (``kind="tool"``): it resolves the call's target path + workspace from the
    session and hands the active policy list to the one matcher. The
    ``/v1/policies`` endpoint is user-facing configuration, so storing policies
    without enforcing them is a silent safety bypass; matching stays small and
    predictable (scope, tool glob, optional path glob, then the raw action).
    Kept as a named shim because ``file_change_revert`` binds it.

    ``mode`` (P1.1 #1063) is the session's mode: passing it makes ``resolve``
    consult the built-in plan-mode ACL (deny every non-read tool in
    plan/architect; the sole ``<plans>/*.md`` write carve-out in plan), so the
    plan/architect read-only lock is now this ONE data-driven path — no longer a
    predicate copy-pasted here + in ``enrichment`` + ``proposal_effects``. The
    three former lock sites pass ``mode``; direct route actions
    (:func:`_guard_direct_destructive_action`) leave it empty, unchanged.
    """

    path = _permission_path_from_args(args)
    workspace_id = getattr(session, "workspace_id", "") if session is not None else ""
    return resolve(
        "tool",
        tool_name,
        policies=getattr(app.state, "permission_policies", []),
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode=mode,
        playbook_allowed=active_playbook_allowed_tools(session),
    )


def _policy_detail_for_tool(
    app: "FastAPI",
    *,
    session_id: str,
    session: Any | None,
    tool_name: str,
    args: Mapping[str, Any],
    mode: str = "",
) -> tuple[str, str]:
    """Return ``(action, deny_message)`` for a tool call (P1.2 #1064).

    The detail-returning companion to :func:`_policy_action_for_tool`: it resolves the
    call through the SAME one matcher (:func:`~clio_agent.gact.runtime.grant_resolver.resolve_detail`)
    but also carries the plan-mode deny message. ``deny_message`` is non-empty ONLY when
    the winning deny is authored by the built-in plan_acl mode-lock, so the interactive
    gate can raise the mode-aware text (states the restriction, points at the plan file,
    says what IS allowed) while the ``policy_deny`` audit reason is unchanged.
    """

    path = _permission_path_from_args(args)
    workspace_id = getattr(session, "workspace_id", "") if session is not None else ""
    return resolve_detail(
        "tool",
        tool_name,
        policies=getattr(app.state, "permission_policies", []),
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode=mode,
        playbook_allowed=active_playbook_allowed_tools(session),
    )


def _direct_permission_denied(
    *,
    tool_name: str,
    args: Mapping[str, Any],
    summary: str,
) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="permission_error",
                message=f"{summary} blocked by permission policy",
                details={
                    "tool_name": tool_name,
                    "input": dict(args),
                    "reason": "policy_deny",
                    "recovery_actions": ["change_policy", "retry", "exit"],
                },
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def _guard_direct_destructive_action(
    app: "FastAPI",
    *,
    session_id: str = "",
    workspace_id: str = "",
    tool_name: str,
    args: Mapping[str, Any],
    summary: str,
    reason: str,
) -> None:
    """Apply permission policy/audit semantics to direct GACT DELETE actions.

    These routes are already explicit user actions, so there is no extra
    interactive prompt. Policies can still deny before mutation, and all
    allowed direct destructive actions land in `/v1/permissions` as resolved
    audit rows.
    """

    session = app.state.sessions.get(session_id) if session_id else None
    if session is None and workspace_id:
        session = SimpleNamespace(workspace_id=workspace_id)
    policy_action = _policy_action_for_tool(
        app,
        session_id=session_id,
        session=session,
        tool_name=tool_name,
        args=args,
    )
    if policy_action == "deny":
        _record_resolved_permission(
            app,
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            status="auto_denied",
            action="deny",
            summary=f"{summary} blocked by permission policy",
            reason="policy_deny",
        )
        raise _direct_permission_denied(tool_name=tool_name, args=args, summary=summary)
    _record_resolved_permission(
        app,
        session_id=session_id,
        tool_name=tool_name,
        args=args,
        status="auto_approved",
        action="allow",
        summary=summary,
        reason="policy_allow" if policy_action in POLICY_ALLOWING else reason,
    )
