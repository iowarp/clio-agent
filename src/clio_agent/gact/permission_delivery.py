"""Deliver permission lifecycle events to their owner and attended session.

Child sessions own their permission rows, but a human commonly watches the
root session that spawned them. This module preserves that ownership while
mirroring request and resolution boundaries onto the root session stream.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.events import Event
from clio_agent.gact.permission_context import is_external_agent_permission_context
from clio_agent.gact.permission_evidence import emit_permission_resolution, permission_identity
from clio_agent.gact.runtime.retention import enforce_dict_bound
from clio_agent.gact.session_kind import session_kind

if TYPE_CHECKING:
    from fastapi import FastAPI

PermissionEventType = Literal[
    "permission.requested",
    #: An open request is about something newer now (:mod:`clio_agent.gact.plugin_questions`).
    "permission.updated",
    "permission.resolved",
]


def tool_title(name: str) -> str:
    """The tool's own title (an MCP tool's ``title``), empty when it declares none."""

    from clio_agent.gact.agents.tool_instrumentation import declared_tool_title  # noqa: PLC0415

    return declared_tool_title(name)


def permission_summary(name: str, context: Mapping[str, Any] | None, subject: str) -> str:
    """The title a permission card shows for a call to ``name``.

    A native tool's own summary wins. An external MCP tool reads as its declared title
    ("Change the timestep"), so a person is not shown the namespaced identifier: the
    title an agent's tools registered, else the one the call's own listing declares, its
    ``title`` or its annotations' (a view reopened after a restart, before any agent listed
    its tools, or a tool only a view may call, which no agent ever lists). A tool without
    one keeps the plain ``<subject> call: <name>`` line.
    """

    if context and context.get("kind") == "native" and context.get("summary"):
        # CLIO's own question of trust has each thing it is about with what to do instead.
        return str(context["summary"])[: 4000 if context.get("trust_question") else 500]
    if subject == "external MCP tool":
        annotations = (context or {}).get("annotations")
        listed = (context or {}).get("title") or (
            annotations.get("title") if isinstance(annotations, Mapping) else None
        )
        if title := tool_title(name) or sanitize_title(listed):
            return title
    if is_external_agent_permission_context(context):
        return f"{subject}: {name}"
    return f"{subject} call: {name}"


def permission_title(row: Mapping[str, Any]) -> str:
    """The human action a permission card is titled with ("Run command", "Connect to pypi.org").

    The row's own ``title`` wins, then a summary that is already the sentence a person reads
    (a native tool's, a view tool's declared title, a consent). A summary that names the
    tool by its identifier (the plain ``<subject> call: <name>`` line, a hook deferral)
    reads as a built-in's curated action (the shell server's ``bash`` reads "Run command",
    not its name as a word), else the tool's declared title, else a generic action: a card
    is never titled with a tool id. ``summary`` stays the technical line either way.
    """

    from clio_agent.tools.builtin_annotations import BUILTIN_TOOL_TITLES  # noqa: PLC0415

    if title := str(row.get("title") or ""):
        return title
    tool_call = row.get("tool_call")
    name = str(tool_call.get("tool_name") or "") if isinstance(tool_call, Mapping) else ""
    summary = str(row.get("summary") or "")
    if not name or (summary and name not in summary):
        return summary
    if title := BUILTIN_TOOL_TITLES.get(name, "") or tool_title(name):
        return title
    server = name.partition("_")[0] if row.get("kind") == "external_mcp" else ""
    return f"Use a tool from {server}" if server else "Use a tool"


def sanitize_title(title: object) -> str:
    from clio_agent.gact.agents.tool_instrumentation import sanitize_tool_title  # noqa: PLC0415

    return sanitize_tool_title(title) if isinstance(title, str) else ""


def row_title(row: Mapping[str, Any]) -> str:
    """The title of the call a permission row holds: its tool's, or the one its card shows."""

    tool_call = row.get("tool_call")
    name = str(tool_call.get("tool_name") or "") if isinstance(tool_call, Mapping) else ""
    summary = str(row.get("summary") or "")
    if title := tool_title(name):
        return title
    if row.get("kind") == "external_mcp" and summary and not summary.endswith(f" call: {name}"):
        return summary
    return ""


