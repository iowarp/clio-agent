"""Visual review capture and reconciliation against the export's recorded transcript."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, unquote

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.session_export_active import ActiveBranchScope


def _project_records(
    app: FastAPI, sid: str, messages: list[dict[str, Any]], *, live: Sequence[Any] | None = None
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    from clio_agent.gact.a2ui import project_a2ui_parts
    from clio_agent.gact.a2ui_actions.record import fold_action_records
    from clio_agent.gact.a2ui_catalogs.activation import session_catalog_resolver
    from clio_agent.gact.types import Part

    parts = [
        Part.model_validate(
            {**part, "metadata": {"message_id": message["id"], **(part.get("metadata") or {})}}
        )
        for message in messages
        for part in message["parts"]
        if part["type"] == "a2ui" or (live is not None and part["type"] == "a2ui_action")
    ]
    if live is not None:
        parts.extend(live)

    def ordered(kind: str) -> list[Any]:
        stamped: list[tuple[str, int, Any]] = []
        carried = ""
        seen: set[str] = set()
        for part in parts:
            if part.type != kind or (part.id and part.id in seen):
                continue
            seen.add(part.id)
            carried = str((part.metadata or {}).get("recorded_at") or carried)
            stamped.append((carried, len(stamped), part))
        return [part for _, _, part in sorted(stamped, key=lambda item: (item[0], item[1]))]

    batches = ordered("a2ui")
    surfaces, degradations = (
        project_a2ui_parts(batches, sid, catalogs=session_catalog_resolver(app, sid))
        if batches
        else ({}, [])
    )
    if live is not None:
        degradations.extend(fold_action_records(ordered("a2ui_action"), sid, surfaces))
    return {record.id: record for record in surfaces.values()}, degradations


def _project(
    app: FastAPI, sid: str, messages: list[dict[str, Any]], *, live: Sequence[Any] | None = None
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    records, degradations = _project_records(app, sid, messages, live=live)
    return {surface_id: record.to_wire() for surface_id, record in records.items()}, degradations


def _filter_active_visual_messages(
    app: FastAPI, scope: ActiveBranchScope, messages: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Strip visual parts owned by discarded history from persisted and live parts."""
    from clio_agent.gact.routes.session_a2ui_preservation import (
        PRESERVATION_MARKER,
        ROLLBACK_PRESERVATION_OPERATIONS,
    )

    sid = scope.session_id
    live = [
        part
        for part in (getattr(app.state, "live_assistant_parts", None) or {}).get(sid, ())
        if part.type in ("a2ui", "a2ui_action")
    ]
    # A compaction carrier alone proves nothing, whereas a rollback carrier
    # (preserved_by in rewind/undo/message_delete) only ever holds removed parts.
    discarded: set[str] = set()
    actions: list[dict[str, Any]] = []
    for message in messages:
        msg_meta = message.get("metadata") or {}
        carried = msg_meta.get("synthetic") == PRESERVATION_MARKER
        rollback_carried = (
            carried and msg_meta.get("preserved_by") in ROLLBACK_PRESERVATION_OPERATIONS
        )
        for part in message["parts"]:
            if part["type"] not in {"a2ui", "a2ui_action"}:
                continue
            if rollback_carried or (carried and part["id"] in scope.discarded_visual_parts):
                discarded.add(part["id"])
            if part["type"] == "a2ui_action":
                actions.append(part)
            elif scope.discarded_visual_owner(part.get("metadata") or {}):
                discarded.add(part["id"])
    for candidate in live:
        if candidate.type == "a2ui_action":
            actions.append(candidate.to_wire())
        elif scope.discarded_visual_owner(candidate.metadata):
            discarded.add(candidate.id)

    # Delivery can add a message id to an already recorded click. Do not expose
    # its earlier received snapshot (same envelope) as a new pending action.
    dropped_actions: set[str] = set()
    for part in actions:
        record = part.get("a2ui_action_record") or {}
        owner = record.get("correlation")
        if part["id"] in discarded or (
            isinstance(owner, Mapping)
            and (scope.discarded_visual_owner(owner) or str(owner.get("part_id")) in discarded)
        ):
            discarded.add(part["id"])
            if record.get("id"):
                dropped_actions.add(str(record["id"]))
    discarded.update(
        part["id"]
        for part in actions
        if str((part.get("a2ui_action_record") or {}).get("id")) in dropped_actions
    )
    retained = []
    for message in messages:
        parts = [
            part
            for part in message["parts"]
            if part["type"] not in {"a2ui", "a2ui_action"} or part.get("id") not in discarded
        ]
        if len(parts) == len(message["parts"]):
            retained.append(message)
        elif parts:
            retained.append({**message, "parts": parts})
    retained_live = [part for part in live if part.id not in discarded]
    return retained, retained_live


