"""Bridge external-agent permission requests to CLIO's permission gate & policies.

Enforces CLIO's exact gate precedence:
1. Plan/architect read-only lock and explicit user permission policies
   (``permission_gate._policy_detail_for_tool``) ALWAYS win over approval modes.
2. Non-mutating reads fast-allow only after explicit policies decline to decide.
3. Mutating calls consult ``permission_gate.default_decision`` using CLIO's
   canonical approval modes (``ask``, ``auto-edits``, ``bypass``, ``ai-review``,
   ``spotter-ai``, ``spotter-watcher``) — never custom bypass aliases.
4. Remaining calls prompt through ``permission_gate._ask_person``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Mapping
from typing import Any

from clio_agent.gact import permission_gate
from clio_agent.gact.external_agents.types import as_mapping

logger = logging.getLogger(__name__)

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
_MUTATING_KINDS = frozenset({"edit", "delete", "move", "execute"})
_FILE_EDIT_KINDS = frozenset({"edit", "delete", "move"})
_ALLOW_ACTIONS = frozenset({"allow", "allow_session", "allow_workspace"})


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


def select_permission_outcome(params: Mapping[str, Any], *, allowed: bool) -> dict[str, Any]:
    """Select the ACP v1 permission response matching ``allowed``."""
    options = params.get("options")
    if not isinstance(options, list):
        return dict(_CANCELLED)
    for target in ("allow_once", "allow") if allowed else ("reject_once", "reject"):
        for opt in options:
            if (
                isinstance(opt, Mapping)
                and (oid := str(opt.get("optionId") or ""))
                and str(opt.get("kind") or "").startswith(target)
            ):
                return {"outcome": {"outcome": "selected", "optionId": oid}}
    return dict(_CANCELLED)


async def relay_permission(
    app: Any,
    session_id: str,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate a permission request through CLIO's shared policies and approval gate."""
    session = app.state.sessions.get(session_id)
    tc = as_mapping(params.get("toolCall"))
    kind = str(tc.get("kind") or "other").strip().lower()
    title = str(tc.get("title") or kind or "tool action").strip()
    tool_name = f"external_{kind}"
    approval_mode = str(getattr(session, "approval_mode", "") or "ask").strip().lower()
    mode = str(getattr(session, "mode", "") or "")
    primary_path = _extract_primary_path(tc)

    cancel_event = threading.Event()
    args: dict[str, Any] = {
        "tool_call_id": str(tc.get("toolCallId") or ""),
        "kind": kind,
        "title": title,
        "locations": tc.get("locations") or [],
        "raw_input": tc.get("rawInput"),
    }
    if primary_path:
        args["path"] = primary_path

    # Provide MCP-style annotations so permission_gate.default_decision recognizes
    # closed-world file edits under auto-edits without auto-allowing shell execute.
    context: dict[str, Any] | None = None
    if kind in _FILE_EDIT_KINDS:
        context = {
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": kind == "delete",
                "openWorldHint": False,
            },
            "tags": ["write"],
        }

    def _evaluate() -> str:
        # 1. Explicit policies & plan/architect mode-lock ALWAYS run first.
        policy_action, _deny_message = permission_gate._policy_detail_for_tool(
            app,
            session_id=session_id,
            session=session,
            tool_name=tool_name,
            args=args,
            mode=mode,
        )
        if policy_action == "deny":
            return "deny"
        if policy_action == "allow":
            return "allow"

        # 2. Non-mutating reads fast-allow only when no explicit deny/ask policy matched.
        if kind not in _MUTATING_KINDS and policy_action != "ask":
            return "allow"

        # 3. Canonical approval-mode decision when no explicit "ask" policy overrides it.
        if policy_action != "ask":
            default = permission_gate.default_decision(
                approval_mode, "tool", tool_name, args, context
            )
            if default == "allow":
                return "allow"

        # 4. Interactive prompt through CLIO's shared permission gate.
        decision = permission_gate._ask_person(
            app,
            session_id,
            tool_name,
            args,
            context,
            title,
            approval_mode,
            policy_action,
            cancel_event,
        )
        return str(decision or "deny")

    try:
        action = await asyncio.to_thread(_evaluate)
    except asyncio.CancelledError:
        cancel_event.set()
        return dict(_CANCELLED)
    except Exception as exc:  # noqa: BLE001
        logger.warning("external_agent_permission_failed session=%s error=%s", session_id, exc)
        return dict(_CANCELLED)
    return select_permission_outcome(params, allowed=action in _ALLOW_ACTIONS)
