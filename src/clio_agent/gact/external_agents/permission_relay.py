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
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from clio_agent.gact import context as _ctx
from clio_agent.gact import permission_gate
from clio_agent.gact.external_agents.tool_presentation import ACP_KIND_VERBS
from clio_agent.gact.external_agents.types import as_mapping
from clio_agent.gact.hooks.intercept import take_pre_tool_intercept
from clio_agent.gact.permission_context import EXTERNAL_AGENT_PERMISSION_CONTEXT_KIND
from clio_agent.gact.runtime.globals import _semantic_trace_id
from clio_agent.tools import tool_path_contract
from clio_agent.tools.execution import tool_workspace_context
from clio_agent.tools.write_scope import tool_write_root_context

if TYPE_CHECKING:
    from clio_agent.gact.conversation_assignments import ConversationSegment

logger = logging.getLogger(__name__)

_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
_READ_ONLY_KINDS = frozenset({"read", "search", "fetch"})
_FILE_EDIT_KINDS = frozenset({"edit", "delete", "move"})
_ALLOW_ONCE_ACTIONS = frozenset({"allow"})
_ALLOW_PERSISTENT_ACTIONS = frozenset({"allow_session", "allow_workspace"})
_ALLOW_ACTIONS = _ALLOW_ONCE_ACTIONS | _ALLOW_PERSISTENT_ACTIONS
_PATH_INPUT_KEYS = (
    "path",
    "file_path",
    "filepath",
    "target",
    "destination",
    "source",
    "cwd",
    "directory",
)
_PATH_LIST_KEYS = ("files", "paths", "access_paths")