def filter_active_visual_page_messages(session: Any, page_rows: Sequence[Any]) -> list[Any | None]:
    """Strip discarded visual parts and empty rollback carriers from one page.

    Uses only ``page_rows`` and durable ``session.metadata`` rollback records
    (never materializes full history and never scans semantic traces). Returns
    a list parallel to ``page_rows`` where ``None`` marks a dropped synthetic
    carrier so callers can preserve raw-page ``next_cursor`` pagination.
    """
    from clio_agent.gact.routes.session_a2ui_preservation import (
        PRESERVATION_MARKER,
        ROLLBACK_PRESERVATION_OPERATIONS,
    )
    from clio_agent.gact.session_export_active import _collect_rollback_records

    retained_mids: set[str] = set()
    retained_tids: set[str] = set()
    has_carrier = False
    for row in page_rows:
        meta = getattr(row, "metadata", None) or {}
        if isinstance(meta, Mapping) and meta.get("synthetic") == PRESERVATION_MARKER:
            has_carrier = True
            continue
        mid = str(getattr(row, "id", "") or "")
        tid = str(getattr(row, "turn_id", "") or "")
        if mid:
            retained_mids.add(mid)
            retained_tids.add(mid)
        if tid:
            retained_tids.add(tid)

    _, deleted_mids, deleted_tids, deleted_asst_tids, _, deleted_visual_parts = (
        _collect_rollback_records(session, (), retained_mids=retained_mids)
    )
    discarded_mids = frozenset(deleted_mids - retained_mids)
    discarded_tids = frozenset((deleted_tids | deleted_asst_tids) - retained_tids)
    discarded_vparts = frozenset(deleted_visual_parts)

    if not has_carrier and not discarded_mids and not discarded_tids and not discarded_vparts:
        return list(page_rows)

    def _owner_discarded(owner: Mapping[str, Any] | None) -> bool:
        if not isinstance(owner, Mapping):
            return False
        mid = str(owner.get("message_id") or "")
        if mid and mid in discarded_mids:
            return True
        for key in ("run_id", "turn_id"):
            tid = str(owner.get(key) or "")
            if tid and tid in discarded_tids:
                return True
        return False

    discarded: set[str] = set()
    actions: list[Any] = []
    for row in page_rows:
        meta = getattr(row, "metadata", None) or {}
        carried = isinstance(meta, Mapping) and meta.get("synthetic") == PRESERVATION_MARKER
        rollback_carried = (
            carried
            and isinstance(meta, Mapping)
            and meta.get("preserved_by") in ROLLBACK_PRESERVATION_OPERATIONS
        )
        for part in getattr(row, "parts", None) or ():
            ptype = str(getattr(part, "type", "") or "")
            if ptype not in {"a2ui", "a2ui_action"}:
                continue
            pid = str(getattr(part, "id", "") or "")
            if rollback_carried or (carried and pid and pid in discarded_vparts):
                if pid:
                    discarded.add(pid)
            if ptype == "a2ui_action":
                actions.append(part)
            elif _owner_discarded(getattr(part, "metadata", None)):
                if pid:
                    discarded.add(pid)

    dropped_actions: set[str] = set()
    for part in actions:
        pid = str(getattr(part, "id", "") or "")
        record = getattr(part, "a2ui_action_record", None) or {}
        owner = record.get("correlation") if isinstance(record, Mapping) else None
        corr_pid = str(owner.get("part_id") or "") if isinstance(owner, Mapping) else ""
        if pid in discarded or (
            isinstance(owner, Mapping)
            and (
                _owner_discarded(owner)
                or (corr_pid and (corr_pid in discarded or corr_pid in discarded_vparts))
            )
        ):
            if pid:
                discarded.add(pid)
            if isinstance(record, Mapping) and record.get("id"):
                dropped_actions.add(str(record["id"]))
    for part in actions:
        record = getattr(part, "a2ui_action_record", None) or {}
        if isinstance(record, Mapping) and str(record.get("id") or "") in dropped_actions:
            pid = str(getattr(part, "id", "") or "")
            if pid:
                discarded.add(pid)

    result: list[Any | None] = []
    for row in page_rows:
        meta = getattr(row, "metadata", None) or {}
        carried = isinstance(meta, Mapping) and meta.get("synthetic") == PRESERVATION_MARKER
        raw_parts = list(getattr(row, "parts", None) or ())
        kept_parts = [
            part
            for part in raw_parts
            if str(getattr(part, "type", "") or "") not in {"a2ui", "a2ui_action"}
            or str(getattr(part, "id", "") or "") not in discarded
        ]
        if len(kept_parts) == len(raw_parts):
            result.append(row)
        elif not kept_parts and carried:
            result.append(None)
        else:
            result.append(row.model_copy(update={"parts": kept_parts}))
    return result