def attended_session_id(app: Any, session_id: str) -> str:
    """Return the top human-attended session for ``session_id``.

    The parent walk is cycle-guarded and degrades to the supplied session when
    no store or parent relationship is available.
    """

    sessions = getattr(app.state, "sessions", None)
    if sessions is None:
        return session_id
    seen: set[str] = set()
    current = session_id
    while current and current not in seen:
        seen.add(current)
        session = sessions.get(current)
        if session is not None and session_kind(session) == "branch":
            return current
        parent = str(getattr(session, "parent_session_id", "") or "") if session is not None else ""
        if not parent:
            return current
        current = parent
    return session_id


def publish_permission_event(
    app: Any,
    event_type: PermissionEventType,
    *,
    owner_session_id: str,
    payload: Mapping[str, Any],
) -> None:
    """Publish a permission event to its owner and root attended stream.

    A mirrored payload retains the child's ``session_id`` and adds delivery
    metadata, keeping ownership distinct from the stream the human watches.
    """

    bus = getattr(app.state, "bus", None)
    if bus is None:
        return
    attended = attended_session_id(app, owner_session_id)
    targets = (owner_session_id,) if attended == owner_session_id else (owner_session_id, attended)
    for target in targets:
        delivered = dict(payload)
        if target != owner_session_id:
            delivered["forwarded_from_session_id"] = owner_session_id
            delivered["attended_session_id"] = attended
        bus.publish(Event(type=event_type, session_id=target, payload=delivered))


def publish_waiting_call(app: Any, row: Mapping[str, Any], *, resumed: bool = False) -> None:
    """Show the call a pending permission holds as a waiting tool row.

    The row's id is the identity the call keeps when it runs or is refused, so the
    waiting row becomes the running, denied or finished one rather than a second row.
    ``resumed`` reports that a call which was already running (a script asking for its
    own approval) runs again after the person allowed it.
    """

    bus = getattr(app.state, "bus", None)
    tool_call = row.get("tool_call")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    call_id = str(tool_call.get("call_id") or "")
    if bus is None or not call_id:
        return
    if not resumed:
        # The reasoning that led to the call ends when the call is held: closing the open
        # part stops its clock, which otherwise ran on through the wait for a person and
        # showed it as thinking ("Thought for 13 minutes") once the call finally opened.
        registry = getattr(app.state, "turn_transcripts", None)
        transcript = registry.get(str(row.get("session_id") or "")) if registry else None
        if transcript is not None:
            transcript.close_open_text()
    from clio_agent.gact.tool_call_nesting import nested_call_fields  # noqa: PLC0415

    bus.publish(
        Event(
            type="tool.call.resumed" if resumed else "tool.call.waiting",
            session_id=str(row.get("session_id") or ""),
            payload={
                "call_id": call_id,
                "tool": str(tool_call.get("tool_name") or ""),
                **({"tool_title": title} if (title := row_title(row)) else {}),
                "args": dict(tool_call.get("input") or {}),
                "permission_id": str(row.get("id") or ""),
                "requested_at": str(row.get("created_at") or ""),
                **nested_call_fields(),
            },
        )
    )


_TERMINAL_TOOL_STATES = frozenset({"succeeded", "failed", "denied", "cancelled"})


