"""Bridge external-agent permission requests to CLIO's permission gate & policies."""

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
    """Evaluate a permission request against the session's approval posture or prompt the user."""
    session = app.state.sessions.get(session_id)
    tc = as_mapping(params.get("toolCall"))
    kind = str(tc.get("kind") or "other").strip().lower()
    title = str(tc.get("title") or kind or "tool action").strip()
    tool_name = f"external_{kind}"
    approval_mode = str(getattr(session, "approval_mode", "") or "auto-edits").strip().lower()

    if kind not in _MUTATING_KINDS:
        return select_permission_outcome(params, allowed=True)
    if approval_mode in ("auto", "full-auto", "yolo"):
        return select_permission_outcome(params, allowed=True)
    if approval_mode == "auto-edits" and kind in _FILE_EDIT_KINDS:
        return select_permission_outcome(params, allowed=True)

    # Interactive prompt through CLIO's standard permission gate.
    cancel_event = threading.Event()
    args = {
        "tool_call_id": str(tc.get("toolCallId") or ""),
        "kind": kind,
        "title": title,
        "locations": tc.get("locations") or [],
        "raw_input": tc.get("rawInput"),
    }

    def _ask() -> str:
        policy_action = permission_gate._policy_action_for_tool(
            app,
            session_id=session_id,
            session=session,
            tool_name=tool_name,
            args=args,
            mode=str(getattr(session, "mode", "") or ""),
        )
        if policy_action in ("allow", "deny"):
            return policy_action
        decision = permission_gate._ask_person(
            app,
            session_id,
            tool_name,
            args,
            None,
            title,
            approval_mode,
            policy_action,
            cancel_event,
        )
        return str(decision or "deny")

    try:
        action = await asyncio.to_thread(_ask)
    except asyncio.CancelledError:
        cancel_event.set()
        return dict(_CANCELLED)
    except Exception as exc:  # noqa: BLE001
        logger.warning("external_agent_permission_failed session=%s error=%s", session_id, exc)
        return dict(_CANCELLED)
    return select_permission_outcome(params, allowed=action in _ALLOW_ACTIONS)
