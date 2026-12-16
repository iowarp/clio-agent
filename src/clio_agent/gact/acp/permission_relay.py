"""Bridge ACP ``session/request_permission`` calls to CLIO's permission gate & policies."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_agent.gact import permission_gate, unattended
from clio_agent.gact.acp.bridge_mcp import is_bridge_tool_call
from clio_agent.gact.acp.fx_adapter import is_fleet_tool_call
from clio_agent.gact.acp.turn_ledger import code_meta, note_code_event, publish_code_event
from clio_agent.gact.acp.types import as_mapping
from clio_agent.gact.permission_delivery import publish_permission_event
from clio_agent.gact.permission_evidence import emit_permission_resolution
from clio_agent.gact.restart_interruptions import RESTART_INTERRUPTED_REASON

logger = logging.getLogger(__name__)
_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}
_MUTATING_KINDS = frozenset({"edit", "delete", "move", "execute"})
_FILE_EDIT_KINDS = frozenset({"edit", "delete", "move"})
_ALLOW_ACTIONS = frozenset({"allow", "allow_session", "allow_workspace"})
_DISPLAY_LOCATIONS_CAP = 20
_INPUT_EXCERPT_CAP = 600
_OPEN_ASKS = "open_asks"
_ASK_FIELDS = ("id", "session_id", "tool_call", "summary", "created_at")
CODE_APPROVAL_DEFAULT = "auto-edits"


def _append_path(out: list[str], value: Any) -> None:
    if isinstance(value, Mapping):
        value = next(
            (
                v
                for k in ("path", "file_path", "uri")
                if isinstance(v := value.get(k), str) and v.strip()
            ),
            "",
        )
    if isinstance(value, str) and (cleaned := value.strip()) and cleaned not in out:
        out.append(cleaned)


def _append_paths(out: list[str], paths: Any) -> None:
    if isinstance(paths, list):
        for item in paths:
            _append_path(out, item)


def ask_locations(params: Mapping[str, Any]) -> list[str]:
    """Extract ALL uncapped target paths from an ACP permission request."""
    locs: list[str] = []
    tc = as_mapping(params.get("toolCall"))
    _append_paths(locs, tc.get("locations"))
    raw = as_mapping(tc.get("rawInput"))
    for k in ("path", "file_path"):
        _append_path(locs, raw.get(k))
    for k in ("paths", "files"):
        _append_paths(locs, raw.get(k))
    _append_paths(locs, params.get("locations"))
    return locs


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


def _note_open_ask(app: Any, session_id: str, permission_id: str, row: Any = None) -> None:
    if not permission_id or (session := app.state.sessions.get(session_id)) is None:
        return
    meta, asks = code_meta(session), dict(code_meta(session).get(_OPEN_ASKS) or {})
    if row is None:
        if asks.pop(permission_id, None) is None:
            return
    else:
        asks[permission_id] = {k: row[k] for k in _ASK_FIELDS if k in row}
    app.state.sessions.update(session_id, metadata_patch={"code": {**meta, _OPEN_ASKS: asks}})


class _AskHolder(dict[str, Any]):
    def __init__(self, app: Any, session_id: str) -> None:
        super().__init__()
        self._app, self._session_id = app, session_id

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        if key == "row" and isinstance(value, Mapping):
            _note_open_ask(self._app, self._session_id, str(value.get("id") or ""), value)

    def permission_id(self) -> str:
        return str(row.get("id") or "") if isinstance(row := self.get("row"), Mapping) else ""


def reconcile_interrupted_asks(app: Any) -> int:
    """Resolve every ask a dead process left open as ``interrupted``."""
    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    if (sessions := getattr(app.state, "sessions", None)) is None:
        return 0
    resolved = 0
    for session in sessions.select(
        PageQuery(archived=None, statuses=frozenset({"error", "running"}))
    ):
        asks = code_meta(session).get(_OPEN_ASKS)
        if not isinstance(asks, Mapping) or not asks:
            continue
        for pid, ask in dict(asks).items():
            if pid in app.state.permissions:
                continue
            row = {
                **(ask if isinstance(ask, Mapping) else {}),
                "id": pid,
                "session_id": session.id,
                "status": "interrupted",
                "action": "deny",
                "reason": RESTART_INTERRUPTED_REASON,
                "resolved_at": datetime.now(timezone.utc).isoformat(),
                "grantor": "system",
            }
            app.state.permissions[pid] = row
            logger.warning(
                "Code permission ask resolved reason=%s session=%s permission_id=%s",
                RESTART_INTERRUPTED_REASON,
                session.id,
                pid,
            )
            emit_permission_resolution(app, row)
            publish_permission_event(
                app, "permission.resolved", owner_session_id=session.id, payload=row
            )
            tc = as_mapping(row.get("tool_call"))
            summary = as_mapping(tc.get("input"))
            publish_code_event(
                app,
                session.id,
                "code.permission.cancelled",
                permission_id=pid,
                tool_call_id=str(summary.get("tool_call_id") or ""),
                title=str(summary.get("title") or row.get("summary") or ""),
                reason=RESTART_INTERRUPTED_REASON,
            )
            _note_open_ask(app, session.id, pid)
            resolved += 1
    return resolved


def _publish_cancelled(
    app: Any, session_id: str, holder: _AskHolder, summary: Mapping[str, Any], reason: str
) -> None:
    publish_code_event(
        app,
        session_id,
        "code.permission.cancelled",
        permission_id=holder.permission_id(),
        tool_call_id=summary["tool_call_id"],
        title=summary["title"],
        reason=reason,
    )


async def relay_acp_permission(
    app: Any,
    session_id: str,
    params: Mapping[str, Any],
    waits: dict[threading.Event, str] | None = None,
) -> dict[str, Any]:
    """Bridge an ACP ``session/request_permission`` to CLIO's policies and interactive gate."""
    session = app.state.sessions.get(session_id)
    approval_mode = str(getattr(session, "approval_mode", "ask") or "ask")
    tc = as_mapping(params.get("toolCall"))
    locations, raw = ask_locations(params), tc.get("rawInput")
    excerpt = raw if isinstance(raw, str) else ""
    if raw is not None and not isinstance(raw, str):
        excerpt = json.dumps(raw, ensure_ascii=False, default=str)
    summary: dict[str, Any] = {
        "tool_call_id": str(tc.get("toolCallId") or ""),
        "title": str(tc.get("title") or "ACP tool call"),
        "kind": str(tc.get("kind") or "other"),
        "locations": locations[:_DISPLAY_LOCATIONS_CAP],
        "total_locations": len(locations),
        "input_excerpt": excerpt[:_INPUT_EXCERPT_CAP],
    }
    kind, engine_tool = summary["kind"], str(tc.get("name") or "")
    tool_name = f"acp:{kind}" if kind else "acp:tool"
    if is_fleet_tool_call(engine_tool):
        return select_permission_outcome(params, allowed=True)
    actions = [
        permission_gate._policy_action_for_tool(
            app,
            session_id=session_id,
            session=session,
            tool_name=tool_name,
            args={"path": p} if p else {},
        )
        for p in (locations or [""])
    ]
    policy_action = (
        "deny"
        if "deny" in actions
        else "ask"
        if "ask" in actions
        else "allow"
        if all(a in _ALLOW_ACTIONS for a in actions)
        else ""
    )
    if policy_action in ("allow", "deny"):
        return select_permission_outcome(params, allowed=(policy_action == "allow"))
    wt_raw = str(code_meta(session).get("worktree_path") or "")
    inside_wt = bool(wt_raw and locations) and all(
        (
            t
            if (t := Path(loc.removeprefix("file://"))).is_absolute()
            else Path(wt_raw).resolve() / t
        )
        .resolve()
        .is_relative_to(Path(wt_raw).resolve())
        for loc in locations
    )
    if (
        (kind not in _MUTATING_KINDS and is_bridge_tool_call(engine_tool))
        or approval_mode == "bypass"
        or (
            approval_mode == "auto-edits"
            and policy_action == ""
            and kind in _FILE_EDIT_KINDS
            and inside_wt
        )
    ):
        return select_permission_outcome(params, allowed=True)
    if unattended.is_unattended(app, session_id):
        unattended.refuse_ask(app, session_id, tool_name, summary, approval_mode)
        publish_code_event(
            app,
            session_id,
            "code.permission.refused",
            tool_call_id=summary["tool_call_id"],
            title=summary["title"],
            kind=kind,
            reason=unattended.REASON_NO_PERSON,
        )
        return select_permission_outcome(params, allowed=False)

    holder, cancel_flag = _AskHolder(app, session_id), threading.Event()
    if waits is not None:
        waits[cancel_flag] = ""
    try:
        decision = await asyncio.to_thread(
            permission_gate._ask_and_wait,
            app,
            session_id,
            tool_name,
            summary,
            {"kind": "acp", "summary": summary["title"]},
            summary["title"],
            approval_mode,
            policy_action,
            cancel_flag,
            holder,
        )
    except asyncio.CancelledError as stop:
        cancel_flag.set()
        if (
            evt := getattr(app.state, "permission_events", {}).get(holder.permission_id())
        ) is not None:
            evt.set()
        if reason := (waits or {}).get(cancel_flag) or "".join(map(str, stop.args)):
            _publish_cancelled(app, session_id, holder, summary, reason)
        raise
    finally:
        cancel_reason = (
            waits.pop(cancel_flag, "") if waits is not None else ""
        ) or "turn_cancelled"
        _note_open_ask(app, session_id, holder.permission_id())
    if cancel_flag.is_set():
        _publish_cancelled(app, session_id, holder, summary, cancel_reason)
        return dict(_CANCELLED)
    rm = as_mapping(holder.get("row"))
    note_code_event(
        app,
        session_id,
        "code.permission.resolved",
        {k: str(rm[k]) for k in ("grantor", "comment") if rm.get(k)},
        permission_id=holder.permission_id(),
        tool_call_id=summary["tool_call_id"],
        action=str(rm.get("action") or ("allow" if str(decision) == "allow" else "deny")),
        status=str(rm.get("status") or "resolved"),
    )
    return select_permission_outcome(params, allowed=(str(decision) == "allow"))