def overlay_waiting_calls(
    app: Any, session_id: str, tools: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Project calls held by this session's pending permissions as ``pending``.

    A call that has not started yet has no recorded row, so its entity comes from
    the permission request; a call already running (a script awaiting its own
    approval) reads as waiting until the person answers.
    """

    waiting: dict[str, Mapping[str, Any]] = {}
    for row in list((getattr(app.state, "permissions", None) or {}).values()):
        if row.get("session_id") != session_id or row.get("status") != "pending":
            continue
        tool_call = row.get("tool_call")
        call_id = str(tool_call.get("call_id") or "") if isinstance(tool_call, Mapping) else ""
        if call_id:
            waiting[call_id] = row
    if not waiting:
        return tools
    projected: list[dict[str, Any]] = []
    for tool in tools:
        tool_id = str(tool.get("id") or "")
        if tool_id in waiting and tool.get("state") not in _TERMINAL_TOOL_STATES:
            tool = {**tool, "state": "pending"}
            if not tool.get("title") and (title := row_title(waiting[tool_id])):
                tool["title"] = title
        waiting.pop(tool_id, None)
        projected.append(tool)
    for call_id, row in waiting.items():
        tool_call = row["tool_call"]
        name = str(tool_call.get("tool_name") or "Tool")
        projected.append(
            {
                "id": call_id,
                "session_id": session_id,
                "name": name,
                **({"title": title} if (title := row_title(row)) else {}),
                "state": "pending",
                "input": tool_call.get("input"),
                "permission_id": str(row.get("id") or ""),
            }
        )
    return projected


def record_resolved_permission(
    app: "FastAPI",
    *,
    session_id: str,
    tool_name: str,
    args: Mapping[str, Any],
    status: str,
    action: str,
    summary: str,
    reason: str,
    behaviors: Sequence[str] = (),
) -> str:
    """Record and deliver an already resolved tool permission decision.

    ``behaviors`` are the ids of the hooks whose questions it answers, nobody having been asked.
    """
    from clio_agent.tools.tool_observation import peek_call_identity  # noqa: PLC0415

    pid = f"perm_{uuid.uuid4().hex[:12]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    call_id = peek_call_identity()
    row = {
        "id": pid,
        "session_id": session_id,
        **permission_identity(app, session_id),
        "tool_call": {
            "tool_name": tool_name,
            "input": dict(args),
            **({"call_id": call_id} if call_id else {}),
        },
        "summary": summary,
        "created_at": now_iso,
        "status": status,
        "action": action,
        "resolved_at": now_iso,
        "reason": reason,
        **({"answers_hooks": list(behaviors)} if behaviors else {}),
    }
    if hasattr(app.state, "permissions"):
        app.state.permissions[pid] = row
        enforce_dict_bound(app, app.state.permissions, "permissions", session_id=session_id)
    emit_permission_resolution(app, row)
    if hasattr(app.state, "bus"):
        publish_permission_event(
            app,
            "permission.resolved",
            owner_session_id=session_id,
            payload={
                "permission_id": pid,
                "action": action,
                "session_id": session_id,
                "reason": reason,
            },
        )
    return pid


def implicit_tool_allow(
    app: "FastAPI", sid: str, name: str, args: Mapping[str, Any], subject: str
) -> bool:
    """Allow, on the record, calls already covered by a page click, view grant, or site grant."""

    from clio_agent.gact import mcp_app_view_grants, surface_consent  # noqa: PLC0415
    from clio_agent.gact.browser import host_gate as browser_host_gate  # noqa: PLC0415
    from clio_agent.gact.mcp_app_calls import replaying  # noqa: PLC0415

    consent = surface_consent.page_click(name)
    if consent is not None:
        record_resolved_permission(
            app,
            session_id=sid,
            tool_name=name,
            args=args,
            status="auto_approved",
            action="allow",
            summary=f"{subject} {name!r} allowed by a click on {consent.server_title}'s page",
            reason=surface_consent.REASON_PAGE_CLICK,
        )
        return True
    if replaying():
        reused = mcp_app_view_grants.reuse(app, sid, name, args)
        if reused is not None:
            moved = " on its service's new address" if reused["endpoint_changed"] else ""
            record_resolved_permission(
                app,
                session_id=sid,
                tool_name=name,
                args=args,
                status="auto_approved",
                action="allow",
                summary=f"{subject} {name!r} reopens a view the person allowed{moved}",
                reason=mcp_app_view_grants.REASON,
            )
            return True
    return browser_host_gate.allow_tool_if_covered(
        app, sid, name, args, record_resolved=record_resolved_permission
    )
