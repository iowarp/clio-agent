"""Active-branch read projection for ``GET /v1/sessions/{sid}/provenance/execution``.

The default execution-provenance endpoint (``scope=audit``) exposes the complete
append-only audit timeline. Callers that render current session activity (such as
Workbench Activity) pass ``scope=active`` to read the exact active branch after
rewind, undo, message deletion, or ``/clear``.

This module reuses :mod:`clio_agent.gact.session_export_active` rather than
duplicating branch classification or relying on UI heuristics:

* underlying append-only journals and the default audit view are never mutated;
* discarded turns, rolled-back control spans (``session.rollback`` and direct
  rollback-guard permissions), pre-``/clear`` spans, and child sessions spawned
  exclusively by discarded turns are excluded;
* retained turns, legitimate/recovery children, user forks, and new post-rewind
  or post-``/clear`` activity are preserved;
* a deterministic ``branch_epoch`` (covering branch-mutation state only) is
  embedded in the opaque cursor so normal turns stay incremental
  (``delta: true``) while any rewind, ``/clear``, or recovery forces a fresh
  ETag (no stale ``304``) and resets stale cursors (``delta: false``,
  ``cursor_reset: true``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pydantic_core

from clio_agent.gact.provenance.child_projection import project_child_execution
from clio_agent.gact.provenance.normalization import normalize_semantic_events
from clio_agent.gact.routes.interactions import recorded_session_interactions
from clio_agent.gact.semantic_trace_file import JOURNAL_SEQ
from clio_agent.gact.session_descendants import descendant_walk
from clio_agent.gact.session_export_active import (
    ActiveBranchScope,
    _event_call_ids,
    _event_permission_id,
    _event_ts,
    _export_clear_boundary,
    filter_session_interactions,
    is_descendant_active_for_parent,
    is_peer_continuation,
    resolve_active_branch,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

EventsLoader = Callable[[str], tuple[list[dict[str, Any]], list[dict[str, str]]]]


@dataclass(frozen=True)
class ActiveProvenanceTree:
    """Resolved active-branch scopes, events, and lineage exclusions for one session tree."""

    scopes: dict[str, ActiveBranchScope]
    excluded_sessions: frozenset[str]
    active_events: list[dict[str, Any]]
    degradations: list[dict[str, str]]
    branch_epoch: str


def parse_active_cursor(raw_cursor: str | None) -> tuple[str | None, int | None, bool]:
    """Parse an opaque ``scope=active`` cursor into ``(epoch, seq, valid)``.

    Accepts either ``"<epoch>:<seq>"`` (current format) or a bare unsigned
    integer ``"<seq>"`` (legacy audit cursor, which will force a clean reset on
    the first ``scope=active`` request). Returns ``(None, None, False)`` for
    malformed values.
    """
    if raw_cursor is None or not raw_cursor.strip():
        return None, None, True
    token = raw_cursor.strip()
    if ":" in token:
        epoch, sep, seq_str = token.partition(":")
        if sep and epoch and seq_str.isdigit() and all(ch.isalnum() or ch in "_-" for ch in epoch):
            return epoch, int(seq_str), True
        return None, None, False
    if token.isdigit():
        return "", int(token), True
    return None, None, False


def fast_active_etag_state(
    app: "FastAPI",
    sid: str,
    *,
    include_children: bool,
) -> list[Any]:
    """Cheap branch + message-identity fingerprint for ``scope=active`` ETag checks.

    Changes immediately on any rewind, message deletion, ``/clear``, recovery,
    or descendant change—even if no journal file grew—so conditional polls never
    return a stale ``304 Not Modified``.
    """
    session_ids = [sid]
    if include_children:
        walk, _ = descendant_walk(app, sid)
        session_ids.extend(item.session_id for item in walk)
    rows: list[Any] = []
    sessions = getattr(app.state, "sessions", {})
    messages_store = getattr(app.state, "messages", {})
    for s in session_ids:
        sess = sessions.get(s)
        meta = getattr(sess, "metadata", None) if sess is not None else None
        meta_map = meta if isinstance(meta, Mapping) else {}
        msgs = messages_store.get(s, ())
        msg_ids = [str(getattr(m, "id", "") or "") for m in msgs]
        rollback_history = meta_map.get("rollback_history")
        rb_count = len(rollback_history) if isinstance(rollback_history, list) else 0
        last_rb = meta_map.get("last_rollback")
        rows.append(
            [
                s,
                str(meta_map.get("transcript_cleared_at") or ""),
                rb_count,
                last_rb if isinstance(last_rb, Mapping) else None,
                msg_ids,
            ]
        )
    return rows


def _write_order(event: Mapping[str, Any]) -> tuple[int, float]:
    stamp = event.get(JOURNAL_SEQ)
    if isinstance(stamp, int):
        return (1, float(stamp))
    try:
        return (0, datetime.fromisoformat(str(event.get("occurred_at") or "")).timestamp())
    except ValueError:
        return (0, 0.0)


def _session_message_dicts(
    app: "FastAPI", sid: str, excluded_turn_ids: frozenset[str]
) -> list[dict[str, Any]]:
    rows = app.state.messages.get(sid, ())
    out: list[dict[str, Any]] = []
    for msg in rows:
        tid = getattr(msg, "turn_id", None)
        if excluded_turn_ids and tid in excluded_turn_ids:
            continue
        if hasattr(msg, "model_dump"):
            out.append(msg.model_dump(mode="json", exclude_none=True))
        elif isinstance(msg, Mapping):
            out.append(dict(msg))
    return out


def _is_clear_control_event(event: Mapping[str, Any]) -> bool:
    etype = str(event.get("event_type") or "")
    if not etype.startswith("command.invocation."):
        return False
    payload = event.get("payload")
    return isinstance(payload, Mapping) and payload.get("handler") == "clear"


def _active_events_for_scope(
    app: "FastAPI",
    sid: str,
    scope: ActiveBranchScope,
) -> list[dict[str, Any]]:
    events = [ev for ev in scope.active_events if not _is_clear_control_event(ev)]
    raw_interactions = recorded_session_interactions(app, sid)
    _, _, excluded_interaction_ids = filter_session_interactions(scope, raw_interactions)
    if excluded_interaction_ids:
        events = [
            ev
            for ev in events
            if not (
                str(ev.get("event_type") or "") in ("permission.requested", "permission.resolved")
                and _event_permission_id(ev) in excluded_interaction_ids
            )
        ]
    return events


def _compute_branch_epoch(
    app: "FastAPI",
    scopes: Mapping[str, ActiveBranchScope],
    excluded_sessions: frozenset[str],
    clear_markers: Mapping[str, tuple[float | None, int, str]],
) -> str:
    """Hash branch-mutation state only (constant across normal new turns)."""
    sessions = getattr(app.state, "sessions", {})
    basis: list[Any] = [sorted(excluded_sessions)]
    for s in sorted(scopes):
        sc = scopes[s]
        sess = sessions.get(s)
        meta = getattr(sess, "metadata", None) if sess is not None else None
        meta_map = meta if isinstance(meta, Mapping) else {}
        rb = meta_map.get("rollback_history")
        rb_count = len(rb) if isinstance(rb, list) else 0
        cutoff, receipt_idx, receipt_id = clear_markers.get(s, (None, -1, ""))
        transcript_cleared_at = str(meta_map.get("transcript_cleared_at") or "")
        if not (
            sc.has_discarded_history
            or transcript_cleared_at
            or cutoff is not None
            or receipt_idx >= 0
            or receipt_id
            or rb_count > 0
        ):
            continue
        basis.append(
            [
                s,
                sorted(sc.discarded_message_ids),
                sorted(sc.discarded_turn_ids),
                sorted(sc.discarded_call_ids),
                sorted(sc.discarded_task_handles),
                transcript_cleared_at,
                cutoff,
                receipt_idx,
                receipt_id,
                rb_count,
            ]
        )
    digest = hashlib.sha256(pydantic_core.to_json(basis)).hexdigest()
    return digest[:12]


def _filter_shared_trace_events(
    events: Sequence[dict[str, Any]],
    *,
    root_scope: ActiveBranchScope,
    root_clear_cutoff: float | None,
) -> list[dict[str, Any]]:
    """Keep shared workspace/fleet events that do not belong to discarded or cleared turns."""
    if not root_scope.has_discarded_history and root_clear_cutoff is None:
        return list(events)
    kept: list[dict[str, Any]] = []
    for ev in events:
        if root_clear_cutoff is not None:
            ts = _event_ts(ev)
            if ts is not None and ts < root_clear_cutoff:
                continue
        tid = str(ev.get("turn_id") or "")
        if tid and tid in root_scope.discarded_turn_ids:
            continue
        cids = _event_call_ids(ev)
        if cids and cids <= root_scope.discarded_call_ids:
            continue
        kept.append(ev)
    return kept


def resolve_active_provenance_tree(
    app: "FastAPI",
    sid: str,
    *,
    include_children: bool,
    shared_trace_ids: Sequence[str],
    events_loader: EventsLoader,
) -> ActiveProvenanceTree:
    """Resolve active scopes, excluded descendants, active events, and ``branch_epoch``."""
    root_session = app.state.sessions.get(sid)
    root_messages = _session_message_dicts(app, sid, frozenset())
    root_raw_events, degradations = events_loader(sid)
    root_cutoff, root_receipt_idx = _export_clear_boundary(root_session, root_raw_events)
    root_receipt_id = (
        str(root_raw_events[root_receipt_idx].get("event_id") or "")
        if 0 <= root_receipt_idx < len(root_raw_events)
        else ""
    )
    root_scope = resolve_active_branch(
        app,
        sid,
        session=root_session,
        messages=root_messages,
        raw_events=root_raw_events,
        for_export=True,
    )

    scopes: dict[str, ActiveBranchScope] = {sid: root_scope}
    retained_rows: dict[str, dict[str, Any]] = {sid: {"messages": root_messages}}
    clear_markers: dict[str, tuple[float | None, int, str]] = {
        sid: (root_cutoff, root_receipt_idx, root_receipt_id)
    }
    excluded_sessions: set[str] = set()
    active_events: list[dict[str, Any]] = _active_events_for_scope(app, sid, root_scope)
    all_degradations: list[dict[str, str]] = list(degradations)

    if include_children:
        walk, _ = descendant_walk(app, sid)
        for item in walk:
            if item.parent_session_id in excluded_sessions:
                excluded_sessions.add(item.session_id)
                continue
            parent_scope = scopes.get(item.parent_session_id)
            if parent_scope is not None and not is_descendant_active_for_parent(
                app, item, parent_scope, retained_rows.get(item.parent_session_id)
            ):
                excluded_sessions.add(item.session_id)
                continue
            child_session = app.state.sessions.get(item.session_id)
            if child_session is None:
                if not item.task_id:
                    excluded_sessions.add(item.session_id)
                continue
            if is_peer_continuation(child_session):
                excluded_sessions.add(item.session_id)
                continue
            excluded = None
            if item.task_id and parent_scope and parent_scope.has_discarded_history:
                from clio_agent.gact.assignment_rewind import excluded_follow_ups  # noqa: PLC0415

                excluded = excluded_follow_ups(
                    app.state.task_history,
                    item.parent_session_id,
                    item.session_id,
                    parent_scope.discarded_turn_ids
                    | parent_scope.discarded_call_ids
                    | parent_scope.discarded_message_ids,
                )
            excluded_tids = frozenset(excluded.turn_ids) if excluded else frozenset()
            child_messages = _session_message_dicts(app, item.session_id, excluded_tids)
            child_raw_events, child_deg = events_loader(item.session_id)
            all_degradations.extend(child_deg)
            child_cutoff, child_receipt_idx = _export_clear_boundary(
                child_session, child_raw_events
            )
            child_receipt_id = (
                str(child_raw_events[child_receipt_idx].get("event_id") or "")
                if 0 <= child_receipt_idx < len(child_raw_events)
                else ""
            )
            child_scope = resolve_active_branch(
                app,
                item.session_id,
                session=child_session,
                messages=child_messages,
                raw_events=child_raw_events,
                excluded=excluded,
                for_export=True,
            )
            scopes[item.session_id] = child_scope
            retained_rows[item.session_id] = {"messages": child_messages}
            clear_markers[item.session_id] = (child_cutoff, child_receipt_idx, child_receipt_id)
            active_events.extend(_active_events_for_scope(app, item.session_id, child_scope))

    for trace_id in shared_trace_ids:
        if trace_id in scopes or trace_id in excluded_sessions:
            continue
        shared_events, shared_deg = events_loader(trace_id)
        all_degradations.extend(shared_deg)
        active_events.extend(
            _filter_shared_trace_events(
                shared_events,
                root_scope=root_scope,
                root_clear_cutoff=root_cutoff,
            )
        )

    active_events.sort(key=_write_order)
    branch_epoch = _compute_branch_epoch(app, scopes, frozenset(excluded_sessions), clear_markers)
    return ActiveProvenanceTree(
        scopes=scopes,
        excluded_sessions=frozenset(excluded_sessions),
        active_events=active_events,
        degradations=all_degradations,
        branch_epoch=branch_epoch,
    )


def build_active_native_provenance(
    app: "FastAPI",
    sid: str,
    *,
    include_children: bool,
    limit: int,
    cursor_epoch: str | None,
    cursor_seq: int | None,
    shared_trace_ids: Sequence[str],
    events_loader: EventsLoader,
) -> dict[str, Any]:
    """Build a ``scope=active`` native execution provenance response."""
    tree = resolve_active_provenance_tree(
        app,
        sid,
        include_children=include_children,
        shared_trace_ids=shared_trace_ids,
        events_loader=events_loader,
    )
    cursor_supplied = cursor_epoch is not None and cursor_seq is not None
    cursor_reset = bool(cursor_supplied and cursor_epoch != tree.branch_epoch)
    use_delta = bool(cursor_supplied and not cursor_reset)

    events = tree.active_events
    if use_delta and cursor_seq is not None:
        events = [
            ev
            for ev in events
            if not (isinstance(ev.get(JOURNAL_SEQ), int) and ev[JOURNAL_SEQ] <= cursor_seq)
        ]

    max_seq = max(
        (ev[JOURNAL_SEQ] for ev in tree.active_events if isinstance(ev.get(JOURNAL_SEQ), int)),
        default=cursor_seq if (use_delta and cursor_seq is not None) else 0,
    )
    truncated = len(events) > limit
    normalized = normalize_semantic_events(
        events[-limit:],
        provider="native",
        session_id=sid,
        limit=limit,
        truncated=truncated,
    )
    normalized["scope"] = "active"
    normalized["cursor"] = f"{tree.branch_epoch}:{max_seq}"
    normalized["delta"] = use_delta
    if cursor_reset:
        normalized["cursor_reset"] = True
    normalized["degradations"] = [
        *(normalized.get("degradations") or []),
        *tree.degradations,
    ]
    return project_child_execution(
        app,
        sid,
        normalized,
        include_children=include_children,
        excluded_session_ids=tree.excluded_sessions,
    )


def filter_provider_result_for_active_branch(
    app: "FastAPI",
    sid: str,
    result: dict[str, Any],
    *,
    include_children: bool,
    shared_trace_ids: Sequence[str],
    events_loader: EventsLoader,
    cursor_epoch: str | None,
    cursor_seq: int | None,
) -> dict[str, Any]:
    """Filter a non-native provider's execution result against the active branch."""
    tree = resolve_active_provenance_tree(
        app,
        sid,
        include_children=include_children,
        shared_trace_ids=shared_trace_ids,
        events_loader=events_loader,
    )
    active_event_ids: dict[str, set[str]] = {}
    for s, sc in tree.scopes.items():
        active_event_ids[s] = {
            str(ev.get("event_id") or "")
            for ev in _active_events_for_scope(app, s, sc)
            if ev.get("event_id")
        }

    kept_spans: list[dict[str, Any]] = []
    for raw_span in result.get("spans") or []:
        span_sid = str(raw_span.get("session_id") or sid)
        if span_sid in tree.excluded_sessions:
            continue
        scope = tree.scopes.get(span_sid)
        if scope is not None and scope.has_discarded_history:
            span_id = str(raw_span.get("id") or "")
            turn_id = str(raw_span.get("turn_id") or "")
            if turn_id and turn_id in scope.discarded_turn_ids:
                continue
            attrs = raw_span.get("attributes")
            call_id = (
                str(attrs.get("call_id") or attrs.get("tool_call_id") or "")
                if isinstance(attrs, Mapping)
                else ""
            )
            if call_id and call_id in scope.discarded_call_ids:
                continue
            ev_ids = active_event_ids.get(span_sid, set())
            if ev_ids and span_id and span_id not in ev_ids:
                continue
        kept_spans.append(dict(raw_span))

    kept_span_ids = {str(sp.get("id") or "") for sp in kept_spans}
    kept_nodes = [
        dict(node)
        for node in (result.get("nodes") or [])
        if str(node.get("session_id") or sid) not in tree.excluded_sessions
        and (
            str(node.get("kind") or "") in {"session", "task", "artifact", "interaction"}
            or str(node.get("id") or "") in kept_span_ids
        )
    ]
    kept_node_ids = {str(node.get("id") or "") for node in kept_nodes}
    kept_edges = [
        dict(edge)
        for edge in (result.get("edges") or [])
        if str(edge.get("source") or "") in kept_node_ids
        and str(edge.get("target") or "") in kept_node_ids
    ]

    cursor_supplied = cursor_epoch is not None and cursor_seq is not None
    cursor_reset = bool(cursor_supplied and cursor_epoch != tree.branch_epoch)
    filtered = dict(result)
    filtered["spans"] = kept_spans
    filtered["nodes"] = kept_nodes
    filtered["edges"] = kept_edges
    filtered["scope"] = "active"
    filtered["delta"] = False
    filtered["cursor"] = f"{tree.branch_epoch}:0"
    if cursor_reset:
        filtered["cursor_reset"] = True
    return project_child_execution(
        app,
        sid,
        filtered,
        include_children=include_children,
        excluded_session_ids=tree.excluded_sessions,
    )