def active_surface_records_with_degradations(
    app: FastAPI, scope: ActiveBranchScope, messages: Sequence[Any]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Project retained active-branch ``A2UISurfaceRecord`` objects and degradations."""
    wire_messages: list[dict[str, Any]] = [
        dict(message) if isinstance(message, Mapping) else message.to_wire() for message in messages
    ]
    retained, retained_live = _filter_active_visual_messages(app, scope, wire_messages)
    return _project_records(app, scope.session_id, retained, live=retained_live)


def active_surface_records(
    app: FastAPI, scope: ActiveBranchScope, messages: Sequence[Any]
) -> dict[str, Any]:
    """Project retained active-branch ``A2UISurfaceRecord`` objects for ``scope``."""
    return active_surface_records_with_degradations(app, scope, messages)[0]


def active_visuals(
    app: FastAPI, scope: ActiveBranchScope, messages: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], ActiveBranchScope]:
    """Replay the export ledger, not the capture's pre-rollback merged component tree."""
    if not scope.has_discarded_history:
        return messages, scope
    retained, retained_live = _filter_active_visual_messages(app, scope, messages)
    surfaces, issues = _project(app, scope.session_id, retained, live=retained_live)
    load_issue = getattr(getattr(app.state, "a2ui_store", None), "load_degradation", None)
    return retained, replace(
        scope,
        export_surfaces=surfaces,
        export_visual_issues=(load_issue, *issues) if load_issue else tuple(issues),
        ambiguous_issues=(*scope.ambiguous_issues, *issues),
    )


def review_summary(app: FastAPI, transcript: dict[str, Any]) -> dict[str, Any]:
    """Project saved A2UI parts using the production validator, without reading ARC again."""

    def summary(row: dict[str, Any]) -> dict[str, Any]:
        surfaces, degradations = _project(app, row["session"]["id"], row["messages"])
        return {
            "session": row["session"],
            "surfaces": list(surfaces.values()),
            "degradations": degradations,
            "messages": [
                {
                    "id": message["id"],
                    "parts": [
                        {key: part[key] for key in ("type", "text", "url") if key in part}
                        for part in message["parts"]
                        if part["type"] in {"text", "image"}
                    ],
                }
                for message in row["messages"]
            ],
        }

    return {**summary(transcript), "children": [summary(row) for row in transcript["children"]]}


def retained_science_log_response(
    app: FastAPI | None,
    sid: str,
    source_sid: str,
    source: Any,
    scopes: Mapping[str, ActiveBranchScope],
) -> dict[str, Any]:
    """Replace an orphaned Science log alias with a verified read or an offline coverage gap."""
    from clio_agent.errors import ClioError

    message = "The shared Science log could not be verified for this branch."
    if app is not None:
        try:
            view = _retained_science_log(app, sid, source_sid, source, scopes)
        except (ClioError, KeyError, OSError, ValueError):
            message = "The Science log could not be read for this branch during export."
        else:
            if view is not None:
                return {"json": view}
    return {"error": {"code": "archive_content_unavailable", "status": 404, "message": message}}


def _retained_science_log(
    app: FastAPI,
    sid: str,
    source_sid: str,
    source: Any,
    scopes: Mapping[str, ActiveBranchScope],
) -> dict[str, Any] | None:
    """Rebuild a lost Web alias from the retained writer, never from the excluded payload."""
    from clio_agent.gact.routes.science_log import science_log_view
    from clio_agent.gact.science_log.lineage import parse_reference
    from clio_agent.gact.science_log.store import science_log

    if not isinstance(source, Mapping) or "same_as" in source or "error" in source:
        return None
    captured = source.get("json")
    if not isinstance(captured, Mapping) or captured.get("in_study") is not True:
        return None
    study = captured.get("study")
    branches = captured.get("branches")
    if (
        not isinstance(study, str)
        or not study
        or captured.get("session_id") != source_sid
        or not isinstance(branches, list)
        or not any(isinstance(row, Mapping) and row.get("session_id") == sid for row in branches)
        or app.state.sessions.get(sid) is None
    ):
        return None

    # A reader can inherit a study without writing to it. Web aliases the
    # *other* branches, which must be writers. Status and link entries are
    # folded across writers, so filtering their finished rows is not safe.
    # The lost reader is on a removed branch, so the log no longer places it in any
    # study; the writer's own study is what the capture must match.
    log = science_log(app)
    if log.study_of(sid) != study:
        return None
    if not any(
        entry.get("study") == study and entry.get("branch") == sid
        for entry in log.session_entries(sid)
    ):
        return None
    writers = set(log.study_sessions(study))
    if sid not in writers or any(
        owner not in scopes or scopes[owner].has_discarded_history for owner in writers
    ):
        return None
    view = science_log_view(app, sid)
    if (
        view.get("study") != study
        or view.get("root_session_id") != captured.get("root_session_id")
        or {row["session_id"] for row in view["branches"]} != writers
        or not any(row["id"] == study and row["type"] == "question" for row in view["entries"])
        or view["builds_on"]
        or view["report"].get("error")
    ):
        return None
    # Retained authors may still cite delegated calls or another study.
    for row in view["entries"]:
        owner = row["branch"]
        if owner not in writers or row.get("status_branch", owner) not in writers:
            return None
        if any(
            isinstance(link, Mapping) and link.get("relation") == "builds_on"
            for link in (row.get("links") or ())
        ):
            return None
        # A bare from_calls reference may have resolved in a delegate, not
        # the author. The recorded lineage names the actual holder.
        fields = row.get("fields")
        if not isinstance(fields, Mapping):
            return None
        raw_from_calls = fields.get("from_calls")
        raw_lineage = fields.get("lineage", ())
        if raw_lineage is None:
            raw_lineage = ()
        if not isinstance(raw_lineage, Sequence) or isinstance(raw_lineage, (str, bytes)):
            return None
        calls: list[tuple[str, str]] = []
        lineage_call_ids: set[str] = set()
        lineage_pairs: set[tuple[str, str]] = set()
        for item in raw_lineage:
            if not isinstance(item, Mapping):
                return None
            caller = item.get("session")
            call_id = item.get("call_id")
            if (
                not isinstance(caller, str)
                or not caller
                or not isinstance(call_id, str)
                or not call_id
            ):
                return None
            pair = (caller, call_id)
            calls.append(pair)
            lineage_call_ids.add(call_id)
            lineage_pairs.add(pair)
        if raw_from_calls:
            if not isinstance(raw_from_calls, Sequence) or isinstance(raw_from_calls, (str, bytes)):
                return None
            for ref in raw_from_calls:
                if not isinstance(ref, str) or not ref.strip():
                    return None
                named, ref_call_id = parse_reference(ref, "")
                if not ref_call_id or ref_call_id not in lineage_call_ids:
                    return None
                if named and (named, ref_call_id) not in lineage_pairs:
                    return None
        raw_runs = row.get("runs", ())
        if raw_runs is None:
            raw_runs = ()
        if not isinstance(raw_runs, Sequence) or isinstance(raw_runs, (str, bytes)):
            return None
        for run in raw_runs:
            if not isinstance(run, Mapping):
                return None
            run_call = run.get("call")
            if not isinstance(run_call, str) or not run_call.strip():
                return None
            caller, call_id = parse_reference(run_call, owner)
            if not caller or not call_id:
                return None
            calls.append((caller, call_id))
        for caller, call_id in calls:
            scope = scopes.get(caller)
            if (
                scope is None
                or scope.has_discarded_history
                or call_id not in scope.retained_call_ids
            ):
                return None
    return view


def _references(value: Any) -> set[str]:
    """The whole-value reference forms captured by session-export-snapshot.ts."""
    found: set[str] = set()
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, Mapping):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str) and item.startswith(
            ("artifact:", "artifact_", "resource:", "res_", "study://")
        ):
            found.add(item)
    return found


