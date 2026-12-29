"""Active-branch diff projection shared by live ``/diffs`` routes and export snapshots.

When a parent rewinds away a child session or a session rewinds an earlier turn, a
retained successor write to the same file can still carry raw ``before`` metadata and a
``unified_diff`` computed against the discarded version on disk. This module projects
``diffs``, ``changes``, and export ``transforms`` onto the active session family without
mutating the append-only artifact registry, ``TransformRecord`` notes, live file-change
ledger, or raw Undo semantics.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.active_projection import (
    ActiveArtifactTree,
    resolve_active_artifact_tree,
)
from clio_agent.gact.artifacts.change_tracking import BEFORE_CHANGE, FILE_CHANGE_NOTE, FileVersion
from clio_agent.gact.artifacts.records import ArtifactRecord, ArtifactVersion
from clio_agent.gact.artifacts.registry import ArtifactRegistry, get_registry
from clio_agent.gact.file_changes import file_change_rows
from clio_agent.gact.session_changes import UNDO_EARLIER_UNKNOWN
from clio_agent.gact.session_export_active import (
    ActiveBranchScope,
    artifact_version_is_discarded,
    scope_discarded_turn_ids,
)
from clio_agent.platform_paths import win_extended_path
from clio_agent.tools.file_diff import unified_file_diff
from clio_agent.tools.fs_edit import diff_counts

if TYPE_CHECKING:
    from fastapi import FastAPI

_MAX_PARENT_HOPS = 16
_OBSERVED_PREFIXES = ("used-", "reconcile-")
_TEXT_DIFF_LIMIT_BYTES = 256 * 1024


@dataclass(frozen=True)
class _FamilyDiffDiscardIndex:
    """Resolved discard facts across one session family for active diff projection."""

    tree: ActiveArtifactTree
    discarded_artifact_ids: frozenset[str]
    discarded_paths: frozenset[str]
    discarded_after_shas_by_path: Mapping[str, frozenset[str]] = field(default_factory=dict)
    active_produced_by_sid_call_path: Mapping[
        tuple[str, str, str], tuple[ArtifactRecord, ArtifactVersion]
    ] = field(default_factory=dict)
    active_produced_by_sid_path_sha: Mapping[
        tuple[str, str, str], tuple[ArtifactRecord, ArtifactVersion]
    ] = field(default_factory=dict)


def _path_key(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        resolved = str(Path(text).resolve(strict=False))
    except OSError:
        resolved = text
    return os.path.normcase(resolved)


def _moment(stamp: Any) -> float:
    text = str(stamp or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _is_observed_version(version: ArtifactVersion) -> bool:
    designation = str((version.producer or {}).get("designation") or "")
    return designation == BEFORE_CHANGE or designation.startswith(_OBSERVED_PREFIXES)


def _tree_has_discards(
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: Collection[str] = (),
) -> bool:
    return bool(
        tree.discarded_sessions
        or tree.discarded_artifact_ids
        or extra_discarded_artifact_ids
        or tree.all_discarded_calls
        or tree.all_discarded_turns
        or any(sc.has_discarded_history for sc in tree.scopes.values())
        or any(cutoff is not None for cutoff in tree.clear_cutoffs.values())
    )


def _version_is_discarded_in_family(
    version: ArtifactVersion,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str] = frozenset(),
) -> bool:
    if extra_discarded_artifact_ids and version.artifact_id in extra_discarded_artifact_ids:
        return True
    producer_sid = str((version.producer or {}).get("session_id") or "")
    if producer_sid and producer_sid not in tree.discarded_sessions:
        scope = tree.scopes.get(producer_sid)
        if scope is None or not scope.has_discarded_history:
            return version.artifact_id in tree.discarded_artifact_ids
    return artifact_version_is_discarded(
        version,
        discarded_artifact_ids=tree.discarded_artifact_ids | extra_discarded_artifact_ids,
        discarded_calls_by_sid=tree.discarded_calls_by_sid,
        all_discarded_calls=tree.all_discarded_calls,
        discarded_turns_by_sid=tree.discarded_turns_by_sid,
        all_discarded_turns=tree.all_discarded_turns,
        excluded_sessions=tree.discarded_sessions,
        clear_cutoffs=tree.clear_cutoffs,
    )


def _before_change_wraps_discarded(
    record: ArtifactRecord,
    before_ver: ArtifactVersion,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str] = frozenset(),
) -> bool:
    """Return whether a ``used-before-change`` version captured a discarded file state."""
    if str((before_ver.producer or {}).get("designation") or "") != BEFORE_CHANGE:
        return False
    target_pkey = _path_key(before_ver.path)
    earlier = [
        v
        for v in record.versions
        if v.version < before_ver.version and _path_key(v.path) == target_pkey
    ]
    earlier.sort(key=lambda item: item.version, reverse=True)
    for prev in earlier:
        if _is_observed_version(prev):
            continue
        if _version_is_discarded_in_family(prev, tree, extra_discarded_artifact_ids):
            return True
        break
    if before_ver.sha256:
        has_discarded_sha = any(
            v.sha256 == before_ver.sha256
            and not _is_observed_version(v)
            and _version_is_discarded_in_family(v, tree, extra_discarded_artifact_ids)
            for v in earlier
        )
        has_active_sha = any(
            v.sha256 == before_ver.sha256
            and not _is_observed_version(v)
            and not _version_is_discarded_in_family(v, tree, extra_discarded_artifact_ids)
            for v in earlier
        )
        if has_discarded_sha and not has_active_sha:
            return True
    return False


def _version_is_contaminated_for_active(
    record: ArtifactRecord,
    version: ArtifactVersion,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str] = frozenset(),
) -> bool:
    return _version_is_discarded_in_family(
        version, tree, extra_discarded_artifact_ids
    ) or _before_change_wraps_discarded(record, version, tree, extra_discarded_artifact_ids)


def _version_note(version: ArtifactVersion) -> dict[str, Any]:
    evidence = version.evidence
    return FileVersion(
        int(evidence.size_bytes or 0),
        float(evidence.mtime or 0.0),
        evidence.sha256,
        version.artifact_id,
    ).to_note()


def _family_root_session_id(app: Any, sid: str) -> str:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None or not sid:
        return sid
    current = sid
    seen: set[str] = {current}
    for _ in range(_MAX_PARENT_HOPS):
        sess = sessions.get(current)
        if sess is None:
            break
        parent_sid = str(
            getattr(sess, "parent_session_id", "")
            or (sess.get("parent_session_id") if isinstance(sess, Mapping) else "")
            or ""
        )
        if not parent_sid or parent_sid in seen:
            break
        seen.add(parent_sid)
        current = parent_sid
    return current


def _resolve_live_family_tree(
    app: FastAPI,
    sid: str,
    *,
    registry: ArtifactRegistry,
) -> ActiveArtifactTree:
    """Resolve the active tree for ``sid``'s family while preserving direct audit of discarded children."""
    root_sid = _family_root_session_id(app, sid)
    tree = resolve_active_artifact_tree(
        app,
        root_sid,
        include_children=True,
        include_used=False,
        registry=registry,
    )
    if sid in tree.discarded_sessions:
        # Direct live inspection of a discarded child preserves its own audit history,
        # applying only rollbacks/clears within that child's own subtree.
        return resolve_active_artifact_tree(
            app,
            sid,
            include_children=True,
            include_used=False,
            registry=registry,
        )
    if sid not in tree.scopes and root_sid != sid:
        return resolve_active_artifact_tree(
            app,
            sid,
            include_children=True,
            include_used=False,
            registry=registry,
        )
    return tree


