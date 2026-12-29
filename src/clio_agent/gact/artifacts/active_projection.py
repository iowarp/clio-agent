"""Active-branch projection for ``GET /v1/sessions/{sid}/artifacts?scope=active``.

Dedicated owner module (mirrors ``gact/provenance/active_projection.py``) so
``routes/artifacts.py`` stays a thin HTTP boundary.

``scope=active`` projects session artifact listings onto the authoritative active
conversation branch resolved by :mod:`clio_agent.gact.session_export_active`
(reusing ``resolve_active_branch(..., for_export=True)``,
``is_descendant_active_for_parent``, ``is_peer_continuation``,
``_export_clear_boundary``, and ``assignment_rewind.excluded_follow_ups``).

Guarantees:
* Unscoped / ``scope=durable`` requests are untouched; stored registry records,
  audit journals, and workspace files on disk are never mutated.
* Returned :class:`~clio_schemas.ArtifactRecord` objects are fresh projected
  copies whose ``versions``, ``head`` (``latest_version`` / ``head_artifact_id``),
  and ``aliases`` (including repointing ``"latest"``) reflect only active-branch
  versions.
* Filtering happens BEFORE pagination so ``count``, ``limit``, ``before``, and
  ``next_cursor`` are authoritative for the active branch.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clio_schemas import ArtifactRecord

from clio_agent.errors import ClioError
from clio_agent.gact.artifacts.records import ArtifactVersion
from clio_agent.gact.artifacts.registry import ARTIFACT_USED_EVENT, ArtifactRegistry
from clio_agent.gact.routes.session_a2ui_preservation import PRESERVATION_MARKER
from clio_agent.gact.session_descendants import (
    AGENT_TASK_ATTRIBUTION,
    SessionDescendant,
    descendant_walk,
)
from clio_agent.gact.session_export_active import (
    ActiveBranchScope,
    _authoritative_child_links,
    _export_clear_boundary,
    artifact_version_is_discarded,
    extract_message_call_ids,
    is_descendant_active_for_parent,
    is_peer_continuation,
    resolve_active_branch,
    scope_discarded_artifact_ids,
    scope_discarded_turn_ids,
)
from clio_agent.gact.sessions import session_clear_stamp, session_rollback_stamp
from clio_agent.gact.transcript_file import file_transcript_enabled

if TYPE_CHECKING:
    from fastapi import FastAPI


@dataclass(frozen=True)
class ActiveArtifactTree:
    """Resolved active-branch scopes and exclusion sets for one session tree."""

    root_sid: str
    active_child_ids: tuple[str, ...]
    scopes: Mapping[str, ActiveBranchScope]
    discarded_sessions: frozenset[str]
    clear_cutoffs: Mapping[str, float | None]
    discarded_artifact_ids: frozenset[str]
    discarded_calls_by_sid: Mapping[str, frozenset[str]]
    all_discarded_calls: frozenset[str]
    discarded_turns_by_sid: Mapping[str, frozenset[str]]
    all_discarded_turns: frozenset[str]
    active_used_ids_by_sid: Mapping[str, frozenset[str]]
    discarded_used_ids_by_sid: Mapping[str, frozenset[str]]


@dataclass(frozen=True)
class ActiveArtifactProjection:
    """Projected active-branch records ready for pagination and wire rendering."""

    child_ids: list[str]
    allowed_session_ids: set[str]
    produced_records: list[ArtifactRecord]
    used_records: list[ArtifactRecord]


def _session_message_dicts(
    app: "FastAPI",
    sid: str,
    excluded_turn_ids: frozenset[str],
) -> list[dict[str, Any]]:
    """Load session messages with durable file-store fallback on cold ARC error."""
    try:
        rows = app.state.messages.get(sid, ())
    except ClioError:
        store = getattr(app.state, "message_store", None)
        if not file_transcript_enabled(app) or store is None:
            raise
        loaded = store.load_session(sid)
        if loaded is None:
            raise
        rows = loaded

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


def _event_artifact_ids(
    events: Sequence[Mapping[str, Any]],
    *,
    event_types: Collection[str],
) -> frozenset[str]:
    """Collect ``artifact_id`` values from semantic events matching ``event_types``."""
    found: set[str] = set()
    for ev in events:
        etype = str(ev.get("event_type") or ev.get("type") or "")
        if etype not in event_types:
            continue
        payload = ev.get("payload")
        subject = ev.get("subject")
        aid = ""
        if isinstance(payload, Mapping):
            aid = str(payload.get("artifact_id") or "")
        if not aid and isinstance(subject, Mapping):
            aid = str(subject.get("artifact_id") or "")
        if aid:
            found.add(aid)
    return frozenset(found)


def _session_workspace_id(app: "FastAPI", sid: str) -> str | None:
    sessions = getattr(app.state, "sessions", None)
    session = sessions.get(sid) if sessions is not None else None
    if session is None:
        return None
    wid = getattr(session, "workspace_id", None)
    return str(wid) if wid else None


def _unmodified_scope(sid: str) -> ActiveBranchScope:
    """Lightweight active-branch scope for a session proven to have no discarded history."""
    return ActiveBranchScope(
        session_id=sid,
        has_discarded_history=False,
        retained_message_ids=frozenset(),
        retained_turn_ids=frozenset(),
        retained_call_ids=frozenset(),
        discarded_message_ids=frozenset(),
        discarded_turn_ids=frozenset(),
        discarded_call_ids=frozenset(),
        active_permission_ids=frozenset(),
        discarded_permission_ids=frozenset(),
        active_call_signatures=frozenset(),
        discarded_call_signatures=frozenset(),
        active_turn_windows=(),
        discarded_turn_windows=(),
        active_events=(),
        discarded_events=(),
        ambiguous_issues=(),
    )


def _is_session_provably_unmodified(
    app: "FastAPI",
    sid: str,
    session: Any,
    *,
    excluded: Any,
    candidate_versions: Sequence[ArtifactVersion],
    direct_children: Sequence[SessionDescendant],
    has_raw_used: bool,
) -> bool:
    """Return ``True`` when lightweight in-memory checks prove no trace scan is needed.

    Fast-path criteria (any uncertainty returns ``False`` and runs full
    ``resolve_active_branch(..., for_export=True)``):
    * Session metadata carries neither rollback nor ``/clear`` stamps.
    * Parent has no excluded follow-ups targeting this session.
    * If the session has no candidate versions, no active-check direct children,
      and no ``used`` artifact references, nothing can be discarded regardless
      of message history.
    * Otherwise, in-memory messages load cleanly, are non-empty, contain no
      legacy preservation carrier, and contain every ``turn_id`` / ``call_id``
      referenced by candidate versions and every ``parent_turn_id`` /
      ``invocation_id`` referenced by ``AGENT_TASK_ATTRIBUTION`` direct children.
    """
    if session is None:
        return False
    if session_rollback_stamp(session) is not None or session_clear_stamp(session) is not None:
        return False
    if excluded is not None and (excluded.turn_ids or excluded.mail_ids):
        return False

    task_children = [item for item in direct_children if item.attribution == AGENT_TASK_ATTRIBUTION]
    if not candidate_versions and not task_children and not has_raw_used:
        return True

    try:
        raw_messages = app.state.messages.get(sid, ())
    except ClioError:
        return False
    if not raw_messages:
        return False

    live_turn_ids: set[str] = set()
    for msg in raw_messages:
        meta = msg.get("metadata") if isinstance(msg, Mapping) else getattr(msg, "metadata", None)
        if isinstance(meta, Mapping) and meta.get("synthetic") == PRESERVATION_MARKER:
            return False
        tid = msg.get("turn_id") if isinstance(msg, Mapping) else getattr(msg, "turn_id", None)
        if isinstance(tid, str) and tid:
            live_turn_ids.add(tid)

    live_call_ids: set[str] | None = None

    def _call_ids() -> set[str]:
        nonlocal live_call_ids
        if live_call_ids is None:
            live_call_ids = extract_message_call_ids(sid, raw_messages)
        return live_call_ids

    for version in candidate_versions:
        producer = version.producer or {}
        tid = str(producer.get("turn_id") or "")
        cid = str(producer.get("call_id") or "")
        if tid and tid not in live_turn_ids:
            return False
        if cid and cid not in _call_ids():
            return False

    for child in task_children:
        _, parent_turn_ids, invocation_ids = _authoritative_child_links(app, child)
        if parent_turn_ids and not (parent_turn_ids & live_turn_ids):
            return False
        if invocation_ids and not (invocation_ids & (live_turn_ids | _call_ids())):
            return False

    return True


def _resolve_session_scope(
    app: "FastAPI",
    sid: str,
    session: Any,
    *,
    excluded: Any,
    candidate_versions: Sequence[ArtifactVersion],
    direct_children: Sequence[SessionDescendant],
    has_raw_used: bool,
) -> tuple[ActiveBranchScope, dict[str, Any] | None, float | None]:
    """Resolve one session's active scope, skipping trace reads when provably clean."""
    if _is_session_provably_unmodified(
        app,
        sid,
        session,
        excluded=excluded,
        candidate_versions=candidate_versions,
        direct_children=direct_children,
        has_raw_used=has_raw_used,
    ):
        return _unmodified_scope(sid), None, None

    from clio_agent.gact.session_export import _events  # noqa: PLC0415

    excluded_tids = frozenset(excluded.turn_ids) if excluded else frozenset()
    messages = _session_message_dicts(app, sid, excluded_tids)
    raw_events, _ = _events(app, sid)
    cutoff, _ = _export_clear_boundary(session, raw_events)
    scope = resolve_active_branch(
        app,
        sid,
        session=session,
        messages=messages,
        raw_events=raw_events,
        excluded=excluded,
        for_export=True,
    )
    return scope, {"messages": messages}, cutoff