@dataclass(frozen=True)
class SharedVisualReads:
    """Recorded reads used by both a discarded and a retained view."""

    artifact_ids: frozenset[str] = frozenset()
    paths: frozenset[str] = frozenset()


def _query_bool(query: str, name: str) -> bool | None:
    values = parse_qs(query).get(name)
    if not values:
        return None
    raw = values[-1].strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


def _retained_subtree(transcript: Mapping[str, Any], root_sid: str) -> set[str]:
    """Return retained session IDs at or below ``root_sid`` in the exported transcript."""
    children_by_parent: dict[str, list[str]] = {}
    known: set[str] = set()
    root_row = transcript.get("session")
    if isinstance(root_row, Mapping) and root_row.get("id"):
        known.add(str(root_row["id"]))
    for row in transcript.get("children", ()):
        if not isinstance(row, Mapping):
            continue
        sess = row.get("session")
        if not isinstance(sess, Mapping):
            continue
        cid = str(sess.get("id") or "")
        pid = str(sess.get("parent_session_id") or "")
        if cid:
            known.add(cid)
            if pid:
                children_by_parent.setdefault(pid, []).append(cid)
    if root_sid not in known:
        return {root_sid}
    subtree: set[str] = {root_sid}
    stack = [root_sid]
    while stack:
        current = stack.pop()
        for child_id in children_by_parent.get(current, ()):
            if child_id not in subtree:
                subtree.add(child_id)
                stack.append(child_id)
    return subtree


