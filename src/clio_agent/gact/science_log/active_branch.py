"""Active-branch projection for the Science Log across live reads, /capture, and exports.

The Science Log stores append-only ``science.entry`` events in ARC. When a session
rewinds, undoes, deletes messages, or runs ``/clear`` — or when an export or
``/capture`` excludes a discarded child session — entries written by discarded calls
or excluded branches must disappear from the active study view along with any
downstream entries (statuses, links, stops, derived superseded records, observations,
or conclusions) that depend on them. The underlying append-only ARC events remain
untouched.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio_agent.gact.session_export_active import ActiveBranchScope


def _parse_iso_ts(raw: Any) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _base_invocation(entry: Mapping[str, Any]) -> str:
    inv = str(entry.get("invocation") or "").strip()
    if not inv or inv.startswith("derived:"):
        return ""
    if inv.endswith(":stop"):
        return inv[:-5]
    return inv


def _derived_superseded_ids(entry: Mapping[str, Any]) -> tuple[str, str] | None:
    inv = str(entry.get("invocation") or "").strip()
    prefix = "derived:check_superseded:"
    if not inv.startswith(prefix):
        return None
    rest = inv[len(prefix) :]
    old_id, sep, new_id = rest.partition(":")
    if not sep or not old_id or not new_id:
        return None
    return old_id, new_id


def _entry_cited_calls(entry: Mapping[str, Any]) -> set[str]:
    calls: set[str] = set()
    fields = entry.get("fields")
    if not isinstance(fields, Mapping):
        return calls
    if entry.get("type") == "link" and fields.get("relation") == "ran":
        target = str(fields.get("to") or "").strip()
        if target:
            calls.add(target)
    from_calls = fields.get("from_calls")
    if isinstance(from_calls, list):
        for item in from_calls:
            if isinstance(item, str) and item.strip():
                calls.add(item.strip())
            elif isinstance(item, Mapping):
                cid = str(item.get("call") or item.get("call_id") or "").strip()
                if cid:
                    calls.add(cid)
    lineage = fields.get("lineage")
    if isinstance(lineage, list):
        for row in lineage:
            if isinstance(row, Mapping):
                cid = str(row.get("call") or row.get("call_id") or "").strip()
                if cid:
                    calls.add(cid)
    elif isinstance(lineage, Mapping):
        for key in ("calls", "from_calls"):
            vals = lineage.get(key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        calls.add(item.strip())
                    elif isinstance(item, Mapping):
                        cid = str(item.get("call") or item.get("call_id") or "").strip()
                        if cid:
                            calls.add(cid)
    return calls


def _entry_cited_sessions(entry: Mapping[str, Any]) -> set[str]:
    sessions: set[str] = set()
    fields = entry.get("fields")
    if not isinstance(fields, Mapping):
        return sessions
    lineage = fields.get("lineage")
    if isinstance(lineage, list):
        for row in lineage:
            if isinstance(row, Mapping):
                sid = str(row.get("session") or row.get("session_id") or "").strip()
                if sid:
                    sessions.add(sid)
    if entry.get("type") == "link" and fields.get("relation") == "ran":
        run = fields.get("run")
        if isinstance(run, Mapping):
            sid = str(run.get("session") or run.get("session_id") or "").strip()
            if sid:
                sessions.add(sid)
    return sessions


def _live_call_ids(app: Any, session_id: str) -> set[str]:
    live_map = getattr(getattr(app, "state", None), "live_assistant_parts", None)
    if not isinstance(live_map, Mapping):
        return set()
    parts = live_map.get(session_id) or ()
    out: set[str] = set()
    for part in parts:
        cid = str(getattr(part, "call_id", "") or "").strip()
        if cid:
            out.add(cid)
    return out


def session_discarded_science_state(
    app: Any, session_id: str
) -> tuple[frozenset[str], frozenset[str], float | None]:
    """Return ``(discarded_call_ids, retained_call_ids, clear_cutoff_ts)`` for one session.

    Reads only the session's durable rollback/clear metadata and current messages
    (no semantic-trace scan). On sessions with no rollback or ``/clear`` history,
    returns ``(frozenset(), frozenset(), None)`` immediately.
    """
    state = getattr(app, "state", None)
    sessions = getattr(state, "sessions", None)
    sess = sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    meta = getattr(sess, "metadata", None) if sess is not None else None
    if not isinstance(meta, Mapping):
        return frozenset(), frozenset(), None

    rollback_records: list[Mapping[str, Any]] = []
    raw_history = meta.get("rollback_history")
    if isinstance(raw_history, list):
        rollback_records.extend(row for row in raw_history if isinstance(row, Mapping))
    last_rb = meta.get("last_rollback")
    if isinstance(last_rb, Mapping):
        rollback_records.append(last_rb)

    clear_cutoff = _parse_iso_ts(meta.get("transcript_cleared_at"))
    if not rollback_records and clear_cutoff is None:
        return frozenset(), frozenset(), None

    from clio_agent.gact.session_export_active import extract_message_call_ids  # noqa: PLC0415

    messages_store = getattr(state, "messages", None)
    messages = (
        messages_store.get(session_id, ())
        if messages_store is not None and hasattr(messages_store, "get")
        else ()
    )
    retained = set(extract_message_call_ids(session_id, messages)) | _live_call_ids(app, session_id)
    discarded: set[str] = set()
    for row in rollback_records:
        raw_cids = row.get("deleted_call_ids")
        if isinstance(raw_cids, list):
            for cid in raw_cids:
                text = str(cid or "").strip()
                if text and text not in retained:
                    discarded.add(text)
    return frozenset(discarded), frozenset(retained), clear_cutoff


def is_discarded_science_branch(
    app: Any,
    session_id: str,
    *,
    rollback_filter: Any | None = None,
) -> bool:
    """Return True when ``session_id`` belongs to a branch discarded by an ancestor rewind."""
    if not session_id:
        return False
    rb_filter = rollback_filter
    if rb_filter is None:
        from clio_agent.gact.session_export_active import TaskRollbackFilter  # noqa: PLC0415

        state = getattr(app, "state", None)
        history = getattr(state, "task_history", None)
        rb_filter = TaskRollbackFilter(app, history)
    return bool(rb_filter.is_session_excluded(session_id))


def active_science_branches(
    app: Any,
    session_ids: Sequence[str],
    *,
    rollback_filter: Any | None = None,
) -> tuple[list[str], frozenset[str]]:
    """Split ``session_ids`` into active branches and ancestor-discarded branches."""
    if not session_ids:
        return [], frozenset()
    rb_filter = rollback_filter
    if rb_filter is None:
        from clio_agent.gact.session_export_active import TaskRollbackFilter  # noqa: PLC0415

        state = getattr(app, "state", None)
        history = getattr(state, "task_history", None)
        rb_filter = TaskRollbackFilter(app, history)
    active: list[str] = []
    excluded: set[str] = set()
    for sid in session_ids:
        if not sid:
            continue
        if rb_filter.is_session_excluded(sid):
            excluded.add(sid)
        else:
            active.append(sid)
    return active, frozenset(excluded)


def _in_windows(ts: float, windows: Sequence[tuple[float, float]]) -> bool:
    return any(start <= ts <= end for start, end in windows)


def filter_active_science_entries(
    entries: Sequence[dict[str, Any]],
    *,
    discarded_calls_by_branch: Mapping[str, frozenset[str]],
    retained_calls_by_branch: Mapping[str, frozenset[str]] | None = None,
    clear_cutoff_by_branch: Mapping[str, float] | None = None,
    excluded_branches: frozenset[str] = frozenset(),
    scopes: Mapping[str, ActiveBranchScope] | None = None,
    study_id: str = "",
) -> tuple[list[dict[str, Any]], set[str]]:
    """Filter raw science-log entries to the active branch with dependency closure."""
    retained_map = retained_calls_by_branch or {}
    clear_map = clear_cutoff_by_branch or {}
    all_discarded_calls: set[str] = set()
    for cids in discarded_calls_by_branch.values():
        all_discarded_calls.update(cids)
    if scopes:
        for sc in scopes.values():
            all_discarded_calls.update(sc.discarded_call_ids)

    kept: list[dict[str, Any]] = []
    dropped_ids: set[str] = set()

    for entry in entries:
        eid = str(entry.get("id") or "")
        branch = str(entry.get("branch") or entry.get("session") or "")
        base_inv = _base_invocation(entry)
        scope = scopes.get(branch) if scopes else None
        branch_discarded = discarded_calls_by_branch.get(branch, frozenset())
        if scope is not None:
            branch_discarded = branch_discarded | scope.discarded_call_ids
        branch_retained = retained_map.get(branch, frozenset())
        if scope is not None:
            branch_retained = branch_retained | scope.retained_call_ids

        drop = False
        if branch and branch in excluded_branches:
            drop = True
        elif base_inv and base_inv in branch_discarded:
            drop = True
        else:
            cutoff = clear_map.get(branch)
            entry_ts = _parse_iso_ts(entry.get("created_at"))
            if (
                cutoff is not None
                and entry_ts is not None
                and entry_ts < cutoff
                and (not base_inv or base_inv not in branch_retained)
            ):
                drop = True
            elif (
                scope is not None
                and scope.has_discarded_history
                and base_inv
                and base_inv not in branch_retained
                and entry_ts is not None
                and scope.discarded_turn_windows
                and _in_windows(entry_ts, scope.discarded_turn_windows)
                and not _in_windows(entry_ts, scope.active_turn_windows)
            ):
                drop = True

        if not drop:
            cited_calls = _entry_cited_calls(entry)
            if cited_calls and (cited_calls & all_discarded_calls):
                drop = True
            elif excluded_branches and (_entry_cited_sessions(entry) & excluded_branches):
                drop = True

        if drop:
            if eid:
                dropped_ids.add(eid)
        else:
            kept.append(entry)

    if not dropped_ids:
        return kept, dropped_ids

    # Fixed-point dependency closure: drop any entry whose target or citation was dropped.
    while True:
        if study_id and study_id in dropped_ids:
            for entry in kept:
                eid = str(entry.get("id") or "")
                if eid:
                    dropped_ids.add(eid)
            return [], dropped_ids

        kept_ids = {str(entry.get("id") or "") for entry in kept if entry.get("id")}
        next_kept: list[dict[str, Any]] = []
        changed = False
        for entry in kept:
            eid = str(entry.get("id") or "")
            etype = str(entry.get("type") or "")
            raw_fields = entry.get("fields")
            fields: Mapping[str, Any] = raw_fields if isinstance(raw_fields, Mapping) else {}
            drop = False

            superseded = _derived_superseded_ids(entry)
            if superseded is not None:
                old_id, new_id = superseded
                if old_id not in kept_ids or new_id not in kept_ids:
                    drop = True
            elif etype == "status":
                target = str(fields.get("entry") or "")
                if target and target not in kept_ids:
                    drop = True
            elif etype == "link":
                src = str(fields.get("from") or "")
                rel = str(fields.get("relation") or "")
                dst = str(fields.get("to") or "")
                if (src and src not in kept_ids) or (rel != "ran" and dst in dropped_ids):
                    drop = True
            elif etype == "stop":
                q_entry = str(fields.get("question_entry") or "")
                raw_checks = fields.get("checks")
                checks = raw_checks if isinstance(raw_checks, list) else []
                if (q_entry and q_entry in dropped_ids) or any(
                    str(c) in dropped_ids for c in checks
                ):
                    drop = True

            if not drop:
                for link in entry.get("links") or ():
                    if isinstance(link, Mapping) and str(link.get("to") or "") in dropped_ids:
                        drop = True
                        break

            if not drop and etype == "conclusion":
                raw_claims = fields.get("claims")
                claims = raw_claims if isinstance(raw_claims, list) else []
                for claim in claims:
                    if not isinstance(claim, Mapping):
                        continue
                    raw_cites = claim.get("cites")
                    cites = raw_cites if isinstance(raw_cites, list) else []
                    if any(str(c) in dropped_ids for c in cites):
                        drop = True
                        break

            if drop:
                changed = True
                if eid:
                    dropped_ids.add(eid)
            else:
                next_kept.append(entry)
        kept = next_kept
        if not changed:
            break

    return kept, dropped_ids


def discarded_science_entry_ids(
    session_id: str,
    events: Sequence[Mapping[str, Any]],
    *,
    discarded_calls: Collection[str],
    retained_calls: Collection[str],
) -> set[str]:
    """Ids of the entries in ``events`` that a removed call wrote, or that depend on one.

    A ``science.entry`` event names no turn, only (in its record) the call that wrote it.
    The time it was recorded cannot stand in for that: it may fall outside every recorded
    turn, or inside a kept one.
    """
    records = [
        dict(record)
        for event in events
        if event.get("event_type") == "science.entry"
        and isinstance(payload := event.get("payload"), Mapping)
        and isinstance(record := payload.get("record"), Mapping)
    ]
    if not records:
        return set()
    _, dropped = filter_active_science_entries(
        records,
        discarded_calls_by_branch={session_id: frozenset(discarded_calls)},
        retained_calls_by_branch={session_id: frozenset(retained_calls)},
    )
    return dropped


def active_science_log_view(
    app: Any,
    sid: str,
    scopes: Mapping[str, ActiveBranchScope],
    *,
    excluded_sessions: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Assemble the Science Log view filtered to active branches and non-excluded sessions."""
    from clio_agent.gact.routes.science_log import (  # noqa: PLC0415
        _branch,
        _builds_on,
        _waiting_questions,
        science_log_view,
    )
    from clio_agent.gact.science_log.report import report_status  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415
    from clio_agent.gact.science_log.views import study_views  # noqa: PLC0415

    if sid in excluded_sessions:
        return {"session_id": sid, "in_study": False}, []

    log = science_log(app)
    study = log.study_of(sid)
    if study is None:
        return {"session_id": sid, "in_study": False}, []

    study_branches = log.study_sessions(study, include_discarded=True)
    needs_scope_filter = bool(excluded_sessions & set(study_branches)) or any(
        b in scopes and scopes[b].has_discarded_history for b in (*study_branches, sid)
    )
    if not needs_scope_filter:
        return science_log_view(app, sid), []

    raw_entries: list[dict[str, Any]] = []
    discarded_by_branch: dict[str, frozenset[str]] = {}
    retained_by_branch: dict[str, frozenset[str]] = {}
    clear_by_branch: dict[str, float] = {}
    for branch in study_branches:
        raw_entries.extend(
            entry for entry in log._raw_session_entries(branch) if entry.get("study") == study
        )
        d_cids, r_cids, clear_ts = session_discarded_science_state(app, branch)
        if d_cids:
            discarded_by_branch[branch] = d_cids
        if r_cids:
            retained_by_branch[branch] = r_cids
        if clear_ts is not None:
            clear_by_branch[branch] = clear_ts
    raw_entries.sort(key=lambda e: (str(e.get("created_at")), str(e.get("id"))))

    kept, _ = filter_active_science_entries(
        raw_entries,
        discarded_calls_by_branch=discarded_by_branch,
        retained_calls_by_branch=retained_by_branch,
        clear_cutoff_by_branch=clear_by_branch,
        excluded_branches=excluded_sessions,
        scopes=scopes,
        study_id=study,
    )
    if not kept or not any(entry.get("id") == study for entry in kept):
        return {"session_id": sid, "in_study": False}, []

    entries = log.effective(study, entries=kept)
    active_sessions = [
        b
        for b in study_branches
        if b not in excluded_sessions
        and any(str(e.get("branch") or e.get("session") or "") == b for e in kept)
    ]
    root = next(
        (str(e["branch"]) for e in entries if e["id"] == study),
        active_sessions[0] if active_sessions else sid,
    )
    branch_ids = list(
        dict.fromkeys(b for b in (root, *active_sessions, sid) if b and b not in excluded_sessions)
    )

    discarded_handles: set[str] = set()
    for sc in scopes.values():
        discarded_handles.update(sc.discarded_task_handles)
        discarded_handles.update(sc.discarded_question_ids)
    questions = [
        row
        for row in _waiting_questions(app, branch_ids)
        if str(row.get("session_id") or "") not in excluded_sessions
        and str(row.get("handle") or "") not in discarded_handles
    ]

    report = report_status(app, sid, study, kept)

    return (
        {
            "session_id": sid,
            "in_study": True,
            "study": study,
            "root_session_id": root,
            "branches": [_branch(app, branch, root) for branch in branch_ids],
            "entries": entries,
            "views": study_views(app, entries, root),
            "stops": log.stops(study, entries=kept),
            "builds_on": _builds_on(log, entries),
            "questions": questions,
            "report": report,
        },
        [],
    )


__all__ = [
    "active_science_log_view",
    "discarded_science_entry_ids",
    "filter_active_science_entries",
    "session_discarded_science_state",
]