def _index_candidate_versions(
    records: Sequence[ArtifactRecord],
    candidate_sids: Collection[str],
) -> dict[str, list[ArtifactVersion]]:
    """Group candidate ``ArtifactVersion`` rows by producing ``session_id``."""
    by_sid: dict[str, list[ArtifactVersion]] = {}
    for record in records:
        for version in record.versions:
            producer_sid = str((version.producer or {}).get("session_id") or "")
            if producer_sid and producer_sid in candidate_sids:
                by_sid.setdefault(producer_sid, []).append(version)
    return by_sid


def resolve_active_artifact_tree(
    app: "FastAPI",
    sid: str,
    *,
    include_children: bool = True,
    include_used: bool = True,
    registry: ArtifactRegistry | None = None,
    candidate_versions_by_sid: Mapping[str, Sequence[ArtifactVersion]] | None = None,
    walk: Sequence[SessionDescendant] | None = None,
) -> ActiveArtifactTree:
    """Resolve active scopes, excluded descendants, and per-session discard sets.

    Avoids unconditional trace flushes and full-history scans for sessions
    proven unmodified by lightweight metadata + in-memory checks, while running
    full ``resolve_active_branch(..., for_export=True)`` whenever rollback,
    ``/clear``, excluded follow-ups, or any uncertain signal is present.
    """
    sessions = getattr(app.state, "sessions", {})
    root_session = sessions.get(sid)

    if walk is None and include_children:
        walk, _ = descendant_walk(app, sid)
    walk_items: Sequence[SessionDescendant] = walk or ()

    direct_children_by_parent: dict[str, list[SessionDescendant]] = {}
    for item in walk_items:
        direct_children_by_parent.setdefault(item.parent_session_id, []).append(item)

    versions_map = candidate_versions_by_sid or {}
    root_has_used = bool(
        include_used and registry is not None and registry.used_artifact_ids_for_session(sid)
    )
    root_scope, root_row, root_cutoff = _resolve_session_scope(
        app,
        sid,
        root_session,
        excluded=None,
        candidate_versions=versions_map.get(sid, ()),
        direct_children=direct_children_by_parent.get(sid, ()),
        has_raw_used=root_has_used,
    )

    scopes: dict[str, ActiveBranchScope] = {sid: root_scope}
    retained_rows: dict[str, dict[str, Any]] = {}
    if root_row is not None:
        retained_rows[sid] = root_row
    clear_cutoffs: dict[str, float | None] = {sid: root_cutoff}
    discarded_sessions: set[str] = set()
    excluded_subtrees: set[str] = set()
    active_child_ids: list[str] = []

    # When include_children=False, versions produced by children are already
    # excluded by allowed_session_ids={sid}; we only need discarded descendant
    # IDs if root itself has discarded history and actively used artifacts
    # could have originated in a discarded child.
    need_descendants = include_children or (root_has_used and root_scope.has_discarded_history)
    if need_descendants:
        if walk is None and not include_children:
            walk_items, _ = descendant_walk(app, sid)
            for item in walk_items:
                direct_children_by_parent.setdefault(item.parent_session_id, []).append(item)

        for item in walk_items:
            if item.parent_session_id in discarded_sessions:
                discarded_sessions.add(item.session_id)
                continue
            if item.parent_session_id in excluded_subtrees:
                excluded_subtrees.add(item.session_id)
                continue
            parent_scope = scopes.get(item.parent_session_id)
            if (
                parent_scope is not None
                and parent_scope.has_discarded_history
                and not is_descendant_active_for_parent(
                    app, item, parent_scope, retained_rows.get(item.parent_session_id)
                )
            ):
                discarded_sessions.add(item.session_id)
                continue
            child_session = sessions.get(item.session_id)
            if child_session is None:
                # Match session_export.build_transcript_with_scopes: keep the
                # missing session itself out, fail closed on unavailable
                # non-task edges (e.g. recovery copies), and let durable task
                # edges continue walking to retained descendants.
                if not item.task_id:
                    excluded_subtrees.add(item.session_id)
                continue
            if is_peer_continuation(child_session):
                excluded_subtrees.add(item.session_id)
                continue

            excluded = None
            if item.task_id and parent_scope is not None and parent_scope.has_discarded_history:
                from clio_agent.gact.assignment_rewind import excluded_follow_ups  # noqa: PLC0415

                excluded = excluded_follow_ups(
                    app.state.task_history,
                    item.parent_session_id,
                    item.session_id,
                    parent_scope.discarded_turn_ids
                    | parent_scope.unobserved_discarded_turn_ids
                    | parent_scope.discarded_call_ids
                    | parent_scope.discarded_message_ids,
                )
            child_has_used = bool(
                include_children
                and include_used
                and registry is not None
                and registry.used_artifact_ids_for_session(item.session_id)
            )
            child_scope, child_row, child_cutoff = _resolve_session_scope(
                app,
                item.session_id,
                child_session,
                excluded=excluded,
                candidate_versions=versions_map.get(item.session_id, ()),
                direct_children=direct_children_by_parent.get(item.session_id, ()),
                has_raw_used=child_has_used,
            )
            scopes[item.session_id] = child_scope
            if child_row is not None:
                retained_rows[item.session_id] = child_row
            clear_cutoffs[item.session_id] = child_cutoff
            if include_children:
                active_child_ids.append(item.session_id)

    return build_active_artifact_tree_from_scopes(
        sid,
        scopes,
        discarded_sessions=discarded_sessions,
        clear_cutoffs=clear_cutoffs,
        active_child_ids=active_child_ids,
    )