def _failure_is_stale_visual_ref(
    raw_path: str,
    *,
    stale_uris: set[str],
    stale_keys: set[str],
    stale_paths: set[str],
    stale_tables: set[str],
    removed: set[tuple[str, str]],
) -> bool:
    if not raw_path:
        return False
    stripped = raw_path.removeprefix("GET ")
    if raw_path in stale_uris or stripped in stale_uris:
        return True
    if raw_path in stale_keys or stripped in stale_keys or f"GET {stripped}" in stale_keys:
        return True
    if stripped in stale_paths:
        return True
    if match := re.fullmatch(r"/v1/sessions/([^/]+)/references/resolve\?(.+)", stripped):
        uri = parse_qs(match[2]).get("uri", [""])[0]
        if (unquote(match[1]), uri) in removed:
            return True
    if match := re.fullmatch(
        r"(?:POST )?/v1/artifacts/([^/]+)(?:/(?:bytes|table-query))?(?: .*)?", stripped
    ):
        if unquote(match[1]) in stale_tables:
            return True
    if match := re.fullmatch(r"POST /v1/studies/([^/]+)/table-query (.+)", raw_path):
        try:
            body = json.loads(match[2])
        except ValueError:
            return False
        if (
            isinstance(body, Mapping)
            and f"study://{unquote(match[1])}/{body.get('source')}" in stale_tables
        ):
            return True
    return False