def _collect_family_workspace_ids(
    app: Any,
    tree: ActiveArtifactTree,
    *,
    target_sid: str = "",
    target_workspace_id: str = "",
    registry: ArtifactRegistry | None = None,
) -> set[str]:
    wids: set[str] = set()
    if target_workspace_id:
        wids.add(target_workspace_id)
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is not None:
        all_sids = {*tree.scopes.keys(), *tree.discarded_sessions}
        if target_sid:
            all_sids.add(target_sid)
        for s in all_sids:
            sess = sessions.get(s)
            if sess is None:
                continue
            wid = str(
                getattr(sess, "workspace_id", "")
                or (sess.get("workspace_id") if isinstance(sess, Mapping) else "")
                or ""
            )
            if wid:
                wids.add(wid)
    if not wids and registry is not None:
        for aid in tree.discarded_artifact_ids:
            found = registry.get_by_artifact_id(aid)
            if found is not None and found[0].workspace_id:
                wids.add(found[0].workspace_id)
    return wids


def _build_discard_index(
    *,
    tree: ActiveArtifactTree,
    registry: ArtifactRegistry | None,
    app: Any,
    target_sid: str,
    target_workspace_id: str = "",
    extra_discarded_artifact_ids: Collection[str] = (),
    extra_discarded_paths: Collection[str] = (),
) -> _FamilyDiffDiscardIndex:
    extra_aids = frozenset(str(a) for a in extra_discarded_artifact_ids if a)
    discarded_aids: set[str] = set(tree.discarded_artifact_ids) | set(extra_aids)
    discarded_paths: set[str] = {_path_key(p) for p in extra_discarded_paths if _path_key(p)}
    discarded_shas_by_path: dict[str, set[str]] = {}
    active_by_sid_call_path: dict[tuple[str, str, str], tuple[ArtifactRecord, ArtifactVersion]] = {}
    active_by_sid_path_sha: dict[tuple[str, str, str], tuple[ArtifactRecord, ArtifactVersion]] = {}

    if registry is not None:
        wids = _collect_family_workspace_ids(
            app,
            tree,
            target_sid=target_sid,
            target_workspace_id=target_workspace_id,
            registry=registry,
        )
        records: list[ArtifactRecord] = []
        seen_records: set[tuple[str, str]] = set()
        for wid in wids:
            for record in registry.list_for_workspace(wid):
                key = (record.workspace_id, record.name)
                if key not in seen_records:
                    seen_records.add(key)
                    records.append(record)
        for record in records:
            for version in record.versions:
                pkey = _path_key(version.path)
                is_disc = _version_is_discarded_in_family(version, tree, extra_aids)
                wraps_disc = _before_change_wraps_discarded(record, version, tree, extra_aids)
                if is_disc or wraps_disc:
                    discarded_aids.add(version.artifact_id)
                    if pkey:
                        discarded_paths.add(pkey)
                        if version.sha256:
                            discarded_shas_by_path.setdefault(pkey, set()).add(version.sha256)
                elif not _is_observed_version(version):
                    producer = version.producer or {}
                    psid = str(producer.get("session_id") or "")
                    pcid = str(producer.get("call_id") or "")
                    if psid and pkey:
                        if pcid:
                            prev = active_by_sid_call_path.get((psid, pcid, pkey))
                            if prev is None or version.version >= prev[1].version:
                                active_by_sid_call_path[(psid, pcid, pkey)] = (record, version)
                        if version.sha256:
                            prev_sha = active_by_sid_path_sha.get((psid, pkey, version.sha256))
                            if prev_sha is None or version.version >= prev_sha[1].version:
                                active_by_sid_path_sha[(psid, pkey, version.sha256)] = (
                                    record,
                                    version,
                                )

        # Also collect discarded file_change note after-hashes for non-artifact files.
        inspect_sids = set(tree.discarded_sessions) | {
            s for s, sc in tree.scopes.items() if sc.has_discarded_history
        }
        for isid in inspect_sids:
            scope = tree.scopes.get(isid)
            in_discarded_sess = isid in tree.discarded_sessions
            disc_calls = scope.discarded_call_ids if scope is not None else frozenset()
            disc_turns = scope_discarded_turn_ids(scope) if scope is not None else frozenset()
            cutoff = tree.clear_cutoffs.get(isid)
            for transform in registry.transforms_for_session(isid):
                tcid = str(transform.call_id or "")
                tturn = str(transform.turn_id or "")
                for note in transform.notes:
                    if note.get("reason") != FILE_CHANGE_NOTE:
                        continue
                    ncid = str(note.get("call_id") or tcid)
                    nturn = str(note.get("turn_id") or tturn)
                    note_discarded = (
                        in_discarded_sess
                        or (bool(ncid) and ncid in disc_calls)
                        or (bool(nturn) and nturn in disc_turns)
                        or (
                            cutoff is not None
                            and _moment(note.get("at")) > 0.0
                            and _moment(note.get("at")) <= cutoff
                            and (scope is None or nturn not in scope.retained_turn_ids)
                            and (scope is None or ncid not in scope.retained_call_ids)
                        )
                    )
                    if not note_discarded:
                        continue
                    pkey = _path_key(note.get("path"))
                    if not pkey:
                        continue
                    discarded_paths.add(pkey)
                    after = note.get("after")
                    if isinstance(after, Mapping):
                        asha = str(after.get("sha256") or "")
                        aaid = str(after.get("artifact_id") or "")
                        if asha:
                            discarded_shas_by_path.setdefault(pkey, set()).add(asha)
                        if aaid:
                            discarded_aids.add(aaid)

    return _FamilyDiffDiscardIndex(
        tree=tree,
        discarded_artifact_ids=frozenset(discarded_aids),
        discarded_paths=frozenset(discarded_paths),
        discarded_after_shas_by_path={k: frozenset(v) for k, v in discarded_shas_by_path.items()},
        active_produced_by_sid_call_path=active_by_sid_call_path,
        active_produced_by_sid_path_sha=active_by_sid_path_sha,
    )