def build_active_artifact_tree_from_scopes(
    root_sid: str,
    scopes: Mapping[str, ActiveBranchScope],
    *,
    discarded_sessions: Collection[str] = (),
    clear_cutoffs: Mapping[str, float | None] | None = None,
    active_child_ids: Collection[str] = (),
    extra_discarded_artifact_ids: Collection[str] = (),
) -> ActiveArtifactTree:
    """Fold already-resolved family scopes and excluded sessions into an ``ActiveArtifactTree``."""
    discarded_artifact_ids: set[str] = set(extra_discarded_artifact_ids)
    discarded_calls_by_sid: dict[str, frozenset[str]] = {}
    all_discarded_calls: set[str] = set()
    discarded_turns_by_sid: dict[str, frozenset[str]] = {}
    all_discarded_turns: set[str] = set()
    active_used_ids_by_sid: dict[str, frozenset[str]] = {}
    discarded_used_ids_by_sid: dict[str, frozenset[str]] = {}
    resolved_cutoffs: dict[str, float | None] = (
        dict(clear_cutoffs)
        if clear_cutoffs is not None
        else {s: sc.clear_cutoff for s, sc in scopes.items() if sc.clear_cutoff is not None}
    )

    for s, sc in scopes.items():
        if not sc.has_discarded_history:
            continue
        discarded_artifact_ids.update(scope_discarded_artifact_ids(sc))

        if sc.discarded_call_ids:
            discarded_calls_by_sid[s] = sc.discarded_call_ids
            all_discarded_calls.update(sc.discarded_call_ids)
        turns = scope_discarded_turn_ids(sc)
        if turns:
            discarded_turns_by_sid[s] = turns
            all_discarded_turns.update(turns)

        active_used = _event_artifact_ids(sc.active_events, event_types=(ARTIFACT_USED_EVENT,))
        discarded_used = _event_artifact_ids(
            sc.discarded_events, event_types=(ARTIFACT_USED_EVENT,)
        )
        active_used_ids_by_sid[s] = active_used
        discarded_used_ids_by_sid[s] = discarded_used

    return ActiveArtifactTree(
        root_sid=root_sid,
        active_child_ids=tuple(active_child_ids),
        scopes=dict(scopes),
        discarded_sessions=frozenset(discarded_sessions),
        clear_cutoffs=resolved_cutoffs,
        discarded_artifact_ids=frozenset(discarded_artifact_ids),
        discarded_calls_by_sid=discarded_calls_by_sid,
        all_discarded_calls=frozenset(all_discarded_calls),
        discarded_turns_by_sid=discarded_turns_by_sid,
        all_discarded_turns=frozenset(all_discarded_turns),
        active_used_ids_by_sid=active_used_ids_by_sid,
        discarded_used_ids_by_sid=discarded_used_ids_by_sid,
    )