def reconcile_review_snapshot(
    snapshot: dict[str, Any],
    transcript: dict[str, Any],
    scopes: Mapping[str, ActiveBranchScope],
    excluded_sessions: frozenset[str],
) -> tuple[dict[str, Any], SharedVisualReads]:
    """Reconcile captured views and message links with the retained export family."""
    if not excluded_sessions and not any(
        scope.export_surfaces is not None for scope in scopes.values()
    ):
        return snapshot, SharedVisualReads()
    from clio_agent.gact.routes.interaction_surface_projection import interaction_surface_issues

    candidates: set[tuple[str, str]] = set()
    kept: set[tuple[str, str]] = set()
    coverage_failures: list[dict[str, str]] = []

    def reconcile(sid: str, rows: list[Any]) -> list[Any]:
        if sid in excluded_sessions:
            candidates.update((sid, uri) for uri in _references(rows))
            return []
        scope = scopes.get(sid)
        current = scope.export_surfaces if scope else None
        result = []
        for row in rows:
            if not isinstance(row, Mapping) or current is None or scope is None:
                result.append(row)
                continue
            # Creation IDs stay fixed through updates; even an unchanged creation
            # can carry a merged tree or action from an entirely different turn.
            active = current.get(str(row.get("id") or ""))
            if active is not None and (
                not row.get("part_id") or row["part_id"] == active.get("part_id")
            ):
                result.append(active)
            elif not (
                row.get("part_id")
                or scope.discarded_visual_owner(row)
                or (
                    row.get("message_id")
                    and str(row["message_id"]) not in scope.retained_message_ids
                )
                or (row.get("run_id") and str(row["run_id"]) not in scope.retained_turn_ids)
            ):
                result.append(row)
                continue
            candidates.update((sid, uri) for uri in _references(row))
        kept.update((sid, uri) for uri in _references(result))
        return result

    updated = dict(snapshot)
    diagnostics: dict[str, list[dict[str, str]]] = {}
    sessions = snapshot.get("sessions")
    if isinstance(sessions, Mapping):
        updated["sessions"] = {
            sid: reconcile(sid, rows) if isinstance(rows, list) else rows
            for sid, rows in sessions.items()
        }
    responses = snapshot.get("responses")
    if isinstance(responses, Mapping):
        cleaned = dict(responses)
        for key, entry in responses.items():
            if not isinstance(entry, Mapping):
                continue
            path, _, query = key.removeprefix("GET ").partition("?")
            match = re.fullmatch(r"/v1/sessions/([^/]+)/a2ui/surfaces", path)
            payload = entry.get("json")
            if match and isinstance(payload, Mapping):
                sid = unquote(match[1])
                refreshed = dict(payload)
                if isinstance(payload.get("surfaces"), list):
                    refreshed["surfaces"] = reconcile(sid, payload["surfaces"])
                scope = scopes.get(sid)
                if scope and scope.export_surfaces is not None:
                    # A current store notice may include a local path. Never add
                    # it to a capture that did not already contain that notice.
                    captured = payload.get("degradations")
                    diagnostics[sid] = [
                        issue
                        for issue in scope.export_visual_issues
                        if "part_id" in issue or (isinstance(captured, list) and issue in captured)
                    ]
                    refreshed["degradations"] = diagnostics[sid]
                cleaned[key] = {**entry, "json": refreshed}
            elif match := re.fullmatch(r"/v1/sessions/([^/]+)/interactions", path):
                sid = unquote(match[1])
                if (
                    sid in excluded_sessions
                    or sid not in scopes
                    or not isinstance(payload, Mapping)
                ):
                    continue
                warnings = payload.get("degradations")
                if not isinstance(warnings, list):
                    continue
                payload_inc = payload.get("include_children")
                query_inc = _query_bool(query, "include_children")
                include_children = (
                    (payload_inc or query_inc is True)
                    if isinstance(payload_inc, bool)
                    else (query_inc is True)
                )
                covered_sids = (
                    (_retained_subtree(transcript, sid) & set(scopes))
                    if include_children
                    else {sid}
                )
                rewound_covered = [
                    s for s in sorted(covered_sids) if scopes[s].export_surfaces is not None
                ]
                if not include_children:
                    scope = scopes[sid]
                    if scope.export_surfaces is None and not excluded_sessions:
                        continue
                    other = [
                        item
                        for item in warnings
                        if not (
                            isinstance(item, Mapping)
                            and str(item.get("owner_session_id") or "") in excluded_sessions
                        )
                        and not (
                            scope.export_surfaces is not None
                            and isinstance(item, Mapping)
                            and "code" in item
                            and "part_id" in item
                            and str(item.get("owner_session_id") or scope.session_id)
                            == scope.session_id
                        )
                    ]
                    current = (
                        interaction_surface_issues(
                            (issue for issue in scope.export_visual_issues if "part_id" in issue),
                            owner_session_id=scope.session_id,
                        )
                        if scope.export_surfaces is not None
                        else []
                    )
                    cleaned[key] = {**entry, "json": {**payload, "degradations": other + current}}
                else:
                    if not excluded_sessions and not rewound_covered:
                        continue
                    rewound_set = set(rewound_covered)
                    kept_warnings: list[Any] = []
                    omitted_unattributable = False
                    for item in warnings:
                        if not isinstance(item, Mapping):
                            omitted_unattributable = True
                            continue
                        owner = str(item.get("owner_session_id") or "").strip()
                        if not owner:
                            # Never guess ownership for an unattributed row in a multi-session
                            # capture when children are excluded or sessions are cleared/rewound.
                            omitted_unattributable = True
                            continue
                        if owner in excluded_sessions or owner not in covered_sids:
                            continue
                        if owner in rewound_set and "code" in item and "part_id" in item:
                            continue
                        kept_warnings.append(item)
                    for s in rewound_covered:
                        kept_warnings.extend(
                            interaction_surface_issues(
                                (
                                    issue
                                    for issue in scopes[s].export_visual_issues
                                    if "part_id" in issue
                                ),
                                owner_session_id=s,
                            )
                        )
                    if omitted_unattributable:
                        notice = (
                            "Some captured interaction warnings omitted owner_session_id and were "
                            "omitted during export because their active-branch or child ownership "
                            "could not be verified."
                        )
                        kept_warnings.append(
                            {
                                "reason": "archive_unattributable_degradations_omitted",
                                "owner_session_id": sid,
                                "detail": notice,
                            }
                        )
                        coverage_failures.append(
                            {"path": key.removeprefix("GET "), "message": notice}
                        )
                    cleaned[key] = {**entry, "json": {**payload, "degradations": kept_warnings}}
            elif dashboard := re.fullmatch(r"/v1/sessions/([^/]+)/dashboards/[^/]+", path):
                sid = unquote(dashboard[1])
                refs = candidates if sid in excluded_sessions else kept
                refs.update((sid, uri) for uri in _references(payload))
            elif resolution := re.fullmatch(r"/v1/sessions/([^/]+)/references/resolve", path):
                # Web resolves the union of views, dashboards and message links,
                # even for an empty surface list. Only consider this lookup stale
                # after subtracting all retained uses below.
                sid = unquote(resolution[1])
                scope = scopes.get(sid)
                if sid in excluded_sessions or (
                    scope is not None
                    and scope.export_surfaces is not None
                    and isinstance(sessions, Mapping)
                    and isinstance(sessions.get(sid), list)
                    and key.startswith("GET ")
                    and query.startswith("uri=")
                    and "&" not in query
                ):
                    candidates.update((sid, uri) for uri in parse_qs(query).get("uri", ()))
        updated["responses"] = cleaned
    # Web stores both a concatenated fallback notice and individual serialized
    # failures at this exact path. Neither is a reliable source of part ownership.
    failures = snapshot.get("failures")
    remaining = []
    for failure in failures if isinstance(failures, list) else []:
        raw_path = str(failure.get("path") or "") if isinstance(failure, Mapping) else ""
        path = raw_path.removeprefix("GET ").partition("?")[0]
        match = re.fullmatch(r"/v1/sessions/([^/]+)/a2ui/surfaces", path)
        scope = scopes.get(unquote(match[1])) if match else None
        if scope is None or scope.export_surfaces is None:
            remaining.append(failure)
        elif scope.session_id not in diagnostics:
            diagnostics[scope.session_id] = [
                issue for issue in scope.export_visual_issues if "part_id" in issue
            ]
    if diagnostics or coverage_failures:
        for sid, issues in diagnostics.items():
            path = f"/v1/sessions/{quote(sid, safe='')}/a2ui/surfaces"
            remaining.extend({"path": path, "message": json.dumps(issue)} for issue in issues)
        remaining.extend(coverage_failures)
        updated["failures"] = remaining
    for row in [transcript, *transcript.get("children", [])]:
        sid = row["session"]["id"]
        for message in row["messages"]:
            # Match the export-review wire, not arbitrary tool or producer
            # metadata that happens to mention the same immutable ID.
            for part in message["parts"]:
                if part["type"] == "image" and part.get("url"):
                    kept.add((sid, part["url"]))
                elif part["type"] == "text":
                    links = re.findall(r"""artifact://[^\s)<>"']+""", part.get("text") or "")
                    kept.update((sid, uri) for uri in links)
    stale = candidates - kept
    return updated, _prune_visual_references(
        updated,
        stale,
        kept,
        scopes=scopes,
        excluded_sessions=excluded_sessions,
    )