def _row_is_discarded(
    row: Mapping[str, Any],
    *,
    sid: str,
    index: _FamilyDiffDiscardIndex,
    registry: ArtifactRegistry | None,
) -> bool:
    tree = index.tree
    if sid and sid in tree.discarded_sessions:
        return True
    scope: ActiveBranchScope | None = tree.scopes.get(sid) if sid else None
    call_id = str(row.get("call_id") or "")
    turn_id = str(row.get("turn_id") or "")
    message_id = str(row.get("message_id") or "")
    if scope is not None and scope.has_discarded_history:
        if call_id and call_id in scope.discarded_call_ids:
            return True
        if turn_id and turn_id in scope_discarded_turn_ids(scope):
            return True
        if message_id and message_id in scope.discarded_message_ids:
            return True
        cutoff = tree.clear_cutoffs.get(sid)
        if cutoff is not None:
            recorded_ts = _moment(row.get("recorded_at"))
            if (
                recorded_ts > 0.0
                and recorded_ts <= cutoff
                and (not turn_id or turn_id not in scope.retained_turn_ids)
                and (not call_id or call_id not in scope.retained_call_ids)
            ):
                return True

    candidate_aids: list[str] = []
    after = row.get("after")
    if isinstance(after, Mapping):
        after_aid = str(after.get("artifact_id") or "")
        if after_aid:
            candidate_aids.append(after_aid)
    row_aid = str(row.get("artifact_id") or "")
    if row_aid:
        candidate_aids.append(row_aid)
    row_id = str(row.get("id") or "")
    if not candidate_aids and row_id.startswith("chg_"):
        suffix = row_id.removeprefix("chg_")
        if suffix in index.discarded_artifact_ids:
            return True
        if registry is not None:
            found_id = registry.get_by_artifact_id(suffix)
            if found_id is not None and _version_is_contaminated_for_active(
                found_id[0], found_id[1], tree, index.discarded_artifact_ids
            ):
                return True

    for aid in candidate_aids:
        if aid in index.discarded_artifact_ids:
            return True
        if registry is not None:
            found = registry.get_by_artifact_id(aid)
            if found is not None and _version_is_contaminated_for_active(
                found[0], found[1], tree, index.discarded_artifact_ids
            ):
                return True
    return False


