"""Origin attribution and session linking for shared workspace/fleet semantic traces.

Workspace-shared MCP children (e.g. a workspace's ``clio-relay`` server or the
Compute page's fallback ``ws_default`` fleet) serve every session in that
workspace — and, when borrowed by a global plugin page, that page too. Their
``net.egress`` and workspace-scoped ``boundary.granted`` / ``boundary.revoked``
events do not belong to a nameless ``""`` session file (``.semantic.jsonl``):

* Process-boot events with no session or workspace (``context.mode``,
  ``sandbox.state``) are recorded under :data:`SYSTEM_TRACE_ID`
  (``system.semantic.jsonl``).
* Workspace/fleet-shared events are recorded under the workspace's trace ID
  (``ws_<id>.semantic.jsonl``) with ``workspace_id`` populated on the envelope.
* Each session that uses a workspace-shared child records a durable
  :data:`TRACE_LINKED_EVENT` (``trace.linked``) pointer to that shared trace
  and includes the linked trace when querying its execution provenance.
* :func:`resolve_trace_scope` guarantees that ``FileSemanticTraceBackend``
  never writes an unnamed ``.semantic.jsonl`` file.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.runtime.net_chokepoint import EgressRecord

logger = logging.getLogger(__name__)

#: Trace scope ID for process/boot-level events that have no session or workspace.
SYSTEM_TRACE_ID = "system"

#: Durable semantic event emitted in a session trace to link a shared child's trace.
TRACE_LINKED_EVENT = "trace.linked"

#: Attribution tag used by execution provenance for linked workspace/fleet spans.
WORKSPACE_SHARED_ATTRIBUTION = "workspace_shared"

_SAFE_SCOPE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_LINK_DEDUPE_MAX = 4096


def _sanitize_scope(raw: str) -> str:
    """Return a filesystem-safe, non-empty trace scope stem, or ``""``."""
    cleaned = _SAFE_SCOPE_RE.sub("_", (raw or "").strip()).strip(".")
    return cleaned


def workspace_trace_id(workspace_id: str) -> str:
    """Return the canonical trace scope ID for ``workspace_id`` (never empty)."""
    cleaned = _sanitize_scope(workspace_id)
    if not cleaned:
        return SYSTEM_TRACE_ID
    if cleaned.startswith("ws_"):
        return cleaned
    return f"ws_{cleaned}"


def is_shared_trace_id(trace_id: str) -> bool:
    """Whether ``trace_id`` identifies a shared workspace/fleet or system trace."""
    cleaned = (trace_id or "").strip()
    return cleaned == SYSTEM_TRACE_ID or cleaned.startswith("ws_")


def resolve_trace_scope(session_id: str, workspace_id: str = "") -> str:
    """Resolve the non-empty filename stem for a semantic trace event.

    Guarantees that no event ever resolves to ``""`` (which would write an
    unnamed ``.semantic.jsonl`` file).
    """
    sid = _sanitize_scope(session_id)
    if sid:
        return sid
    wid = _sanitize_scope(workspace_id)
    if wid:
        return workspace_trace_id(wid)
    return SYSTEM_TRACE_ID


def attribute_egress(
    app: "FastAPI",
    rec: "EgressRecord",
) -> tuple[str, str, dict[str, str]]:
    """Attribute a ``net.egress`` record at its origin.

    Returns ``(trace_session_id, workspace_id, origin_meta)``:

    1. When the child's ``workspace_root`` resolves to a workspace (or its
       launching/calling session belongs to one, e.g. ``ws_default`` for the
       Compute page fleet), attribute the event to that workspace's trace
       (``ws_<id>``) so every session sharing the child finds it under one
       workspace trace.
    2. Otherwise, if ``egress_origin.caused_by`` identifies a live session,
       attribute directly to that session.
    3. Otherwise, attribute to :data:`SYSTEM_TRACE_ID` (never ``""``).
    """
    from clio_agent.gact.runtime.egress_workspace import _workspace_id_for_root  # noqa: PLC0415
    from clio_agent.runtime import egress_origin  # noqa: PLC0415

    workspace_id = ""
    if rec.workspace_root:
        try:
            workspace_id = _workspace_id_for_root(app, rec.workspace_root)
        except Exception:  # noqa: BLE001 - provenance must never break egress
            logger.debug(
                "egress workspace lookup failed root=%r", rec.workspace_root, exc_info=True
            )

    origin_meta: dict[str, str] = {}
    origin_session = ""
    try:
        origin, _reason = egress_origin.caused_by(rec.child_id, rec.group)
        if origin is not None:
            origin_session = origin.session or origin.root or ""
            if origin_session:
                origin_meta["origin_session_id"] = origin_session
            if origin.via:
                origin_meta["origin_via"] = origin.via
    except Exception:  # noqa: BLE001 - provenance must never break egress
        logger.debug("egress origin lookup failed child=%r", rec.child_id, exc_info=True)

    if not workspace_id and origin_session:
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        row = sessions.get(origin_session) if sessions is not None else None
        workspace_id = str(getattr(row, "workspace_id", "") or "")

    if workspace_id:
        return workspace_trace_id(workspace_id), workspace_id, origin_meta
    if origin_session:
        return origin_session, "", origin_meta
    return SYSTEM_TRACE_ID, "", origin_meta


def link_session_to_workspace_trace(
    app: "FastAPI",
    session_id: str,
    workspace_id: str,
    *,
    child_id: str = "",
    namespace: str = "",
    reason: str = "shared_workspace_child",
) -> str:
    """Link ``session_id`` to ``workspace_id``'s shared trace (deduplicated, guarded).

    Records the link on ``app.state`` so provenance queries include the shared
    workspace trace alongside ``session_id``'s own trace, and emits a durable
    ``trace.linked`` semantic event once per ``(session_id, target_trace_id, child_id)``.
    Returns the linked trace ID, or ``""`` when no link applies.
    """
    sid = (session_id or "").strip()
    wid = (workspace_id or "").strip()
    if not sid or not wid or is_shared_trace_id(sid):
        return ""
    target_trace = workspace_trace_id(wid)
    state = getattr(app, "state", None)
    if state is None:
        return target_trace

    try:
        links_by_session = getattr(state, "linked_shared_traces", None)
        if not isinstance(links_by_session, dict):
            links_by_session = {}
            state.linked_shared_traces = links_by_session
        session_links = links_by_session.setdefault(sid, set())
        session_links.add(target_trace)

        emitted = getattr(state, "linked_shared_trace_events", None)
        if not isinstance(emitted, set):
            emitted = set()
            state.linked_shared_trace_events = emitted
        dedupe_key = (sid, target_trace, child_id, namespace)
        if dedupe_key in emitted:
            return target_trace
        if len(emitted) >= _LINK_DEDUPE_MAX:
            emitted.clear()
        emitted.add(dedupe_key)

        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        subject: dict[str, Any] = {
            "linked_trace_id": target_trace,
            "workspace_id": wid,
        }
        if child_id:
            subject["child_id"] = child_id
        if namespace:
            subject["namespace"] = namespace

        payload: dict[str, Any] = {
            "linked_trace_id": target_trace,
            "trace_file": f"{target_trace}.semantic.jsonl",
            "workspace_id": wid,
            "reason": reason,
        }
        if child_id:
            payload["child_id"] = child_id
        if namespace:
            payload["namespace"] = namespace

        detail = f" ({namespace} {child_id})" if child_id or namespace else ""
        _emit_semantic_event(
            app,
            sid,
            TRACE_LINKED_EVENT,
            status="completed",
            summary=f"linked shared workspace trace {target_trace}{detail}",
            actor={"mechanism": "harness", "component": "trace-attribution"},
            subject=subject,
            payload=payload,
            detail_level="off",
            workspace_id=wid,
        )
    except Exception:  # noqa: BLE001 - trace linking must never break tool calls
        logger.debug(
            "shared trace link skipped sid=%r wid=%r child=%r",
            sid,
            wid,
            child_id,
            exc_info=True,
        )
    return target_trace


def link_session_to_shared_child(
    app: "FastAPI",
    session_id: str,
    child_id: str,
    *,
    namespace: str = "",
) -> str:
    """Link ``session_id`` to the workspace trace owning ``child_id``."""
    sid = (session_id or "").strip()
    if not sid or not child_id:
        return ""
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    row = sessions.get(sid) if sessions is not None else None
    workspace_id = str(getattr(row, "workspace_id", "") or "")
    if not workspace_id:
        return ""
    return link_session_to_workspace_trace(
        app,
        sid,
        workspace_id,
        child_id=child_id,
        namespace=namespace,
        reason="shared_workspace_child",
    )


def linked_trace_ids_for_session(app: "FastAPI", session_id: str) -> list[str]:
    """Return shared workspace/fleet trace IDs linked to ``session_id``.

    Includes the session's own workspace trace (so workspace-scoped boundary
    grants and shared MCP child egress are discoverable from the conversation's
    trace even after a server restart) plus any cross-workspace borrowed-fleet
    links recorded for the session (e.g. the Compute page borrowing a
    conversation's workspace fleet).
    """
    sid = (session_id or "").strip()
    if not sid or is_shared_trace_id(sid):
        return []
    state = getattr(app, "state", None)
    if state is None:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(trace_id: str) -> None:
        if trace_id and trace_id != sid and trace_id not in seen:
            seen.add(trace_id)
            found.append(trace_id)

    sessions = getattr(state, "sessions", None)
    row = sessions.get(sid) if sessions is not None else None
    wid = str(getattr(row, "workspace_id", "") or "")
    if wid:
        _add(workspace_trace_id(wid))

    links_by_session = getattr(state, "linked_shared_traces", None)
    if isinstance(links_by_session, dict):
        for target in sorted(links_by_session.get(sid) or ()):
            _add(str(target))

    return found


__all__ = [
    "SYSTEM_TRACE_ID",
    "TRACE_LINKED_EVENT",
    "WORKSPACE_SHARED_ATTRIBUTION",
    "attribute_egress",
    "is_shared_trace_id",
    "link_session_to_shared_child",
    "link_session_to_workspace_trace",
    "linked_trace_ids_for_session",
    "resolve_trace_scope",
    "workspace_trace_id",
]
