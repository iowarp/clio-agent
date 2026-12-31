"""Cross-session live activity snapshot for the top-level Activity view.

``GET /v1/activity`` returns:
- ``active_sessions``: conversations generating a reply or waiting for approval,
  with whether stopping them would also affect child tasks/subagents.
- ``live_views``: open MCP App live views across conversations, ready to open or close.

Tasks (background shells, subagents, MCP/cluster tasks, downloads, indexing) come from
``GET /v1/tasks/query`` and scheduled work comes from ``GET /v1/schedules``.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI

from clio_agent.gact.permission_evidence import pending_approval_assignments, waiting_for_approval
from clio_agent.gact.routes.session_cancellation import stop_scope


def _iso_from_monotonic(monotonic_ts: float) -> str:
    elapsed = max(0.0, time.monotonic() - monotonic_ts)
    wall = max(0.0, time.time() - elapsed)
    return datetime.fromtimestamp(wall, tz=UTC).isoformat()


def _pretty_tool_label(tool_name: str, source_namespace: str | None) -> str:
    name = tool_name.strip()
    if source_namespace and name.startswith(f"{source_namespace}_"):
        name = name[len(source_namespace) + 1 :]
    if name.startswith("mcp__"):
        parts = name.split("__")
        if len(parts) >= 3:
            name = parts[-1]
    return name.replace("_", " ").replace("-", " ").strip().capitalize() or tool_name


def _view_label(record: Any) -> str:
    service = getattr(record, "service", None)
    if service is not None:
        svc_label = getattr(service, "label", None) or getattr(service, "title", None)
        if isinstance(svc_label, str) and svc_label.strip():
            return svc_label.strip()
    result = getattr(record, "tool_result", None)
    if isinstance(result, Mapping):
        for key in ("title", "label", "name"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        structured = result.get("structuredContent") or result.get("structured_content")
        if isinstance(structured, Mapping):
            for key in ("title", "label", "name"):
                value = structured.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return _pretty_tool_label(
        str(getattr(record, "tool_name", "")),
        getattr(record, "source_namespace", None),
    )


def _session_meta(sessions_store: Any, sid: str) -> tuple[str, str, bool]:
    """Return ``(title, workspace_id, archived)`` for a session id."""

    session = sessions_store.get(sid) if hasattr(sessions_store, "get") else None
    if session is None:
        return ("", "", False)
    title = str(getattr(session, "title", "") or getattr(session, "name", "") or "").strip()
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    archived = bool(getattr(session, "archived_at", None) or getattr(session, "archived", False))
    return (title, workspace_id, archived)


def _collect_activity(app: FastAPI) -> dict[str, Any]:
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    sessions_store = getattr(app.state, "sessions", None)
    turn_runner = getattr(app.state, "turn_runner", None)
    registry = _registry(app)

    live_views: list[dict[str, Any]] = []
    for record in registry.all_records():
        sid = str(record.session_id)
        # Hidden plugin-page context sessions are not user conversations.
        if sid.startswith("plugin_page:"):
            continue
        title, workspace_id, _archived = (
            _session_meta(sessions_store, sid) if sessions_store is not None else ("", "", False)
        )
        live_views.append(
            {
                "app_instance_id": record.app_instance_id,
                "data_ref": record.data_ref,
                "session_id": sid,
                "session_title": title,
                "workspace_id": workspace_id,
                "label": _view_label(record),
                "tool_name": record.tool_name,
                "source_namespace": record.source_namespace,
                "display_mode": record.display_mode,
                "pinned": bool(record.pinned),
                "has_service": record.service is not None,
                "created_at": _iso_from_monotonic(record.created_at),
            }
        )

    active_sessions: list[dict[str, Any]] = []
    if (
        turn_runner is not None
        and sessions_store is not None
        and hasattr(sessions_store, "ids")
        and hasattr(sessions_store, "get")
    ):
        try:
            all_sids = list(sessions_store.ids())
        except Exception:  # noqa: BLE001
            all_sids = []
        approvals = pending_approval_assignments(app)
        for sid in all_sids:
            if not sid or sid.startswith("plugin_page:"):
                continue
            working = getattr(turn_runner, "working", None)
            if callable(working):
                if not working(sid):
                    continue
            elif not turn_runner.busy(sid):
                continue
            session = sessions_store.get(sid)
            if session is None:
                continue
            from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

            if session_kind(session) not in {"conversation", "branch"}:
                continue
            if getattr(session, "archived_at", None):
                continue
            scope = stop_scope(app, sid)
            waiting = sid in approvals and waiting_for_approval(
                app.state.task_history.latest_assignment(sid), approvals
            )
            started_at = getattr(session, "updated_at", None) or getattr(
                session, "created_at", None
            )
            active_sessions.append(
                {
                    "session_id": sid,
                    "session_title": str(getattr(session, "title", "") or "").strip(),
                    "workspace_id": str(getattr(session, "workspace_id", "") or ""),
                    "state": _state_of(session, waiting=waiting),
                    "started_at": str(started_at) if started_at else datetime.now(UTC).isoformat(),
                    "updated_at": str(getattr(session, "updated_at", "") or ""),
                    "has_children": bool(scope),
                    "child_count": len(scope),
                }
            )

    return {
        "live_views": live_views,
        "active_sessions": active_sessions,
    }


def _state_of(session: Any, *, waiting: bool) -> str:
    """What a conversation with a running turn is doing: working, or waiting for the person."""

    if waiting:
        return "waiting_permission"
    return "waiting_user" if session.status == "waiting_user" else "running"


def register_activity_routes(app: FastAPI) -> None:
    """Register the cross-session activity summary route."""

    @app.get("/v1/activity")
    async def get_activity() -> dict[str, Any]:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        return await run_off_loop(_collect_activity, app)


__all__ = ["register_activity_routes"]