def _find_active_predecessor(
    record: ArtifactRecord,
    *,
    path_key: str,
    before_version_num: int,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str],
) -> tuple[ArtifactVersion | None, ArtifactVersion | None, list[ArtifactVersion]]:
    """Return ``(raw_prev, active_prev, earlier_versions)`` on ``path_key`` strictly before ``before_version_num``."""
    earlier = [
        v
        for v in record.versions
        if v.version < before_version_num and _path_key(v.path) == path_key
    ]
    earlier.sort(key=lambda item: item.version)
    raw_prev: ArtifactVersion | None = None
    active_prev: ArtifactVersion | None = None
    for ver in reversed(earlier):
        if _is_observed_version(ver):
            continue
        if raw_prev is None:
            raw_prev = ver
        if not _version_is_discarded_in_family(ver, tree, extra_discarded_artifact_ids):
            active_prev = ver
            break
    return raw_prev, active_prev, earlier


def _kept_artifact_path(
    app: Any,
    registry: ArtifactRegistry | None,
    workspace_id: str,
    version_note: Mapping[str, Any] | None,
) -> Path | None:
    if app is None or registry is None or not isinstance(version_note, Mapping):
        return None
    artifact_id = str(version_note.get("artifact_id") or "")
    if not artifact_id:
        return None
    found = registry.get_by_artifact_id(artifact_id)
    if found is None:
        return None
    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import resolve_owned_artifact_path  # noqa: PLC0415

    wid = workspace_id or found[0].workspace_id
    root = _workspace_root(app, wid)
    return resolve_owned_artifact_path(app, found[1], workspace_root=root)


def _compute_text_diff(
    app: Any,
    registry: ArtifactRegistry | None,
    workspace_id: str,
    before_note: Mapping[str, Any] | None,
    after_note: Mapping[str, Any] | None,
    filename: str,
) -> str:
    """Compute a unified diff from kept artifact bytes when both sides are readable small text."""
    texts: list[str] = []
    for version_note in (before_note, after_note):
        if not version_note:
            texts.append("")
            continue
        if int(version_note.get("size_bytes") or 0) > _TEXT_DIFF_LIMIT_BYTES:
            return ""
        kept = _kept_artifact_path(app, registry, workspace_id, version_note)
        if kept is None:
            return ""
        try:
            with open(win_extended_path(kept), encoding="utf-8", newline="") as handle:
                texts.append(handle.read())
        except (OSError, UnicodeDecodeError):
            return ""
    return unified_file_diff(texts[0], texts[1], filename)


def _apply_undo_disabled(row: dict[str, Any]) -> None:
    if str(row.get("status") or "") == "reverted":
        row["undo_available"] = False
        return
    row["undo_available"] = False
    row["undo_unavailable_reason"] = UNDO_EARLIER_UNKNOWN


