"""Bridge external-agent permission requests to CLIO's shared PermissionGate.

Routes every ACP ``session/request_permission`` call through
``permission_gate._make_permission_gate(app)`` with the session's bound
workspace/worktree context, so external agents inherit the exact same gate stack
as native CLIO tools:
- folder-boundary checks and external-folder prompts
- explicit user permission rules/layers (even for reads)
- spotter clearance and ``pre_tool`` hooks
- plan/architect read-only locks and canonical approval modes
- script grants and interactive human approval

Only explicitly read-only ACP kinds (``read``, ``search``, ``fetch``) are marked
``readOnlyHint=True``; unknown, missing, or ``other`` kinds are treated as
non-read and always pass through the full gate. Decision lifetimes are preserved
verbatim (``allow`` -> ``allow_once``; never widened to ``allow_always``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

from clio_agent.gact import context as _ctx
from clio_agent.gact import permission_gate
from clio_agent.gact.external_agents.types import as_mapping
from clio_agent.tools.execution import tool_workspace_context
from clio_agent.tools.write_scope import tool_write_root_context

logger = logging.getLogger(__name__)

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
_READ_ONLY_KINDS = frozenset({"read", "search", "fetch"})
_FILE_EDIT_KINDS = frozenset({"edit", "delete", "move"})
_ALLOW_ONCE_ACTIONS = frozenset({"allow"})
_ALLOW_PERSISTENT_ACTIONS = frozenset({"allow_session", "allow_workspace"})
_ALLOW_ACTIONS = _ALLOW_ONCE_ACTIONS | _ALLOW_PERSISTENT_ACTIONS


def _extract_primary_path(tool_call: Mapping[str, Any]) -> str:
    locations = tool_call.get("locations")
    if isinstance(locations, list):
        for item in locations:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str) and item["path"]:
                return item["path"]
            if isinstance(item, str) and item:
                return item
    raw_in = as_mapping(tool_call.get("rawInput"))
    for key in ("path", "file_path", "filepath", "target", "destination"):
        val = raw_in.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _session_effective_cwd(app: Any, session: Any) -> str:
    """Resolve the session's bound worktree/cwd for folder-boundary checks."""
    if session is not None:
        meta = getattr(session, "metadata", None)
        if isinstance(meta, Mapping):
            ea = meta.get("external_agent")
            if isinstance(ea, Mapping):
                for key in ("worktree_path", "cwd"):
                    val = str(ea.get(key) or "").strip()
                    if val:
                        return val
        ws_id = str(getattr(session, "workspace_id", "") or "")
        workspaces = getattr(getattr(app, "state", None), "workspaces", None)
        ws = workspaces.get(ws_id) if workspaces is not None and ws_id else None
        root = str(getattr(ws, "root_path", "") or "").strip()
        if root:
            return root
    return ""


def select_permission_outcome(
    params: Mapping[str, Any],
    *,
    action: str = "",
    allowed: bool | None = None,
) -> dict[str, Any]:
    """Select the ACP v1 permission option preserving the exact decision lifetime.

    A one-time allow (``"allow"``) NEVER selects ``allow_always``; only persistent
    session/workspace approvals (``"allow_session"`` / ``"allow_workspace"``) may
    pick ``allow_always``. Denies pick ``reject_once`` (never ``reject_always``).
    """
    options = params.get("options")
    if not isinstance(options, list):
        return dict(_CANCELLED)

    normalized = action.strip().lower()
    if not normalized and allowed is not None:
        normalized = "allow" if allowed else "deny"

    if normalized in _ALLOW_PERSISTENT_ACTIONS:
        targets = ("allow_always", "allow_once", "allow")
    elif normalized in _ALLOW_ONCE_ACTIONS:
        targets = ("allow_once", "allow")
    else:
        targets = ("reject_once", "reject")

    for target in targets:
        for opt in options:
            if not isinstance(opt, Mapping):
                continue
            oid = str(opt.get("optionId") or "").strip()
            kind = str(opt.get("kind") or "").strip().lower()
            if oid and kind == target:
                return {"outcome": {"outcome": "selected", "optionId": oid}}
    return dict(_CANCELLED)


async def relay_permission(
    app: Any,
    session_id: str,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate a permission request through CLIO's shared ``PermissionGate``."""
    session = app.state.sessions.get(session_id)
    tc = as_mapping(params.get("toolCall"))
    kind = str(tc.get("kind") or "other").strip().lower() or "other"
    title = str(tc.get("title") or kind or "tool action").strip()
    tool_name = f"external_{kind}"
    primary_path = _extract_primary_path(tc)
    effective_cwd = _session_effective_cwd(app, session)

    args: dict[str, Any] = {
        "tool_call_id": str(tc.get("toolCallId") or ""),
        "kind": kind,
        "title": title,
        "locations": tc.get("locations") or [],
        "raw_input": tc.get("rawInput"),
    }
    if primary_path:
        args["path"] = primary_path

    # Only explicitly read-only ACP kinds get readOnlyHint=True; unknown/other
    # kinds stay non-read so they never bypass hooks, policies, or approval prompts.
    if kind in _READ_ONLY_KINDS:
        context: dict[str, Any] = {
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "openWorldHint": kind == "fetch",
            },
            "tags": ["read"],
        }
    elif kind in _FILE_EDIT_KINDS:
        context = {
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": kind == "delete",
                "openWorldHint": False,
            },
            "tags": ["write"],
        }
    else:
        context = {
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": kind == "execute",
                "openWorldHint": True,
            },
            "tags": [],
        }

    def _evaluate() -> str:
        app_tok = _ctx.set_app(app)
        sess_tok = _ctx.set_session_id(session_id)
        tool_tok = _ctx.set_tool_session_id(session_id)
        try:
            gate = permission_gate._make_permission_gate(app)
            with (
                tool_workspace_context(effective_cwd),
                tool_write_root_context(effective_cwd),
            ):
                decision = gate(tool_name, args, context)
            return str(decision or "deny")
        finally:
            _ctx.reset(tool_tok)
            _ctx.reset(sess_tok)
            _ctx.reset(app_tok)

    try:
        action = await asyncio.to_thread(_evaluate)
    except asyncio.CancelledError:
        return dict(_CANCELLED)
    except Exception as exc:  # noqa: BLE001
        logger.warning("external_agent_permission_failed session=%s error=%s", session_id, exc)
        return dict(_CANCELLED)
    return select_permission_outcome(params, action=action)