def project_session_artifact_index_active(
    registry: ArtifactRegistry,
    workspace_id: str,
    session_id: str,
    tree: ActiveArtifactTree,
) -> dict[str, Any]:
    """Build ``session_id``'s bounded badge index from the active family projection.

    Preserves per-session membership (only workspace records with at least one
    active version produced by ``session_id``), retained successor head versions
    (such as a retained child's later active version on a shared artifact), and
    exact ``build_session_index`` summary/index semantics without mutating the
    append-only registry or stored audit metadata.
    """
    from clio_agent.gact.artifacts.registry_index import format_session_index  # noqa: PLC0415

    kept: list[tuple[str, ArtifactVersion]] = []
    for record in registry.list_for_workspace(workspace_id):
        projected = _project_record(record, tree)
        if projected is None:
            continue
        if not any(
            str((version.producer or {}).get("session_id") or "") == session_id
            for version in projected.versions
        ):
            continue
        head = max(
            projected.versions,
            key=lambda version: (version.version, version.created_at),
        )
        kept.append((projected.name, head))
    return format_session_index(kept)


def _version_is_discarded(version: ArtifactVersion, tree: ActiveArtifactTree) -> bool:
    """Return whether ``version`` belongs to a discarded branch or pre-clear history."""
    producer_sid = str((version.producer or {}).get("session_id") or "")
    if producer_sid and producer_sid not in tree.discarded_sessions:
        scope = tree.scopes.get(producer_sid)
        if scope is None or not scope.has_discarded_history:
            return version.artifact_id in tree.discarded_artifact_ids
    return artifact_version_is_discarded(
        version,
        discarded_artifact_ids=tree.discarded_artifact_ids,
        discarded_calls_by_sid=tree.discarded_calls_by_sid,
        all_discarded_calls=tree.all_discarded_calls,
        discarded_turns_by_sid=tree.discarded_turns_by_sid,
        all_discarded_turns=tree.all_discarded_turns,
        excluded_sessions=tree.discarded_sessions,
        clear_cutoffs=tree.clear_cutoffs,
    )