def _normalize_local_path(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        decoded = unquote(parsed.path or "")
        if len(decoded) >= 3 and decoded[0] == "/" and decoded[2] == ":" and decoded[1].isalpha():
            decoded = decoded[1:]
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return f"//{parsed.netloc}{decoded}"
        return decoded
    if "://" in text:
        return ""
    return text


def _extract_local_paths(tool_call: Mapping[str, Any]) -> list[str]:
    seen: list[str] = []

    def _add(candidate: Any) -> None:
        if not isinstance(candidate, str):
            return
        norm = _normalize_local_path(candidate)
        if norm and norm not in seen:
            seen.append(norm)

    locations = tool_call.get("locations")
    if isinstance(locations, list):
        for item in locations:
            if isinstance(item, Mapping):
                _add(item.get("path"))
                _add(item.get("uri"))
            else:
                _add(item)
    raw_in = as_mapping(tool_call.get("rawInput"))
    for key in _PATH_INPUT_KEYS:
        _add(raw_in.get(key))
    for key in _PATH_LIST_KEYS:
        val = raw_in.get(key)
        if isinstance(val, list):
            for entry in val:
                if isinstance(entry, Mapping):
                    _add(entry.get("path"))
                    _add(entry.get("uri"))
                else:
                    _add(entry)
    return seen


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

    targets: tuple[str, ...]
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
    *,
    segment: ConversationSegment,
    turn_id: str = "",
) -> dict[str, Any]:
    """Evaluate a permission request through CLIO's shared ``PermissionGate``."""
    session = app.state.sessions.get(session_id)
    tc = as_mapping(params.get("toolCall"))
    kind = str(tc.get("kind") or "other").strip().lower() or "other"
    title = str(tc.get("title") or kind or "tool action").strip()
    tool_name = f"external_{kind}"
    local_paths = _extract_local_paths(tc)
    effective_cwd = _session_effective_cwd(app, session)

    args: dict[str, Any] = {
        "tool_call_id": str(tc.get("toolCallId") or ""),
        "kind": kind,
        "title": title,
        "locations": tc.get("locations") or [],
        "raw_input": tc.get("rawInput"),
    }
    declared_access = (
        tool_path_contract.ACCESS_READ
        if kind in _READ_ONLY_KINDS
        else tool_path_contract.ACCESS_WRITE
    )
    declared_paths_meta: dict[str, dict[str, str]] = {}
    for idx, local_path in enumerate(local_paths):
        arg_key = "path" if idx == 0 else f"access_path_{idx}"
        args[arg_key] = local_path
        declared_paths_meta[arg_key] = {
            "machine": tool_path_contract.MACHINE_LOCAL,
            "access": declared_access,
        }
    synthetic_tool: dict[str, Any] = (
        {"_meta": {tool_path_contract.PATHS_META_KEY: declared_paths_meta}}
        if declared_paths_meta
        else {}
    )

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

    context["kind"] = EXTERNAL_AGENT_PERMISSION_CONTEXT_KIND
    context["reported_kind"] = kind
    context["permission_title"] = tc.get("tool_title") or ACP_KIND_VERBS.get(kind)
    context["permission_invocation_id"] = args["tool_call_id"]

    effective_turn_id = str(turn_id or segment.turn_id)

    def _evaluate() -> tuple[Any, Any]:
        # The long-lived ACP reader may have been started before this assignment.
        _ctx.set_turn_identity(
            app=app,
            session_id=session_id,
            turn_id=effective_turn_id,
            trace_id=_semantic_trace_id(effective_turn_id),
            assignment_handle=segment.assignment.handle,
            input_notification_id=str(getattr(getattr(segment, "trigger", None), "id", "") or ""),
            context_epoch=str(getattr(segment, "context_epoch", "") or ""),
            context_epoch_after=getattr(segment, "context_epoch_after", None),
        )
        tool_tok = _ctx.set_tool_session_id(session_id)
        prev_call = tool_path_contract._CALL.get()
        try:
            tool_path_contract.bind_call(tool_name, synthetic_tool)
            gate = permission_gate._make_permission_gate(app)
            with (
                tool_workspace_context(effective_cwd),
                tool_write_root_context(effective_cwd),
            ):
                decision = gate(tool_name, args, context)
            intercept = take_pre_tool_intercept()
            return decision, intercept
        finally:
            tool_path_contract._CALL.set(prev_call)
            _ctx.reset(tool_tok)

    try:
        decision, intercept = await asyncio.to_thread(_evaluate)
    except asyncio.CancelledError:
        return dict(_CANCELLED)
    except Exception as exc:  # noqa: BLE001
        logger.warning("external_agent_permission_failed session=%s error=%s", session_id, exc)
        return dict(_CANCELLED)

    if getattr(decision, "outcome", None) == "cancelled":
        return dict(_CANCELLED)
    if decision != "allow":
        decline_msg = f"Permission declined for {title!r} ({tool_name})."
        bus = getattr(getattr(app, "state", None), "bus", None)
        if bus is not None:
            from clio_agent.gact.events import Event  # noqa: PLC0415

            bus.publish(
                Event(
                    type="external_agent.permission_declined",
                    session_id=session_id,
                    payload={
                        "tool_call_id": str(tc.get("toolCallId") or ""),
                        "tool_name": tool_name,
                        "title": title,
                        "reason": "permission_denied",
                        "message": decline_msg,
                    },
                )
            )
        out = select_permission_outcome(params, action="deny")
        out["_clio_declined"] = {"reason": "permission_denied", "message": decline_msg}
        return out

    # An external ACP peer cannot apply hook-modified arguments or substitute a
    # host-synthesized tool result; decline the unmodified call and surface the reason in-session.
    if intercept is not None and getattr(intercept, "kind", "") in ("modify", "synthesize"):
        hook_kind = str(getattr(intercept, "kind", ""))
        hook_reason = str(getattr(intercept, "reason", "") or "").strip()
        notice = (
            f"Declined external tool call {title!r} ({tool_name}): a CLIO PreToolUse hook "
            f"returned {hook_kind!r}"
            + (f" ({hook_reason})" if hook_reason else "")
            + ", which an external ACP peer cannot apply safely without running the unmodified call."
        )
        logger.warning(
            "external_agent_permission_hook_intercept_declined session=%s tool=%s kind=%s reason=%s",
            session_id,
            tool_name,
            hook_kind,
            hook_reason,
        )
        bus = getattr(getattr(app, "state", None), "bus", None)
        if bus is not None:
            from clio_agent.gact.events import Event  # noqa: PLC0415

            bus.publish(
                Event(
                    type="external_agent.permission_declined",
                    session_id=session_id,
                    payload={
                        "tool_call_id": str(tc.get("toolCallId") or ""),
                        "tool_name": tool_name,
                        "title": title,
                        "reason": "hook_intercept_unsupported_for_peer",
                        "hook_kind": hook_kind,
                        "hook_reason": hook_reason,
                        "message": notice,
                    },
                )
            )
        out = select_permission_outcome(params, action="deny")
        out["_clio_declined"] = {
            "reason": "hook_intercept_unsupported_for_peer",
            "message": notice,
        }
        return out

    return select_permission_outcome(params, action="allow")