def _resolve_after_record(
    row: Mapping[str, Any],
    *,
    sid: str,
    pkey: str,
    sha256_after: str,
    registry: ArtifactRegistry | None,
    index: _FamilyDiffDiscardIndex,
) -> tuple[ArtifactRecord, ArtifactVersion] | None:
    if registry is None:
        return None
    after = row.get("after")
    after_aid = str(after.get("artifact_id") or "") if isinstance(after, Mapping) else ""
    if after_aid:
        found = registry.get_by_artifact_id(after_aid)
        if found is not None:
            return found
    call_id = str(row.get("call_id") or "")
    if sid and call_id and pkey:
        by_call = index.active_produced_by_sid_call_path.get((sid, call_id, pkey))
        if by_call is not None:
            return by_call
    eff_after_sha = sha256_after or (
        str(after.get("sha256") or "") if isinstance(after, Mapping) else ""
    )
    if sid and pkey and eff_after_sha:
        by_sha = index.active_produced_by_sid_path_sha.get((sid, pkey, eff_after_sha))
        if by_sha is not None:
            return by_sha
    return None


def _reproject_row(
    row: Mapping[str, Any],
    *,
    sid: str,
    workspace_id: str,
    is_change_row: bool,
    index: _FamilyDiffDiscardIndex,
    registry: ArtifactRegistry | None,
    app: Any,
    live_meta: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Reproject one retained ``changes`` or ``diffs`` row if its earlier state is discarded/uncertain."""
    path = str(row.get("path") or "")
    pkey = _path_key(path)
    before = row.get("before") if isinstance(row.get("before"), Mapping) else None
    after = row.get("after") if isinstance(row.get("after"), Mapping) else None
    before_aid = str(before.get("artifact_id") or "") if before is not None else ""
    before_sha = (
        str(before.get("sha256") or "")
        if before is not None
        else str((live_meta or {}).get("sha256_before") or "")
    )
    after_sha = (
        str(after.get("sha256") or "")
        if after is not None
        else str((live_meta or {}).get("sha256_after") or "")
    )

    tree = index.tree
    extra_aids = index.discarded_artifact_ids
    before_found = (
        registry.get_by_artifact_id(before_aid) if (registry is not None and before_aid) else None
    )
    before_directly_discarded = bool(
        before_aid
        and (
            before_aid in extra_aids
            or (
                before_found is not None
                and _version_is_contaminated_for_active(
                    before_found[0], before_found[1], tree, extra_aids
                )
            )
        )
    )

    after_found = _resolve_after_record(
        row,
        sid=sid,
        pkey=pkey,
        sha256_after=after_sha,
        registry=registry,
        index=index,
    )

    raw_prev: ArtifactVersion | None = None
    active_prev: ArtifactVersion | None = None
    earlier_versions: list[ArtifactVersion] = []
    lineage_known = False

    if after_found is not None:
        record, after_ver = after_found
        raw_prev, active_prev, earlier_versions = _find_active_predecessor(
            record,
            path_key=pkey or _path_key(after_ver.path),
            before_version_num=after_ver.version,
            tree=tree,
            extra_discarded_artifact_ids=extra_aids,
        )
        lineage_known = True
    elif before_found is not None and (after is None and str(row.get("kind") or "") == "deleted"):
        # Retained deletion after a discarded write: resolve active predecessor before the deleted state.
        record, before_ver = before_found
        raw_prev, active_prev, earlier_versions = _find_active_predecessor(
            record,
            path_key=pkey or _path_key(before_ver.path),
            before_version_num=before_ver.version,
            tree=tree,
            extra_discarded_artifact_ids=extra_aids,
        )
        lineage_known = True

    raw_prev_discarded = bool(
        raw_prev is not None and _version_is_discarded_in_family(raw_prev, tree, extra_aids)
    )
    discarded_shas_for_path = index.discarded_after_shas_by_path.get(pkey, frozenset())
    before_sha_contaminated = bool(
        before_sha
        and before_sha in discarded_shas_for_path
        and (active_prev is None or active_prev.sha256 != before_sha)
        and (not before_aid or before_directly_discarded or raw_prev_discarded)
    )
    has_unverified_before = bool(registry is None or not before_sha)
    stale_uncertain = bool(
        not lineage_known
        and has_unverified_before
        and pkey
        and pkey in index.discarded_paths
        and not bool(row.get("created"))
        and (before is not None or bool(row.get("unified_diff")))
    )

    contaminated = (
        before_directly_discarded
        or raw_prev_discarded
        or before_sha_contaminated
        or stale_uncertain
    )
    if not contaminated:
        return dict(row), False

    updated = dict(row)
    filename = Path(path).name if path else "file"

    # Outcome 1: clean active prior version exists on the same path.
    if lineage_known and active_prev is not None:
        new_before = _version_note(active_prev)
        new_after: Mapping[str, Any] | None = (
            _version_note(after_found[1]) if after_found is not None else after
        )
        new_diff = _compute_text_diff(
            app,
            registry,
            workspace_id,
            new_before,
            new_after,
            filename,
        )
        added, removed = diff_counts(new_diff)
        updated["unified_diff"] = new_diff
        updated["lines_added"] = added
        updated["lines_removed"] = removed
        updated["created"] = False
        if is_change_row:
            updated["before"] = new_before
            if after_found is not None and "after" in updated:
                updated["after"] = dict(new_after) if new_after is not None else None
            if updated.get("kind") != "deleted":
                updated["kind"] = "modified"
        _apply_undo_disabled(updated)
        return updated, True

    # Outcome 2: lineage proves the file was created from scratch by a discarded branch
    # (no pre-existing untracked observation before it) and has no active predecessor.
    first_earlier = earlier_versions[0] if earlier_versions else None
    can_reproject_as_created = bool(
        lineage_known
        and after_found is not None
        and first_earlier is not None
        and not _is_observed_version(first_earlier)
        and first_earlier.prior_version is None
        and str(row.get("kind") or "") != "deleted"
    )
    if can_reproject_as_created and after_found is not None:
        new_after = _version_note(after_found[1])
        new_diff = _compute_text_diff(
            app,
            registry,
            workspace_id,
            None,
            new_after,
            filename,
        )
        added, removed = diff_counts(new_diff)
        updated["unified_diff"] = new_diff
        updated["lines_added"] = added
        updated["lines_removed"] = removed
        updated["created"] = True
        if is_change_row:
            updated["before"] = None
            updated["kind"] = "created"
            if "after" in updated:
                updated["after"] = dict(new_after)
        _apply_undo_disabled(updated)
        return updated, True

    # Outcome 3: earlier state is missing or uncertain -> fail closed with zero leak.
    updated["unified_diff"] = ""
    updated["lines_added"] = 0
    updated["lines_removed"] = 0
    updated["created"] = False
    if is_change_row:
        if "before" in updated:
            updated["before"] = None
        if updated.get("kind") == "created":
            updated["kind"] = "modified"
    _apply_undo_disabled(updated)
    return updated, True


def project_diffs_payload_active(
    diffs: Sequence[Mapping[str, Any]],
    changes: Sequence[Mapping[str, Any]],
    *,
    sid: str,
    tree: ActiveArtifactTree,
    registry: ArtifactRegistry | None = None,
    app: Any = None,
    workspace_id: str = "",
    extra_discarded_artifact_ids: Collection[str] = (),
    extra_discarded_paths: Collection[str] = (),
    live_rows_by_id: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Project ``(diffs, changes)`` for ``sid`` onto the active session family.

    Returns ``(projected_diffs, projected_changes, changed)``. Never mutates inputs,
    registry records, ``TransformRecord`` notes, or live file-change ledgers.
    """
    if not diffs and not changes:
        return [], [], False
    if not _tree_has_discards(tree, extra_discarded_artifact_ids):
        return [dict(r) for r in diffs], [dict(r) for r in changes], False
    if sid and sid in tree.discarded_sessions:
        return [], [], bool(diffs or changes)

    extra_paths = set(extra_discarded_paths)
    # Seed extra_paths from any discarded rows already present in this payload
    # so stale snapshots without a live registry still know which paths were touched.
    index = _build_discard_index(
        tree=tree,
        registry=registry,
        app=app,
        target_sid=sid,
        target_workspace_id=workspace_id,
        extra_discarded_artifact_ids=extra_discarded_artifact_ids,
        extra_discarded_paths=extra_paths,
    )

    discovered_paths: set[str] = set()
    kept_raw_changes: list[Mapping[str, Any]] = []
    changed = False
    for row in changes:
        if _row_is_discarded(row, sid=sid, index=index, registry=registry):
            changed = True
            pkey = _path_key(row.get("path"))
            if pkey:
                discovered_paths.add(pkey)
            continue
        kept_raw_changes.append(row)

    kept_raw_diffs: list[Mapping[str, Any]] = []
    for row in diffs:
        if _row_is_discarded(row, sid=sid, index=index, registry=registry):
            changed = True
            pkey = _path_key(row.get("path"))
            if pkey:
                discovered_paths.add(pkey)
            continue
        kept_raw_diffs.append(row)

    if discovered_paths - index.discarded_paths:
        index = _FamilyDiffDiscardIndex(
            tree=index.tree,
            discarded_artifact_ids=index.discarded_artifact_ids,
            discarded_paths=index.discarded_paths | frozenset(discovered_paths),
            discarded_after_shas_by_path=index.discarded_after_shas_by_path,
            active_produced_by_sid_call_path=index.active_produced_by_sid_call_path,
            active_produced_by_sid_path_sha=index.active_produced_by_sid_path_sha,
        )

    projected_changes: list[dict[str, Any]] = []
    reprojected_by_id: dict[str, dict[str, Any]] = {}
    reprojected_by_call_path: dict[tuple[str, str], dict[str, Any]] = {}
    live_map = live_rows_by_id or {}

    for row in kept_raw_changes:
        rid = str(row.get("id") or "")
        next_row, row_changed = _reproject_row(
            row,
            sid=sid,
            workspace_id=workspace_id,
            is_change_row=True,
            index=index,
            registry=registry,
            app=app,
            live_meta=live_map.get(rid),
        )
        if row_changed:
            changed = True
            if rid:
                reprojected_by_id[rid] = next_row
            cid = str(next_row.get("call_id") or "")
            pkey = _path_key(next_row.get("path"))
            if cid and pkey:
                reprojected_by_call_path[(cid, pkey)] = next_row
        projected_changes.append(next_row)

    projected_diffs: list[dict[str, Any]] = []
    for row in kept_raw_diffs:
        rid = str(row.get("id") or "")
        cid = str(row.get("call_id") or "")
        pkey = _path_key(row.get("path"))
        matched = reprojected_by_id.get(rid) or (
            reprojected_by_call_path.get((cid, pkey)) if (cid and pkey) else None
        )
        if matched is not None:
            updated = dict(row)
            updated["unified_diff"] = matched.get("unified_diff", "")
            updated["lines_added"] = int(matched.get("lines_added") or 0)
            updated["lines_removed"] = int(matched.get("lines_removed") or 0)
            updated["created"] = bool(matched.get("created"))
            _apply_undo_disabled(updated)
            projected_diffs.append(updated)
            changed = True
            continue
        next_diff, diff_changed = _reproject_row(
            row,
            sid=sid,
            workspace_id=workspace_id,
            is_change_row=False,
            index=index,
            registry=registry,
            app=app,
            live_meta=live_map.get(rid),
        )
        if diff_changed:
            changed = True
        projected_diffs.append(next_diff)

    return projected_diffs, projected_changes, changed


def project_session_diffs_active(
    app: FastAPI,
    session: Any,
    diffs: Sequence[Mapping[str, Any]],
    changes: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Project live ``GET /v1/sessions/{sid}/diffs`` and ``.../messages/{mid}/diffs`` rows."""
    if not diffs and not changes:
        return [], []
    sid = str(
        getattr(session, "id", "") or (session.get("id") if isinstance(session, Mapping) else "")
    )
    if not sid:
        return [dict(r) for r in diffs], [dict(r) for r in changes]
    workspace_id = str(
        getattr(session, "workspace_id", "")
        or (session.get("workspace_id") if isinstance(session, Mapping) else "")
        or ""
    )
    registry = get_registry(app)
    tree = _resolve_live_family_tree(app, sid, registry=registry)
    if not _tree_has_discards(tree):
        return [dict(r) for r in diffs], [dict(r) for r in changes]
    live_rows_by_id = {
        str(row.get("id") or ""): row
        for row in file_change_rows(app, sid)
        if isinstance(row, Mapping) and row.get("id")
    }
    projected_diffs, projected_changes, _ = project_diffs_payload_active(
        diffs,
        changes,
        sid=sid,
        tree=tree,
        registry=registry,
        app=app,
        workspace_id=workspace_id,
        live_rows_by_id=live_rows_by_id,
    )
    return projected_diffs, projected_changes


def artifact_id_is_discarded_for_active_export(
    registry: ArtifactRegistry,
    artifact_id: str,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str] = frozenset(),
) -> bool:
    """Return whether ``artifact_id`` belongs to a discarded branch or wraps a discarded state."""
    if not artifact_id:
        return False
    if artifact_id in tree.discarded_artifact_ids or artifact_id in extra_discarded_artifact_ids:
        return True
    found = registry.get_by_artifact_id(artifact_id)
    if found is None:
        return False
    return _version_is_contaminated_for_active(
        found[0], found[1], tree, extra_discarded_artifact_ids
    )


def project_transform_payload_active(
    payload: Mapping[str, Any],
    *,
    registry: ArtifactRegistry,
    tree: ActiveArtifactTree,
    extra_discarded_artifact_ids: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Return a non-mutating copy of one ``TransformRecord.to_payload()`` scrubbed for export.

    Reprojects ``file_change`` note ``before`` pointers and ``used`` edges away from
    discarded sibling or rewound versions (and ``used-before-change`` wrappers of them)
    onto the active predecessor when known, or omits them when missing/uncertain.
    """
    if not _tree_has_discards(tree, extra_discarded_artifact_ids):
        return dict(payload)

    extra_aids = tree.discarded_artifact_ids | extra_discarded_artifact_ids
    result = dict(payload)

    raw_generated = payload.get("generated")
    if isinstance(raw_generated, list):
        result["generated"] = [
            edge
            for edge in raw_generated
            if not (
                isinstance(edge, Mapping)
                and edge.get("artifact_id")
                and artifact_id_is_discarded_for_active_export(
                    registry, str(edge["artifact_id"]), tree, extra_aids
                )
            )
        ]

    raw_used = payload.get("used")
    if isinstance(raw_used, list):
        next_used: list[Any] = []
        seen_used_aids: set[str] = set()
        for edge in raw_used:
            if not isinstance(edge, Mapping):
                next_used.append(edge)
                continue
            aid = str(edge.get("artifact_id") or "")
            if aid and artifact_id_is_discarded_for_active_export(registry, aid, tree, extra_aids):
                found = registry.get_by_artifact_id(aid)
                if found is not None:
                    record, ver = found
                    _, active_prev, _ = _find_active_predecessor(
                        record,
                        path_key=_path_key(ver.path or edge.get("path")),
                        before_version_num=ver.version,
                        tree=tree,
                        extra_discarded_artifact_ids=extra_aids,
                    )
                    if active_prev is not None and active_prev.artifact_id not in seen_used_aids:
                        seen_used_aids.add(active_prev.artifact_id)
                        next_used.append(
                            {
                                **edge,
                                "artifact_id": active_prev.artifact_id,
                                "sha256": active_prev.sha256,
                            }
                        )
                continue
            if aid:
                seen_used_aids.add(aid)
            next_used.append(edge)
        result["used"] = next_used

    raw_notes = payload.get("notes")
    if isinstance(raw_notes, list):
        next_notes: list[Any] = []
        for note in raw_notes:
            if not isinstance(note, Mapping) or note.get("reason") != FILE_CHANGE_NOTE:
                next_notes.append(note)
                continue
            updated_note = dict(note)
            before = note.get("before")
            after = note.get("after")
            before_aid = str(before.get("artifact_id") or "") if isinstance(before, Mapping) else ""
            after_aid = str(after.get("artifact_id") or "") if isinstance(after, Mapping) else ""
            pkey = _path_key(note.get("path"))
            before_contaminated = bool(
                before_aid
                and artifact_id_is_discarded_for_active_export(
                    registry, before_aid, tree, extra_aids
                )
            )
            after_found = registry.get_by_artifact_id(after_aid) if after_aid else None
            raw_prev: ArtifactVersion | None = None
            active_prev: ArtifactVersion | None = None
            if after_found is not None:
                raw_prev, active_prev, _ = _find_active_predecessor(
                    after_found[0],
                    path_key=pkey or _path_key(after_found[1].path),
                    before_version_num=after_found[1].version,
                    tree=tree,
                    extra_discarded_artifact_ids=extra_aids,
                )
            elif before_contaminated and before_aid:
                before_found = registry.get_by_artifact_id(before_aid)
                if before_found is not None:
                    raw_prev, active_prev, _ = _find_active_predecessor(
                        before_found[0],
                        path_key=pkey or _path_key(before_found[1].path),
                        before_version_num=before_found[1].version,
                        tree=tree,
                        extra_discarded_artifact_ids=extra_aids,
                    )
            raw_prev_discarded = bool(
                raw_prev is not None and _version_is_discarded_in_family(raw_prev, tree, extra_aids)
            )
            if before_contaminated or raw_prev_discarded:
                updated_note["before"] = (
                    _version_note(active_prev) if active_prev is not None else None
                )
            next_notes.append(updated_note)
        result["notes"] = next_notes

    return result


def collect_snapshot_discarded_paths(
    *,
    discarded_paths_by_wid: Mapping[str, Iterable[str]],
    workspace_roots: Mapping[str, str],
) -> frozenset[str]:
    """Expand workspace-relative discarded paths into normalized absolute path keys."""
    out: set[str] = set()
    for wid, rel_paths in discarded_paths_by_wid.items():
        root = workspace_roots.get(wid, "")
        for rel in rel_paths:
            if not rel:
                continue
            if root:
                out.add(_path_key(Path(root) / rel))
            out.add(_path_key(rel))
    return frozenset(p for p in out if p)


__all__ = [
    "artifact_id_is_discarded_for_active_export",
    "collect_snapshot_discarded_paths",
    "project_diffs_payload_active",
    "project_session_diffs_active",
    "project_transform_payload_active",
]