def _project_record(
    record: ArtifactRecord,
    tree: ActiveArtifactTree,
    *,
    allowed_producer_sids: Collection[str] | None = None,
    allowed_artifact_ids: Collection[str] | None = None,
) -> ArtifactRecord | None:
    """Return a non-mutating active-branch copy of ``record``, or ``None`` if empty.

    ``allowed_producer_sids`` restricts produced ``artifacts`` to active versions
    written by the requested session (and active children when
    ``include_children=True``), so a newer version written by an unrelated
    workspace session cannot become the current head by name alone.
    ``allowed_artifact_ids`` restricts ``used`` records to the specific active
    versions used by the session tree for the same reason.
    """
    kept_versions: list[ArtifactVersion] = []
    for version in record.versions:
        if _version_is_discarded(version, tree):
            continue
        if allowed_producer_sids is not None:
            producer_sid = str((version.producer or {}).get("session_id") or "")
            if producer_sid not in allowed_producer_sids:
                continue
        if allowed_artifact_ids is not None and version.artifact_id not in allowed_artifact_ids:
            continue
        kept_versions.append(version)
    if not kept_versions:
        return None
    kept_versions.sort(key=lambda item: item.version)
    kept_numbers = {v.version for v in kept_versions}
    projected_aliases: dict[str, int] = {
        alias: ver_num
        for alias, ver_num in record.aliases.items()
        if alias != "latest" and ver_num in kept_numbers
    }
    if "latest" in record.aliases:
        projected_aliases["latest"] = kept_versions[-1].version
    return ArtifactRecord(
        workspace_id=record.workspace_id,
        name=record.name,
        versions=kept_versions,
        aliases=projected_aliases,
    )