def _prune_visual_references(
    snapshot: dict[str, Any],
    removed: set[tuple[str, str]],
    kept: set[tuple[str, str]],
    *,
    scopes: Mapping[str, ActiveBranchScope] | None = None,
    excluded_sessions: frozenset[str] = frozenset(),
) -> SharedVisualReads:
    """Prune recorded edges only. Never read a path or resolve today's alias."""
    from clio_agent.gact.artifacts.references import ARTIFACT_ID_PATTERN

    responses = snapshot.get("responses")
    responses = responses if isinstance(responses, Mapping) else {}
    stale_keys: set[str] = set()
    stale_tables: set[str] = set()
    live_tables: set[str] = set()
    stale_paths: set[str] = set()
    live_paths: set[str] = set()
    for refs, tables in ((removed, stale_tables), (kept, live_tables)):
        for _, uri in refs:
            aid = uri.removeprefix("artifact:").removeprefix("//")
            if ARTIFACT_ID_PATTERN.fullmatch(aid):
                tables.add(aid)
            elif uri.startswith("study://"):
                tables.add(uri)
    for key, entry in responses.items():
        if not isinstance(entry, Mapping):
            continue
        match = re.fullmatch(r"(?:GET )?/v1/sessions/([^/]+)/references/resolve\?(.+)", key)
        if not match:
            continue
        ref_sid = unquote(match[1])
        uri = parse_qs(match[2]).get("uri", [""])[0]
        ref = (ref_sid, uri)
        stale = ref in removed or ref_sid in excluded_sessions
        if stale:
            stale_keys.add(key)
        else:
            if scopes is not None:
                ref_scope = scopes.get(ref_sid)
                if ref_scope is None or (ref_scope.export_surfaces is not None and ref not in kept):
                    continue
            kept.add(ref)
        payload = entry.get("json")
        if not isinstance(payload, Mapping):
            continue
        if artifact_id := payload.get("artifact_id"):
            (stale_tables if stale else live_tables).add(str(artifact_id))
        paths = stale_paths if stale else live_paths
        stream = payload.get("stream")
        if isinstance(stream, Mapping) and stream.get("content_path"):
            paths.add(str(stream["content_path"]))
        if payload.get("fetch_path"):
            paths.add(str(payload["fetch_path"]))

    for tables, paths in ((stale_tables, stale_paths), (live_tables, live_paths)):
        paths.update(f"/v1/artifacts/{aid}/bytes" for aid in tables if aid.startswith("artifact_"))
        for path in tuple(paths):
            entry = responses.get(f"GET {path}")
            error = entry.get("error") if isinstance(entry, Mapping) else None
            details = error.get("details") if isinstance(error, Mapping) else None
            if (
                isinstance(error, Mapping)
                and error.get("code") == "custody_not_cas"
                and isinstance(details, Mapping)
                and str(details.get("fetch_via")).startswith("/v1/")
            ):
                paths.add(str(details["fetch_via"]))
    shared = SharedVisualReads(
        artifact_ids=frozenset(aid for aid in live_tables if aid.startswith("artifact_")),
        paths=frozenset(live_paths),
    )
    stale_tables -= live_tables
    stale_paths -= live_paths
    if not (stale_keys or stale_tables or stale_paths or removed):
        return shared
    for key in responses:
        path = key.removeprefix("GET ")
        if path in stale_paths:
            stale_keys.add(key)
        elif match := re.fullmatch(r"POST /v1/artifacts/([^/]+)/table-query .+", key):
            if unquote(match[1]) in stale_tables:
                stale_keys.add(key)
        elif match := re.fullmatch(r"POST /v1/studies/([^/]+)/table-query (.+)", key):
            try:
                body = json.loads(match[2])
            except ValueError as exc:
                raise ValueError("Invalid captured study query") from exc
            if (
                isinstance(body, Mapping)
                and f"study://{unquote(match[1])}/{body.get('source')}" in stale_tables
            ):
                stale_keys.add(key)
    if stale_keys:
        snapshot["responses"] = {k: v for k, v in responses.items() if k not in stale_keys}
    captured_tables = snapshot.get("tables")
    if isinstance(captured_tables, Mapping):
        snapshot["tables"] = {k: v for k, v in captured_tables.items() if k not in stale_tables}
    failures = snapshot.get("failures")
    if isinstance(failures, list):
        stale_uris = {uri for _, uri in removed} - {uri for _, uri in kept}
        snapshot["failures"] = [
            row
            for row in failures
            if not isinstance(row, Mapping)
            or not _failure_is_stale_visual_ref(
                str(row.get("path") or ""),
                stale_uris=stale_uris,
                stale_keys=stale_keys,
                stale_paths=stale_paths,
                stale_tables=stale_tables,
                removed=removed,
            )
        ]
    return shared