def _active_used_ids_for_session(
    sid: str,
    raw_used: Collection[str],
    tree: ActiveArtifactTree,
) -> set[str]:
    """Filter ``registry.used_artifact_ids_for_session(sid)`` to active uses."""
    if not raw_used:
        return set()
    scope = tree.scopes.get(sid)
    if scope is None or not scope.has_discarded_history:
        return set(raw_used)

    active_used = tree.active_used_ids_by_sid.get(sid, frozenset())
    discarded_used = tree.discarded_used_ids_by_sid.get(sid, frozenset())
    cutoff = tree.clear_cutoffs.get(sid)
    cleared_empty = cutoff is not None and not scope.retained_turn_ids and not active_used

    kept: set[str] = set()
    for aid in raw_used:
        if aid in active_used:
            kept.add(aid)
        elif aid in discarded_used:
            continue
        elif cleared_empty:
            continue
        else:
            kept.add(aid)
    return kept


def project_session_artifacts_active(
    app: "FastAPI",
    sid: str,
    *,
    workspace_id: str,
    registry: ArtifactRegistry,
    include_children: bool,
    include_used: bool,
) -> ActiveArtifactProjection:
    """Project a session's produced and used artifacts onto the active branch."""
    walk: list[SessionDescendant] | None = None
    candidate_workspaces = [workspace_id]
    candidate_sids = {sid}
    if include_children:
        walk, _ = descendant_walk(app, sid)
        for item in walk:
            candidate_sids.add(item.session_id)
            child_ws = _session_workspace_id(app, item.session_id)
            if child_ws and child_ws not in candidate_workspaces:
                candidate_workspaces.append(child_ws)

    records_by_ws: dict[str, list[ArtifactRecord]] = {
        ws: registry.list_for_workspace(ws) for ws in candidate_workspaces
    }
    candidate_records: list[ArtifactRecord] = []
    seen_candidate: set[tuple[str, str]] = set()
    for ws in candidate_workspaces:
        for record in records_by_ws[ws]:
            key = (record.workspace_id, record.name)
            if key not in seen_candidate:
                seen_candidate.add(key)
                candidate_records.append(record)
    candidate_versions_by_sid = _index_candidate_versions(candidate_records, candidate_sids)

    tree = resolve_active_artifact_tree(
        app,
        sid,
        include_children=include_children,
        include_used=include_used,
        registry=registry,
        candidate_versions_by_sid=candidate_versions_by_sid,
        walk=walk,
    )
    child_ids = list(tree.active_child_ids) if include_children else []

    active_workspaces = [workspace_id]
    for child in child_ids:
        child_ws = _session_workspace_id(app, child)
        if child_ws and child_ws not in active_workspaces:
            active_workspaces.append(child_ws)

    raw_records: list[ArtifactRecord] = []
    seen_records: set[tuple[str, str]] = set()
    for ws in active_workspaces:
        ws_records = records_by_ws[ws] if ws in records_by_ws else registry.list_for_workspace(ws)
        for record in ws_records:
            key = (record.workspace_id, record.name)
            if key not in seen_records:
                seen_records.add(key)
                raw_records.append(record)

    allowed_session_ids = {sid, *child_ids}
    produced_records: list[ArtifactRecord] = []
    for record in raw_records:
        projected = _project_record(
            record,
            tree,
            allowed_producer_sids=allowed_session_ids,
        )
        if projected is not None:
            produced_records.append(projected)

    used_records: list[ArtifactRecord] = []
    if include_used:
        produced_keys = {(r.workspace_id, r.name) for r in produced_records}
        active_used_ids: set[str] = set()
        for scope_sid in allowed_session_ids:
            raw_used = registry.used_artifact_ids_for_session(scope_sid)
            active_used_ids |= _active_used_ids_for_session(scope_sid, raw_used, tree)

        seen_used_keys: set[tuple[str, str]] = set()
        for artifact_id in active_used_ids:
            found = registry.get_by_artifact_id(artifact_id)
            if found is None:
                continue
            used_record, used_version = found
            if _version_is_discarded(used_version, tree):
                continue
            projected_used = _project_record(
                used_record,
                tree,
                allowed_artifact_ids=active_used_ids,
            )
            if projected_used is None:
                continue
            key = (projected_used.workspace_id, projected_used.name)
            if key in produced_keys or key in seen_used_keys:
                continue
            seen_used_keys.add(key)
            used_records.append(projected_used)
        used_records.sort(key=lambda r: (r.workspace_id, r.name))

    return ActiveArtifactProjection(
        child_ids=child_ids,
        allowed_session_ids=allowed_session_ids,
        produced_records=produced_records,
        used_records=used_records,
    )
