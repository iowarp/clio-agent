"""Session-scoped effect selection and streamed, portable ZIP archives."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.artifacts.cas import CASStore
from clio_agent.gact.artifacts.export import register_export_gc_roots
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.artifacts.storage import (
    resolve_owned_artifact_path,
    resolve_workspace_state_artifact_path,
)
from clio_agent.gact.browser.redact import redact_export_urls, redact_text_urls
from clio_agent.gact.legacy_transcript_bound import LEGACY_SPILL_SUBDIR, legacy_spill_dir
from clio_agent.gact.routes.workspace_file_policy import is_internal_workspace_file_directory
from clio_agent.gact.session_export_document_media import (
    DocumentRenderIndex,
    can_scrub_archive_text_file,
    scrub_binary_or_text_bytes,
    scrub_snapshot_document_renders,
    scrub_transcript_document_renders,
)
from clio_agent.gact.session_export_recorded_read import (
    recorded_read_bytes,
    recorded_read_bytes_for_path,
)
from clio_agent.gact.session_export_tool_outputs import (
    ReferencedToolOutputs,
    referenced_tool_outputs,
)
from clio_agent.gact.session_export_viewer import write_archive_review
from clio_agent.platform_paths import path_is_within, win_extended_path
from clio_agent.tools.servers.shell_spill_store import spill_directory

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi import FastAPI

    from clio_agent.gact.artifacts.records import ArtifactRecord, ArtifactVersion
    from clio_agent.gact.session_export_active import ActiveBranchScope

ExportMode = Literal["transcript", "effects", "full"]
_EXCLUDED_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".clio"})
# CLIO service storage (``.clio-*``, including the sandbox child credential cache).
_EXCLUDED_DIR_PATTERNS = (".clio-*",)
_EXTENDED_PREFIX = "\\\\?\\"
_UNC_EXTENDED_PREFIX = "\\\\?\\UNC\\"
_CHUNK_BYTES = 1024 * 1024
_SPOOL_MEMORY_BYTES = 8 * 1024 * 1024


def build_session_export_with_summary(
    app: FastAPI,
    transcript: dict[str, Any],
    mode: ExportMode,
    visual_review: dict[str, Any] | None = None,
    *,
    omit_document_content: bool = False,
    omit_document_renders: bool = False,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Deliver one HTML for Transcript, or a ZIP for Effects/Full, plus omission counts."""
    omit = bool(omit_document_content or omit_document_renders)
    path, summary = build_archive_with_summary(
        app,
        transcript,
        mode,
        visual_review,
        omit_document_content=omit,
        active_scopes=active_scopes,
    )
    if mode != "transcript":
        return path, summary
    fd, filename = tempfile.mkstemp(prefix="clio-session-export-", suffix=".html")
    os.close(fd)
    result = Path(filename)
    try:
        with (
            zipfile.ZipFile(path) as archive,
            archive.open("index.html") as source,
            result.open("wb") as target,
        ):
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                target.write(chunk)
        return result, summary
    except BaseException:
        result.unlink(missing_ok=True)
        raise
    finally:
        path.unlink(missing_ok=True)


def build_session_export(
    app: FastAPI,
    transcript: dict[str, Any],
    mode: ExportMode,
    visual_review: dict[str, Any] | None = None,
    *,
    omit_document_content: bool = False,
    omit_document_renders: bool = False,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> Path:
    """Deliver one HTML for Transcript, or a file bundle for Effects and Full."""
    path, _ = build_session_export_with_summary(
        app,
        transcript,
        mode,
        visual_review,
        omit_document_content=omit_document_content,
        omit_document_renders=omit_document_renders,
        active_scopes=active_scopes,
    )
    return path


def _segment(value: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in value).strip(".") or "file"


def _roots(app: FastAPI, wid: str) -> list[Path]:
    ws = app.state.workspaces.get(wid)
    if ws is None:
        return []
    values = [ws.root_path, *(ws.config.get("granted_write_roots", []) or [])]
    return list(dict.fromkeys(Path(p).resolve() for p in values if str(p).strip()))


def _artifact_ids(value: Any) -> set[str]:
    if isinstance(value, str) and value.startswith("artifact://artifact_"):
        return {value.removeprefix("artifact://").split("/")[0]}
    if isinstance(value, dict):
        return {
            str(item)
            for key, item in value.items()
            if key == "artifact_id" and isinstance(item, str) and item
        }.union(*(_artifact_ids(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_artifact_ids(item) for item in value))
    return set()


def _effects(
    app: FastAPI,
    transcript: dict[str, Any],
    *,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
    excluded_sessions: frozenset[str] | None = None,
) -> tuple[set[str], list[dict[str, Any]]]:
    from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
        build_active_artifact_tree_from_scopes,
    )
    from clio_agent.gact.session_diffs_active import (  # noqa: PLC0415
        artifact_id_is_discarded_for_active_export,
        project_transform_payload_active,
    )
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        artifact_version_is_discarded,
        excluded_descendant_ids,
        resolve_export_scopes,
        scope_discarded_artifact_ids,
        scope_discarded_turn_ids,
    )

    scopes = resolve_export_scopes(app, transcript, active_scopes=active_scopes)
    root_sid = str(transcript["session"]["id"])
    excluded = (
        excluded_sessions
        if excluded_sessions is not None
        else excluded_descendant_ids(app, root_sid, scopes)
    )
    active_tree = build_active_artifact_tree_from_scopes(
        root_sid,
        scopes,
        discarded_sessions=excluded,
    )
    registry = get_registry(app)
    ids = {
        aid
        for aid in _artifact_ids(transcript)
        if not artifact_id_is_discarded_for_active_export(registry, aid, active_tree)
    }
    transforms: dict[str, dict[str, Any]] = {}
    for row in [transcript, *transcript["children"]]:
        sid = row["session"]["id"]
        scope = scopes[sid]
        if not scope.has_discarded_history:
            for aid in registry.used_artifact_ids_for_session(sid):
                if not artifact_id_is_discarded_for_active_export(registry, aid, active_tree):
                    ids.add(aid)
            for transform in registry.transforms_for_session(sid):
                payload = project_transform_payload_active(
                    transform.to_payload(), registry=registry, tree=active_tree
                )
                transforms[transform.call_id] = payload
                for edge in [*payload.get("used", []), *payload.get("generated", [])]:
                    eaid = str(edge.get("artifact_id") or "") if isinstance(edge, Mapping) else ""
                    if eaid and not artifact_id_is_discarded_for_active_export(
                        registry, eaid, active_tree
                    ):
                        ids.add(eaid)
            # Minted versions without a transform still have a producer session.
            for record in registry.list_for_workspace(row["session"]["workspace_id"]):
                for v in record.versions:
                    if v.producer.get("session_id") != sid:
                        continue
                    if artifact_id_is_discarded_for_active_export(
                        registry, v.artifact_id, active_tree
                    ):
                        continue
                    ids.add(v.artifact_id)
            continue

        retained_cids = scope.retained_call_ids | {
            str(tr.get("call_id") or "")
            for tr in row.get("tool_records", [])
            if isinstance(tr, dict) and tr.get("call_id")
        }
        discarded_aids = scope_discarded_artifact_ids(scope)
        discarded_turns = scope_discarded_turn_ids(scope)
        discarded_calls_by_sid = (
            {sid: scope.discarded_call_ids} if scope.discarded_call_ids else None
        )
        discarded_turns_by_sid = {sid: discarded_turns} if discarded_turns else None
        for transform in registry.transforms_for_session(sid):
            cid = str(transform.call_id or "")
            if cid in scope.discarded_call_ids or (cid and cid not in retained_cids):
                continue
            payload = project_transform_payload_active(
                transform.to_payload(), registry=registry, tree=active_tree
            )
            transforms[transform.call_id] = payload
            for edge in [*payload.get("used", []), *payload.get("generated", [])]:
                eaid = str(edge.get("artifact_id") or "") if isinstance(edge, Mapping) else ""
                if eaid and not artifact_id_is_discarded_for_active_export(
                    registry, eaid, active_tree
                ):
                    ids.add(eaid)
        for record in registry.list_for_workspace(row["session"]["workspace_id"]):
            for v in record.versions:
                if v.producer.get("session_id") != sid:
                    continue
                if artifact_version_is_discarded(
                    v,
                    discarded_artifact_ids=discarded_aids,
                    discarded_calls_by_sid=discarded_calls_by_sid,
                    discarded_turns_by_sid=discarded_turns_by_sid,
                ) or artifact_id_is_discarded_for_active_export(
                    registry, v.artifact_id, active_tree
                ):
                    continue
                pcid = str(v.producer.get("call_id") or "")
                if pcid and pcid not in retained_cids:
                    continue
                ids.add(v.artifact_id)
    # Close only the producing inputs, not unrelated versions or sibling outputs.
    visited: set[str] = set()
    pending = list(ids)
    while pending:
        aid = pending.pop()
        if aid in visited:
            continue
        visited.add(aid)
        if artifact_id_is_discarded_for_active_export(registry, aid, active_tree):
            ids.discard(aid)
            continue
        found = registry.get_by_artifact_id(aid)
        if found is None:
            continue
        _, version = found
        call_id = str(version.producer.get("call_id") or "")
        transform = registry.get_transform(call_id)
        if transform is not None:
            tsid = str(transform.session_id or "")
            if tsid in active_tree.discarded_sessions or (
                call_id and call_id in active_tree.discarded_calls_by_sid.get(tsid, ())
            ):
                continue
            payload = project_transform_payload_active(
                transform.to_payload(), registry=registry, tree=active_tree
            )
            transforms[call_id] = payload
            for edge in payload.get("used", []):
                eaid = str(edge.get("artifact_id") or "") if isinstance(edge, Mapping) else ""
                if (
                    eaid
                    and eaid not in ids
                    and not artifact_id_is_discarded_for_active_export(registry, eaid, active_tree)
                ):
                    ids.add(eaid)
                    pending.append(eaid)
    return ids, list(transforms.values())


def _write_bytes_stream(archive: zipfile.ZipFile, name: str, chunks: Any) -> dict[str, Any]:
    digest = hashlib.sha256()
    size = 0
    buf = bytearray()
    with archive.open(name, "w", force_zip64=True) as target:
        for piece in chunks:
            raw = piece.encode("utf-8") if isinstance(piece, str) else piece
            buf.extend(raw)
            if len(buf) >= _CHUNK_BYTES:
                data = bytes(buf)
                buf.clear()
                digest.update(data)
                size += len(data)
                target.write(data)
        if buf:
            data = bytes(buf)
            buf.clear()
            digest.update(data)
            size += len(data)
            target.write(data)
    return {"archive_path": name, "bytes": size, "sha256": digest.hexdigest()}


def _iter_json_chunks(value: Any, *, indent: int | None = None) -> Any:
    encoder = json.JSONEncoder(ensure_ascii=False, indent=indent)
    yield from encoder.iterencode(value)


def _iter_jsonl_chunks(rows: list[dict[str, Any]]) -> Any:
    encoder = json.JSONEncoder(ensure_ascii=False)
    for row in rows:
        yield from encoder.iterencode(row)
        yield "\n"


def _resolve_workspace_cas_blob(roots: list[Path], sha256: str | None) -> Path | None:
    """Return an existing CAS blob for ``sha256`` in this workspace's primary root, if any."""
    if not roots or not sha256:
        return None
    blob = CASStore(roots[0]).blob_path(sha256)
    return blob if Path(win_extended_path(blob)).is_file() else None


def _write_recorded_bytes(
    archive: zipfile.ZipFile,
    payload: bytes,
    name: str,
    *,
    suffix: str,
    expected_sha: str,
    render_index: DocumentRenderIndex | None = None,
) -> dict[str, Any]:
    """Write already hash-verified recorded bytes to ``archive``, preserving redaction."""
    out_bytes = payload
    redacted = False
    if render_index is not None and render_index.has_passage_index:
        out_bytes, redacted = scrub_binary_or_text_bytes(payload, suffix=suffix, index=render_index)
    archive.writestr(name, out_bytes)
    out_sha = hashlib.sha256(out_bytes).hexdigest() if redacted else expected_sha
    entry: dict[str, Any] = {"archive_path": name, "bytes": len(out_bytes), "sha256": out_sha}
    if redacted:
        entry["redacted"] = True
    return entry


def _resolve_artifact_candidates(
    app: FastAPI,
    record: ArtifactRecord,
    version: ArtifactVersion,
) -> tuple[Path | None, bool, list[tuple[str, Path]]]:
    """Return ``(candidate, candidate_in_roots, immutable_stores)`` for ``version``."""
    roots = _roots(app, record.workspace_id)
    primary = roots[0] if roots else None
    owned = resolve_owned_artifact_path(app, version, workspace_root=primary)
    candidate = Path(version.path).resolve() if version.path else None
    candidate_in_roots = candidate is not None and any(
        path_is_within(candidate, root) for root in roots
    )
    managed = resolve_workspace_state_artifact_path(version, workspace_root=primary)
    cas_blob = (
        _resolve_workspace_cas_blob(roots, version.sha256)
        if owned is None and candidate_in_roots and version.sha256
        else None
    )
    stores = [
        (kind, store_path)
        for kind, store_path in (
            ("provider_owned", owned),
            ("workspace_cas", cas_blob),
            ("workspace_state", managed),
        )
        if store_path is not None
    ]
    return candidate, candidate_in_roots, stores


def _recorded_read_for_artifact(
    transcript: dict[str, Any],
    version: ArtifactVersion,
    *,
    candidate_in_roots: bool,
) -> tuple[bytes, str] | None:
    retained = recorded_read_bytes(transcript, version)
    if retained is not None:
        return retained, str((version.producer or {}).get("call_id") or "")
    if candidate_in_roots and version.path and version.sha256:
        return recorded_read_bytes_for_path(transcript, version.path, version.sha256)
    return None


def _archive_verified_version(
    archive: zipfile.ZipFile,
    name: str,
    *,
    logical_path: Path,
    expected_sha: str | None,
    stores: Sequence[tuple[str, Path]],
    recorded_read: tuple[bytes, str] | None,
    fallback_source: Path | None,
    render_index: DocumentRenderIndex | None,
    mismatch_reason: str,
) -> tuple[dict[str, Any] | None, str, Path | None, str, dict[str, Any] | None]:
    """Archive verified bytes preferring immutable stores, then recorded reads, then disk."""
    last_failure: dict[str, Any] | None = None
    for source_kind, store_path in stores:
        if not Path(win_extended_path(store_path)).is_file():
            continue
        entry = _write_file(
            archive,
            store_path,
            name,
            expected_sha=expected_sha,
            render_index=render_index,
            logical_path=logical_path,
            mismatch_reason=mismatch_reason,
        )
        if "reason" not in entry:
            return entry, source_kind, store_path, "", None
        last_failure = entry
    if recorded_read is not None and expected_sha:
        payload, call_id = recorded_read
        entry = _write_recorded_bytes(
            archive,
            payload,
            name,
            suffix=logical_path.suffix,
            expected_sha=expected_sha,
            render_index=render_index,
        )
        return entry, "recorded_tool_read", None, call_id, None
    if fallback_source is not None and Path(win_extended_path(fallback_source)).is_file():
        entry = _write_file(
            archive,
            fallback_source,
            name,
            expected_sha=expected_sha,
            render_index=render_index,
            logical_path=logical_path,
            mismatch_reason=mismatch_reason,
        )
        if "reason" not in entry:
            return entry, "workspace", fallback_source, "", None
        last_failure = entry
    return None, "", None, "", last_failure


def _write_file(
    archive: zipfile.ZipFile,
    source: Path,
    name: str,
    *,
    expected_sha: str | None = None,
    render_index: DocumentRenderIndex | None = None,
    try_scrub_utf8: bool = False,
    logical_path: Path | None = None,
    mismatch_reason: str = "recorded_bytes_changed",
    unreadable_reason: str | None = None,
) -> dict[str, Any]:
    """Verify and archive ``source`` without leaving stray bytes on mismatch or read error.

    Returns an archived-file entry dict on success, or an omission dict containing
    ``"reason"`` when the source cannot be read stably or does not match
    ``expected_sha``. Only source-side errors and digest mismatches become
    omissions; spool or archive write failures still raise.
    """
    ext_source = Path(win_extended_path(source))
    read_fail_reason = unreadable_reason or (
        "tool_output_unreadable" if try_scrub_utf8 else "unreadable_file"
    )
    scrub_path = logical_path or source
    try:
        before = ext_source.stat()
    except OSError as error:
        return _unreadable(source, error, read_fail_reason)
    scrub_renders = (
        render_index is not None
        and render_index.has_passage_index
        and (try_scrub_utf8 or can_scrub_archive_text_file(scrub_path))
    )
    scrub_urls = try_scrub_utf8 and expected_sha is None
    if before.st_size <= 32 * 1024 * 1024 and (scrub_renders or scrub_urls):
        try:
            raw = ext_source.read_bytes()
            after = ext_source.stat()
        except OSError as error:
            return _unreadable(source, error, read_fail_reason)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
            len(raw) != after.st_size
        ):
            return {"path": _display_path(source), "reason": "changed_during_export"}
        raw_sha = hashlib.sha256(raw).hexdigest()
        if expected_sha and raw_sha != expected_sha:
            return {
                "path": _display_path(source),
                "reason": mismatch_reason,
                "expected_sha256": expected_sha,
                "actual_sha256": raw_sha,
            }
        out_bytes = raw
        redacted = False
        if scrub_renders and render_index is not None:
            out_bytes, redacted = scrub_binary_or_text_bytes(
                out_bytes, suffix=scrub_path.suffix, index=render_index
            )
        if scrub_urls:
            try:
                decoded = out_bytes.decode("utf-8")
            except UnicodeDecodeError:
                decoded = ""
            if decoded:
                scrubbed = redact_text_urls(decoded, include_loopback=True)
                if scrubbed != decoded:
                    out_bytes = scrubbed.encode("utf-8")
                    redacted = True
        archive.writestr(name, out_bytes)
        out_sha = hashlib.sha256(out_bytes).hexdigest() if redacted else raw_sha
        entry: dict[str, Any] = {"archive_path": name, "bytes": len(out_bytes), "sha256": out_sha}
        if redacted:
            entry["redacted"] = True
        return entry

    # Spool and verify before opening the ZIP entry so unreadable, changing, or
    # mismatched bytes never land inside the archive.
    digest = hashlib.sha256()
    size = 0
    with tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES) as spool:
        try:
            before = ext_source.stat()
            stream = ext_source.open("rb")
        except OSError as error:
            return _unreadable(source, error, read_fail_reason)
        with stream:
            while True:
                try:
                    chunk = stream.read(_CHUNK_BYTES)
                except OSError as error:
                    return _unreadable(source, error, read_fail_reason)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
                spool.write(chunk)
        try:
            after = ext_source.stat()
        except OSError as error:
            return _unreadable(source, error, read_fail_reason)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or (
            size != after.st_size
        ):
            return {"path": _display_path(source), "reason": "changed_during_export"}
        raw_sha = digest.hexdigest()
        if expected_sha and raw_sha != expected_sha:
            return {
                "path": _display_path(source),
                "reason": mismatch_reason,
                "expected_sha256": expected_sha,
                "actual_sha256": raw_sha,
            }
        spool.seek(0)
        with archive.open(name, "w", force_zip64=True) as target:
            shutil.copyfileobj(spool, target, _CHUNK_BYTES)
    return {"archive_path": name, "bytes": size, "sha256": raw_sha}


def _stat_is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _is_link(path: Path) -> bool:
    return _stat_is_link(path.lstat())


def _display_path(path: Path) -> str:
    r"""Report a path in its ordinary form, without the win32 ``\\?\`` prefix."""
    text = str(path)
    if text.startswith(_UNC_EXTENDED_PREFIX):
        return "\\\\" + text[len(_UNC_EXTENDED_PREFIX) :]
    return text.removeprefix(_EXTENDED_PREFIX)


def _unreadable(path: Path, error: OSError, reason: str = "unreadable_file") -> dict[str, Any]:
    code = getattr(error, "winerror", None) or error.errno
    label = f"{type(error).__name__} {code}" if code else type(error).__name__
    return {
        "path": _display_path(path),
        "reason": reason,
        "error": f"{label}: {error.strerror or error}",
    }


def _is_excluded_directory(name: str) -> bool:
    return name in _EXCLUDED_DIRS or is_internal_workspace_file_directory(name)


def _snapshot_workspace_file(
    archive: zipfile.ZipFile,
    source: Path,
    name: str,
    *,
    render_index: DocumentRenderIndex | None = None,
) -> dict[str, Any]:
    """Return the archived entry, or the omission for a file that cannot be read stably."""
    return _write_file(archive, source, name, render_index=render_index)


def _snapshot_workspace_folder(
    archive: zipfile.ZipFile,
    manifest: dict[str, Any],
    root: Path,
    prefix: str,
    *,
    wid: str = "",
    render_index: DocumentRenderIndex | None = None,
) -> None:
    """Copy one workspace folder at export time; an unreadable path is declared, never fatal.

    On Windows the walk uses extended-length paths so files beyond MAX_PATH are
    read rather than skipped. Links are recorded, never followed, and a file that
    resolves outside its root still fails the export.
    """
    walk_root = Path(win_extended_path(root))
    omissions: list[dict[str, Any]] = manifest["omissions"]

    def unreadable_directory(error: OSError) -> None:
        location = Path(error.filename) if error.filename else walk_root
        omissions.append(_unreadable(location, error, "unreadable_directory"))

    for directory, dirs, files in os.walk(
        walk_root, followlinks=False, onerror=unreadable_directory
    ):
        base = Path(directory)
        for name in list(dirs):
            candidate = base / name
            excluded = _is_excluded_directory(name)
            try:
                linked = not excluded and _is_link(candidate)
            except OSError as error:
                dirs.remove(name)
                omissions.append(_unreadable(candidate, error, "unreadable_directory"))
                continue
            if excluded or linked:
                dirs.remove(name)
                omissions.append(
                    {
                        "path": _display_path(candidate),
                        "reason": "excluded_directory" if excluded else "link_not_followed",
                    }
                )
        for name in files:
            source = base / name
            try:
                if _is_link(source):
                    omissions.append({"path": _display_path(source), "reason": "link_not_followed"})
                    continue
                if not stat.S_ISREG(source.stat().st_mode):
                    omissions.append({"path": _display_path(source), "reason": "not_regular_file"})
                    continue
                resolved = source.resolve()
            except OSError as error:
                omissions.append(_unreadable(source, error))
                continue
            if not path_is_within(resolved, walk_root):
                raise ValueError(f"workspace file escaped its root: {_display_path(source)}")
            if render_index is not None:
                omitted_info = render_index.omitted_for_path(_display_path(source), wid=wid)
                if omitted_info is not None:
                    render_index.record_omitted_image(
                        omitted_info, key=f"ws:{_display_path(source)}"
                    )
                    omissions.append(omitted_info.omission_entry(path=_display_path(source)))
                    continue
            result = _snapshot_workspace_file(
                archive,
                source,
                f"{prefix}/{source.relative_to(walk_root).as_posix()}",
                render_index=render_index,
            )
            (omissions if "reason" in result else manifest["files"]).append(result)


def _probe_tool_output_folder(
    folder: Path, sid: str
) -> tuple[Literal["present", "absent", "omitted"], dict[str, Any] | None]:
    """Verify ``folder`` and its immediate store ancestors without following links.

    Returns ``("present", None)`` when ``folder`` is a real directory, ``("absent", None)``
    when the optional directory was never created and no existing ancestor is a link or
    non-directory, or ``("omitted", entry)`` when a link, non-directory, or access error
    prevents safe enumeration.
    """
    ancestors = (folder.parent.parent, folder.parent, folder)
    for idx, current in enumerate(ancestors):
        try:
            info = Path(win_extended_path(current)).lstat()
        except FileNotFoundError:
            return "absent", None
        except OSError as error:
            return "omitted", {
                "session_id": sid,
                **_unreadable(current, error, "tool_output_store_unreadable"),
            }
        if _stat_is_link(info):
            return "omitted", {
                "session_id": sid,
                "path": _display_path(current),
                "reason": "tool_output_link_not_followed",
            }
        if not stat.S_ISDIR(info.st_mode):
            return "omitted", {
                "session_id": sid,
                "path": _display_path(current),
                "reason": "tool_output_not_regular_file",
            }
        if idx == len(ancestors) - 1:
            return "present", None
    return "absent", None


def _spill_entries(folder: Path) -> list[Path]:
    return sorted(Path(win_extended_path(folder)).iterdir(), key=lambda item: item.name)


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.normpath(_display_path(left))) == os.path.normcase(
        os.path.normpath(_display_path(right))
    )


def _include_store_folder(
    archive: zipfile.ZipFile,
    *,
    sid: str,
    folder: Path,
    archive_prefix: str,
    owned_relative_paths: dict[str, str],
    has_unspecified_store_reference: bool,
    allow_search_subdir: bool,
    skip_subdir: Path | None,
    manifest: dict[str, Any],
    render_index: DocumentRenderIndex | None,
    only_referenced: bool = False,
    excluded_relative_paths: frozenset[str] = frozenset(),
    discarded_call_ids: frozenset[str] = frozenset(),
) -> None:
    """Archive regular non-link files from one server-resolved session tool-output store."""
    folder_state, probe_omission = _probe_tool_output_folder(folder, sid)
    if folder_state == "omitted":
        assert probe_omission is not None
        manifest["omissions"].append(probe_omission)
        return
    if folder_state == "absent":
        if owned_relative_paths or has_unspecified_store_reference:
            omission: dict[str, Any] = {
                "session_id": sid,
                "reason": "tool_output_store_unavailable",
            }
            if owned_relative_paths:
                omission["paths"] = [
                    _display_path(folder / rel) for rel in owned_relative_paths.values()
                ]
            manifest["omissions"].append(omission)
        return

    try:
        entries = _spill_entries(folder)
    except OSError as error:
        manifest["omissions"].append(
            {"session_id": sid, **_unreadable(folder, error, "tool_output_store_unreadable")}
        )
        return

    accounted_relpaths: set[str] = set()
    omitted_dir_prefixes: set[str] = set()
    unreferenced_on_rewound_branch_count = 0
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        spill_filename_matches_discarded_call,
    )

    for raw_source in entries:
        name = raw_source.relative_to(Path(win_extended_path(folder))).as_posix()
        source = folder / name
        norm_name = os.path.normcase(name)
        try:
            info = Path(win_extended_path(source)).lstat()
        except OSError as error:
            accounted_relpaths.add(norm_name)
            manifest["omissions"].append(
                {"session_id": sid, **_unreadable(source, error, "tool_output_unreadable")}
            )
            continue
        if _stat_is_link(info):
            accounted_relpaths.add(norm_name)
            omitted_dir_prefixes.add(norm_name + os.sep)
            manifest["omissions"].append(
                {
                    "session_id": sid,
                    "path": _display_path(source),
                    "reason": "tool_output_link_not_followed",
                }
            )
            continue
        if allow_search_subdir and stat.S_ISDIR(info.st_mode) and name == "search":
            # search.records saves its payloads one level below the session store.
            try:
                entries.extend(_spill_entries(source))
            except OSError as error:
                omitted_dir_prefixes.add(norm_name + os.sep)
                manifest["omissions"].append(
                    {"session_id": sid, **_unreadable(source, error, "tool_output_unreadable")}
                )
            continue
        if (
            skip_subdir is not None
            and stat.S_ISDIR(info.st_mode)
            and _same_path(source, skip_subdir)
        ):
            continue
        if not stat.S_ISREG(info.st_mode):
            accounted_relpaths.add(norm_name)
            if stat.S_ISDIR(info.st_mode):
                omitted_dir_prefixes.add(norm_name + os.sep)
            manifest["omissions"].append(
                {
                    "session_id": sid,
                    "path": _display_path(source),
                    "reason": "tool_output_not_regular_file",
                }
            )
            continue
        if norm_name not in owned_relative_paths:
            if norm_name in excluded_relative_paths:
                continue
            if discarded_call_ids and spill_filename_matches_discarded_call(
                name, discarded_call_ids, case_insensitive=(os.name == "nt")
            ):
                continue
            if only_referenced:
                unreferenced_on_rewound_branch_count += 1
                continue
        if render_index is not None:
            omitted_info = render_index.omitted_for_spill_file(sid, source)
            if omitted_info is not None:
                accounted_relpaths.add(norm_name)
                render_index.record_omitted_image(omitted_info, key=f"spill:{sid}/{name}")
                manifest["omissions"].append(omitted_info.omission_entry(session_id=sid))
                continue
        accounted_relpaths.add(norm_name)
        entry = _write_file(
            archive,
            source,
            f"{archive_prefix}/{name}",
            render_index=render_index,
            try_scrub_utf8=True,
        )
        if "reason" in entry:
            manifest["omissions"].append({"session_id": sid, **entry})
            continue
        entry["source_path"] = _display_path(source)
        entry["session_id"] = sid
        entry["snapshot"] = "export_time"
        manifest["files"].append(entry)
        manifest["tool_output_files"].append(entry)

    for norm_rel, rel in owned_relative_paths.items():
        if norm_rel in accounted_relpaths or any(
            norm_rel.startswith(prefix) for prefix in omitted_dir_prefixes
        ):
            continue
        manifest["omissions"].append(
            {
                "session_id": sid,
                "path": _display_path(folder / rel),
                "reason": "tool_output_missing",
            }
        )
    if has_unspecified_store_reference and not accounted_relpaths:
        manifest["omissions"].append(
            {
                "session_id": sid,
                "path": _display_path(folder),
                "reason": "tool_output_missing",
            }
        )
    if unreferenced_on_rewound_branch_count:
        store_kind = (
            "legacy-spill" if archive_prefix.endswith(f"/{LEGACY_SPILL_SUBDIR}") else "tool-output"
        )
        manifest["omissions"].append(
            {
                "session_id": sid,
                "store": store_kind,
                "reason": "tool_output_unreferenced_on_rewound_branch",
                "count": unreferenced_on_rewound_branch_count,
            }
        )


def include_tool_outputs(
    archive: zipfile.ZipFile,
    app: FastAPI,
    transcript: dict[str, Any],
    manifest: dict[str, Any],
    *,
    render_index: DocumentRenderIndex | None = None,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> dict[str, ReferencedToolOutputs]:
    """Include complete output files from each owning session's canonical stores.

    Recorded paths are evidence, never authority for filesystem reads. Enumerate
    only the server-resolved session workspace and legacy-spill directories;
    exclude links and other sessions. An absent optional directory is omitted
    only when the session's authoritative records reference outputs that should
    live in that store.
    """
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        discarded_tool_outputs,
        resolve_export_scopes,
    )

    scopes = resolve_export_scopes(app, transcript, active_scopes=active_scopes)
    manifest["tool_output_files"] = []
    rows = [transcript, *transcript.get("children", [])]
    references = referenced_tool_outputs(rows)
    for row in rows:
        sid = row["session"]["id"]
        refs = references[sid]
        scope = scopes[sid]
        discarded_refs = discarded_tool_outputs(scope) if scope.has_discarded_history else None
        excluded_owned = (
            frozenset(discarded_refs.owned_relative_paths) if discarded_refs else frozenset()
        )
        excluded_legacy = (
            frozenset(discarded_refs.legacy_relative_paths) if discarded_refs else frozenset()
        )
        manifest["omissions"].extend(
            {"session_id": sid, "path": raw, "reason": "tool_output_outside_session_store"}
            for raw in refs.unowned_references
        )
        manifest["omissions"].extend(
            {"session_id": sid, "message_id": mid, "reason": "tools_called_spill_path_missing"}
            for mid in refs.missing_tool_lists
        )
        legacy_folder = legacy_spill_dir(sid)
        workspace = app.state.workspaces.get(row["session"]["workspace_id"])
        if workspace is None:
            manifest["omissions"].append(
                {"session_id": sid, "reason": "tool_output_workspace_unavailable"}
            )
        else:
            folder = spill_directory(workspace.root_path, session_id=sid)
            if folder.name != sid:
                raise ValueError("invalid session identity for tool output export")
            _include_store_folder(
                archive,
                sid=sid,
                folder=folder,
                archive_prefix=f"tool-output/{_segment(sid)}",
                owned_relative_paths=refs.owned_relative_paths,
                has_unspecified_store_reference=refs.has_unspecified_store_reference,
                allow_search_subdir=True,
                skip_subdir=legacy_folder,
                manifest=manifest,
                render_index=render_index,
                only_referenced=scope.has_discarded_history
                and not refs.has_unspecified_store_reference,
                excluded_relative_paths=excluded_owned,
                discarded_call_ids=scope.discarded_call_ids,
            )

        # The old compactor shortened identifiers to 64 characters. Never read
        # an ambiguous legacy directory or reject an otherwise valid SDK session.
        if legacy_folder.parent.name != sid:
            if refs.legacy_relative_paths:
                manifest["omissions"].append(
                    {"session_id": sid, "reason": "tool_output_store_unavailable"}
                )
            continue
        _include_store_folder(
            archive,
            sid=sid,
            folder=legacy_folder,
            archive_prefix=f"tool-output/{_segment(sid)}/{LEGACY_SPILL_SUBDIR}",
            owned_relative_paths=refs.legacy_relative_paths,
            has_unspecified_store_reference=False,
            allow_search_subdir=False,
            skip_subdir=None,
            manifest=manifest,
            render_index=render_index,
            only_referenced=scope.has_discarded_history,
            excluded_relative_paths=excluded_legacy,
            discarded_call_ids=scope.discarded_call_ids,
        )
    return references


def build_archive(
    app: FastAPI,
    transcript: dict[str, Any],
    mode: ExportMode,
    visual_review: dict[str, Any] | None = None,
    *,
    omit_document_content: bool = False,
    omit_document_renders: bool = False,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> Path:
    """Write an archive to a temporary file using bounded-memory file copies."""
    path, _ = build_archive_with_summary(
        app,
        transcript,
        mode,
        visual_review,
        omit_document_content=bool(omit_document_content or omit_document_renders),
        active_scopes=active_scopes,
    )
    return path


def build_archive_with_summary(
    app: FastAPI,
    transcript: dict[str, Any],
    mode: ExportMode,
    visual_review: dict[str, Any] | None = None,
    *,
    omit_document_content: bool = False,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Write an archive to a temporary file and return ``(path, document_omissions)``."""
    from clio_agent.gact.session_export_active import excluded_descendant_ids, resolve_export_scopes
    from clio_agent.gact.session_export_review import SharedVisualReads, reconcile_review_snapshot

    scopes = resolve_export_scopes(app, transcript, active_scopes=active_scopes)
    root_sid = transcript["session"]["id"]
    excluded_sessions: frozenset[str] = excluded_descendant_ids(app, root_sid, scopes)
    shared_reads = SharedVisualReads()
    if visual_review and isinstance(visual_review.get("snapshot"), dict):
        snapshot = visual_review["snapshot"]
        # Web captures exactly the review family, including empty surface lists.
        # A child erased since capture may no longer have even a lineage edge.
        captured_family = snapshot.get("sessions")
        if isinstance(captured_family, dict) and root_sid in captured_family:
            excluded_sessions |= frozenset(
                sid
                for sid, rows in captured_family.items()
                if sid and sid not in scopes and isinstance(rows, list)
            )
        snapshot, shared_reads = reconcile_review_snapshot(
            snapshot, transcript, scopes, excluded_sessions
        )
        visual_review = {**visual_review, "snapshot": snapshot}
    registry = get_registry(app)
    ids, transforms = (
        _effects(
            app,
            transcript,
            active_scopes=scopes,
            excluded_sessions=excluded_sessions,
        )
        if mode != "transcript"
        else (set(), [])
    )
    render_index: DocumentRenderIndex | None = None
    extra_omissions: list[dict[str, Any]] = []
    if omit_document_content:
        render_index = DocumentRenderIndex(app, transcript)
        transcript, extra_omissions = scrub_transcript_document_renders(transcript, render_index)
    transcript = {**transcript, "mode": mode, "transforms": transforms}
    empty_summary: dict[str, Any] = {"documents": [], "total_passages": 0, "total_images": 0}
    manifest: dict[str, Any] = {
        "schema": "clio.session-export.manifest.v1",
        "mode": mode,
        "omit_document_content": omit_document_content,
        "omit_document_renders": omit_document_content,
        "delivery": "single_html" if mode == "transcript" else "zip_bundle",
        "session_id": transcript["session"]["id"],
        "files": [],
        "artifacts": [],
        "skill_files": [],
        "workspace_folders": [],
        "omissions": list(extra_omissions),
        "document_omissions": empty_summary,
        "workspace_snapshot": "export_time" if mode == "full" else "not_included",
        "excluded_directories": [*sorted(_EXCLUDED_DIRS), *_EXCLUDED_DIR_PATTERNS]
        if mode == "full"
        else [],
    }
    fd, raw_path = tempfile.mkstemp(prefix="clio-session-export-", suffix=".zip")
    os.close(fd)
    path = Path(raw_path)
    shas: dict[str, set[str]] = {}
    retained_sources: dict[str, list[tuple[Path, Path]]] = {}
    try:
        compression = zipfile.ZIP_STORED if mode == "transcript" else zipfile.ZIP_DEFLATED
        with zipfile.ZipFile(path, "w", compression=compression, allowZip64=True) as archive:
            tool_output_refs = include_tool_outputs(
                archive,
                app,
                transcript,
                manifest,
                render_index=render_index,
                active_scopes=scopes,
            )
            for aid in sorted(ids):
                found = registry.get_by_artifact_id(aid)
                if found is None:
                    manifest["omissions"].append(
                        {"artifact_id": aid, "reason": "artifact_unavailable"}
                    )
                    continue
                record, version = found
                if render_index is not None:
                    omitted_art = render_index.omitted_for_path(
                        str(version.path or record.name),
                        wid=record.workspace_id,
                        sha256=version.sha256 or "",
                    )
                    if omitted_art is not None:
                        render_index.record_omitted_image(omitted_art, key=f"artifact:{aid}")
                        manifest["omissions"].append(omitted_art.omission_entry(artifact_id=aid))
                        continue
                candidate, candidate_in_roots, stores = _resolve_artifact_candidates(
                    app, record, version
                )
                item = {
                    "name": record.name,
                    "workspace_id": record.workspace_id,
                    **version.model_dump(mode="json"),
                }
                name = f"effects/{_segment(aid)}/{_segment(Path(record.name).name)}"
                logical_path = Path(version.path) if version.path else Path(record.name)
                recorded_read = (
                    _recorded_read_for_artifact(
                        transcript, version, candidate_in_roots=candidate_in_roots
                    )
                    if candidate_in_roots or stores
                    else None
                )
                entry, source_kind, matched_path, read_call_id, last_failure = (
                    _archive_verified_version(
                        archive,
                        name,
                        logical_path=logical_path,
                        expected_sha=version.sha256,
                        stores=stores,
                        recorded_read=recorded_read,
                        fallback_source=candidate if candidate_in_roots else None,
                        render_index=render_index,
                        mismatch_reason="recorded_bytes_changed",
                    )
                )
                if entry is not None:
                    manifest["files"].append(entry)
                    item["archive_path"] = name
                    if source_kind == "workspace_cas":
                        item["byte_source"] = "workspace_cas"
                    elif source_kind == "recorded_tool_read":
                        item.update(byte_source="recorded_tool_read", source_call_id=read_call_id)
                    if (
                        candidate is not None
                        and matched_path is not None
                        and version.sha256
                        and source_kind in {"provider_owned", "workspace_cas"}
                    ):
                        retained_sources.setdefault(version.sha256, []).append(
                            (candidate, matched_path)
                        )
                    if version.sha256 and source_kind != "recorded_tool_read":
                        shas.setdefault(record.workspace_id, set()).add(version.sha256)
                else:
                    item["archive_path"] = None
                    omission_meta: dict[str, Any] = {
                        "artifact_id": aid,
                        "name": record.name,
                        "workspace_id": record.workspace_id,
                    }
                    if last_failure is not None:
                        omission = {**omission_meta, **last_failure}
                        if candidate is not None:
                            omission["path"] = _display_path(candidate)
                        manifest["omissions"].append(omission)
                    else:
                        unavailable: dict[str, Any] = {
                            **omission_meta,
                            "reason": "recorded_bytes_unavailable",
                        }
                        if version.path:
                            unavailable["path"] = version.path
                        if version.sha256:
                            unavailable["expected_sha256"] = version.sha256
                        manifest["omissions"].append(unavailable)
                manifest["artifacts"].append(item)
            # Unregistered source files can still be precise consumed inputs:
            # the transform/context ledgers name them explicitly. Capture only
            # those contained paths, never strings guessed out of shell commands.
            inputs: set[tuple[str, str | None]] = set()
            for transform in transforms:
                for edge in transform.get("used", []):
                    if edge.get("path") and not edge.get("artifact_id"):
                        inputs.add((edge["path"], edge.get("sha256")))
            if mode != "transcript":
                for row in [transcript, *transcript["children"]]:
                    for context in row["context_files"]:
                        if context.get("path"):
                            if not any(p == context["path"] for p, _ in inputs):
                                inputs.add((context["path"], None))
            workspace_roots_by_id: dict[str, list[Path]] = {}
            for row in [transcript, *transcript["children"]]:
                row_wid = str(row["session"].get("workspace_id") or "")
                if row_wid and row_wid not in workspace_roots_by_id:
                    workspace_roots_by_id[row_wid] = _roots(app, row_wid)
            for original, sha in sorted(inputs, key=lambda item: (item[0], item[1] or "")):
                source = Path(original).resolve()
                matching_roots = [
                    (wid, rlist)
                    for wid, rlist in workspace_roots_by_id.items()
                    if any(path_is_within(source, root) for root in rlist)
                ]
                if not matching_roots:
                    manifest["omissions"].append(
                        {"path": original, "reason": "input_outside_workspace"}
                    )
                    continue
                if render_index is not None:
                    omitted_input = render_index.omitted_for_path(original, sha256=sha or "")
                    if omitted_input is not None:
                        render_index.record_omitted_image(omitted_input, key=f"input:{original}")
                        manifest["omissions"].append(omitted_input.omission_entry(path=original))
                        continue
                original_name = source.name
                identity = f"{original}\0{sha or 'export_time'}".encode()
                name = f"effects/inputs/{hashlib.sha256(identity).hexdigest()[:16]}/{_segment(original_name)}"
                if sha:
                    store_candidates: list[tuple[str, Path]] = []
                    seen_paths: set[str] = set()
                    for recorded, held in retained_sources.get(sha, []):
                        if path_is_within(source, recorded) and path_is_within(recorded, source):
                            key = os.path.normcase(str(held))
                            if key not in seen_paths:
                                seen_paths.add(key)
                                store_candidates.append(("retained", held))
                    for _, rlist in matching_roots:
                        cas_path = _resolve_workspace_cas_blob(rlist, sha)
                        if cas_path is not None:
                            key = os.path.normcase(str(cas_path))
                            if key not in seen_paths:
                                seen_paths.add(key)
                                store_candidates.append(("workspace_cas", cas_path))
                    entry, source_kind, _, read_call_id, input_failure = _archive_verified_version(
                        archive,
                        name,
                        logical_path=source,
                        expected_sha=sha,
                        stores=store_candidates,
                        recorded_read=recorded_read_bytes_for_path(transcript, original, sha),
                        fallback_source=source,
                        render_index=render_index,
                        mismatch_reason="consumed_input_changed",
                    )
                    if entry is not None:
                        entry["source_path"] = original
                        entry["snapshot"] = "recorded_hash"
                        if source_kind == "workspace_cas":
                            entry["byte_source"] = "workspace_cas"
                        elif source_kind == "recorded_tool_read":
                            entry["byte_source"] = "recorded_tool_read"
                            entry["source_call_id"] = read_call_id
                        manifest["files"].append(entry)
                    elif input_failure is not None:
                        manifest["omissions"].append({**input_failure, "path": original})
                    else:
                        manifest["omissions"].append(
                            {
                                "path": original,
                                "reason": "consumed_input_unavailable",
                                "expected_sha256": sha,
                            }
                        )
                else:
                    if not Path(win_extended_path(source)).is_file():
                        manifest["omissions"].append(
                            {"path": original, "reason": "consumed_input_unavailable"}
                        )
                        continue
                    entry = _write_file(
                        archive,
                        source,
                        name,
                        expected_sha=None,
                        render_index=render_index,
                        logical_path=source,
                    )
                    if "reason" in entry:
                        manifest["omissions"].append({**entry, "path": original})
                        continue
                    entry["source_path"] = original
                    entry["snapshot"] = "export_time"
                    manifest["files"].append(entry)
            if mode == "full":
                wids = {
                    row["session"]["workspace_id"] for row in [transcript, *transcript["children"]]
                }
                for wid in sorted(wids):
                    roots = _roots(app, wid)
                    if not roots:
                        manifest["omissions"].append(
                            {"workspace_id": wid, "reason": "workspace_unavailable"}
                        )
                    for index, root in enumerate(roots):
                        prefix = f"workspace/{_segment(wid)}/{index}"
                        manifest["workspace_folders"].append(
                            {"workspace_id": wid, "source_path": str(root), "archive_path": prefix}
                        )
                        if not Path(win_extended_path(root)).is_dir():
                            manifest["omissions"].append(
                                {
                                    "workspace_id": wid,
                                    "path": str(root),
                                    "reason": "workspace_folder_unavailable",
                                }
                            )
                            continue
                        _snapshot_workspace_folder(
                            archive,
                            manifest,
                            root,
                            prefix,
                            wid=wid,
                            render_index=render_index,
                        )
            export_transcript = redact_export_urls(transcript)
            if mode != "transcript":
                manifest["files"].append(
                    _write_bytes_stream(
                        archive,
                        "transcript.json",
                        _iter_json_chunks(export_transcript, indent=2),
                    )
                )
                for row in [export_transcript, *export_transcript["children"]]:
                    trace_name = f"traces/{_segment(row['session']['id'])}.semantic.jsonl"
                    manifest["files"].append(
                        _write_bytes_stream(
                            archive,
                            trace_name,
                            _iter_jsonl_chunks(row["semantic_events"]),
                        )
                    )
                for row in [transcript, *transcript["children"]]:
                    for skill in row["loaded_skills"]:
                        if not isinstance(skill.get("content"), str):
                            continue
                        name = f"skills/{_segment(row['session']['id'])}/{_segment(skill['event_id'])}.md"
                        content = skill["content"].encode("utf-8")
                        archive.writestr(name, content)
                        manifest["skill_files"].append(
                            {"event_id": skill["event_id"], "archive_path": name}
                        )
                        manifest["files"].append(
                            {
                                "archive_path": name,
                                "bytes": len(content),
                                "sha256": hashlib.sha256(content).hexdigest(),
                            }
                        )
                readme = (
                    "Extract this ZIP and open index.html for offline review. transcript.json contains the raw recorded history, including children, tools and loaded skill content. traces/ holds the full semantic events and skills/ holds the recorded loaded bodies. manifest.json maps original IDs and paths to portable payloads and checksums. Effects contains recorded artifact versions and consumed inputs; Full also contains current workspace source folders, excluding the listed runtime/VCS directories and links; workspace paths that could not be read, or changed while being read, are listed in manifest.json omissions. Missing historical records and unavailable versions are declared, never reconstructed from today's skill packages. Importing transcript.json into CLIO restores messages/context references; the archive is a review record, not an executable replay or automatic workspace restore.\n"
                ).encode()
                archive.writestr("README.txt", readme)
                manifest["files"].append(
                    {
                        "archive_path": "README.txt",
                        "bytes": len(readme),
                        "sha256": hashlib.sha256(readme).hexdigest(),
                    }
                )
            review_payload = visual_review
            if isinstance(review_payload, dict) and isinstance(
                review_payload.get("snapshot"), dict
            ):
                from clio_agent.gact.routes.interactions import (  # noqa: PLC0415
                    recorded_session_interactions,
                )
                from clio_agent.gact.session_export_active import (  # noqa: PLC0415
                    filter_session_interactions,
                    filter_snapshot_for_active_branch,
                )
                from clio_agent.gact.session_export_views import with_saved_views  # noqa: PLC0415

                snapshot = review_payload["snapshot"]
                excluded_by_sid: dict[str, frozenset[str]] = {}
                retained_context_by_wid: dict[str, list[dict[str, Any]]] = {}
                for row in [transcript, *transcript.get("children", [])]:
                    row_sid = row["session"]["id"]
                    row_wid = str(row["session"].get("workspace_id") or "")
                    if row_wid and isinstance(row.get("context_files"), list):
                        retained_context_by_wid.setdefault(row_wid, []).extend(
                            ctx for ctx in row["context_files"] if isinstance(ctx, dict)
                        )
                    row_scope = scopes[row_sid]
                    if not row_scope.has_discarded_history:
                        continue
                    _, _, excluded_ids = filter_session_interactions(
                        row_scope, recorded_session_interactions(app, row_sid)
                    )
                    if excluded_ids or row_scope.discarded_permission_ids:
                        excluded_by_sid[row_sid] = frozenset(
                            excluded_ids | row_scope.discarded_permission_ids
                        )
                snapshot = filter_snapshot_for_active_branch(
                    snapshot,
                    scopes=scopes,
                    excluded_ids_by_session=excluded_by_sid,
                    excluded_session_ids=excluded_sessions,
                    shared_reads=shared_reads,
                    app=app,
                    registry=registry,
                    retained_tool_outputs=tool_output_refs,
                    retained_context_files=retained_context_by_wid,
                )
                if render_index is not None:
                    snapshot = scrub_snapshot_document_renders(snapshot, render_index, manifest)
                snapshot = with_saved_views(
                    app, redact_export_urls(snapshot), omit_documents=render_index is not None
                )
                review_payload = {**review_payload, "snapshot": snapshot}
            summary = (
                render_index.document_omission_summary()
                if render_index is not None
                else empty_summary
            )
            manifest["document_omissions"] = summary
            write_archive_review(archive, export_transcript, manifest, review_payload)
            if mode != "transcript":
                _write_bytes_stream(archive, "manifest.json", _iter_json_chunks(manifest, indent=2))
        for wid, hashes in shas.items():
            register_export_gc_roots(app, wid, hashes)
        return path, manifest["document_omissions"]
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def preview_session_document_omissions(
    app: FastAPI,
    transcript: dict[str, Any],
    mode: ExportMode = "transcript",
    *,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> dict[str, Any]:
    """Compute per-document counts of omitted passages and images for the Export dialog."""
    render_index = DocumentRenderIndex(app, transcript)
    scrub_transcript_document_renders(transcript, render_index)

    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        discarded_tool_outputs,
        resolve_export_scopes,
        spill_filename_matches_discarded_call,
    )

    scopes = resolve_export_scopes(app, transcript, active_scopes=active_scopes)
    rows = [transcript, *transcript.get("children", [])]
    references = referenced_tool_outputs(rows)
    for row in rows:
        sid = row["session"]["id"]
        workspace = app.state.workspaces.get(row["session"]["workspace_id"])
        if workspace is None:
            continue
        folder = spill_directory(workspace.root_path, session_id=sid)
        if folder.name != sid or not folder.exists():
            continue
        if any(_is_link(parent) for parent in (folder, folder.parent, folder.parent.parent)):
            continue
        refs = references[sid]
        scope = scopes[sid]
        discarded_refs = discarded_tool_outputs(scope) if scope.has_discarded_history else None
        excluded_owned = (
            frozenset(discarded_refs.owned_relative_paths) if discarded_refs else frozenset()
        )
        only_referenced = scope.has_discarded_history and not refs.has_unspecified_store_reference
        for source in sorted(folder.iterdir()):
            try:
                if _is_link(source) or not stat.S_ISREG(source.stat().st_mode):
                    continue
                norm_name = os.path.normcase(source.name)
                if norm_name not in refs.owned_relative_paths:
                    if norm_name in excluded_owned:
                        continue
                    if scope.discarded_call_ids and spill_filename_matches_discarded_call(
                        source.name,
                        scope.discarded_call_ids,
                        case_insensitive=(os.name == "nt"),
                    ):
                        continue
                    if only_referenced:
                        continue
                omitted_info = render_index.omitted_for_spill_file(sid, source)
                if omitted_info is not None:
                    render_index.record_omitted_image(
                        omitted_info, key=f"spill:{sid}/{source.name}"
                    )
                    continue
                if render_index.has_passage_index and source.stat().st_size <= 32 * 1024 * 1024:
                    scrub_binary_or_text_bytes(
                        source.read_bytes(), suffix=source.suffix, index=render_index
                    )
            except OSError:
                continue

    registry = get_registry(app)
    ids = _effects(app, transcript, active_scopes=scopes)[0] if mode != "transcript" else set()
    for aid in sorted(ids):
        found = registry.get_by_artifact_id(aid)
        if found is None:
            continue
        record, version = found
        omitted_art = render_index.omitted_for_path(
            str(version.path or record.name),
            wid=record.workspace_id,
            sha256=version.sha256 or "",
        )
        if omitted_art is not None:
            render_index.record_omitted_image(omitted_art, key=f"artifact:{aid}")
            continue
        if render_index.has_passage_index:
            logical = Path(version.path) if version.path else Path(record.name)
            if not can_scrub_archive_text_file(logical):
                continue
            candidate, candidate_in_roots, stores = _resolve_artifact_candidates(
                app, record, version
            )
            raw_preview: bytes | None = None
            for _, store_path in stores:
                try:
                    ext_s = Path(win_extended_path(store_path))
                    if ext_s.is_file() and ext_s.stat().st_size <= 32 * 1024 * 1024:
                        data = ext_s.read_bytes()
                        if not version.sha256 or hashlib.sha256(data).hexdigest() == version.sha256:
                            raw_preview = data
                            break
                except OSError:
                    continue
            if raw_preview is None and (candidate_in_roots or stores):
                matched = _recorded_read_for_artifact(
                    transcript, version, candidate_in_roots=candidate_in_roots
                )
                if matched is not None:
                    raw_preview = matched[0]
            if raw_preview is None and candidate_in_roots and candidate is not None:
                try:
                    ext_c = Path(win_extended_path(candidate))
                    if ext_c.is_file() and ext_c.stat().st_size <= 32 * 1024 * 1024:
                        data = ext_c.read_bytes()
                        if not version.sha256 or hashlib.sha256(data).hexdigest() == version.sha256:
                            raw_preview = data
                except OSError:
                    pass
            if raw_preview is not None:
                scrub_binary_or_text_bytes(raw_preview, suffix=logical.suffix, index=render_index)

    if mode == "full":
        wids = {row["session"]["workspace_id"] for row in [transcript, *transcript["children"]]}
        for wid in sorted(wids):
            for root in _roots(app, wid):
                walk_root = Path(win_extended_path(root))
                if not walk_root.is_dir():
                    continue
                for directory, dirs, files in os.walk(walk_root, followlinks=False):
                    for dname in list(dirs):
                        if _is_excluded_directory(dname):
                            dirs.remove(dname)
                    base = Path(directory)
                    for fname in files:
                        src = base / fname
                        try:
                            if _is_link(src) or not stat.S_ISREG(src.stat().st_mode):
                                continue
                            disp = _display_path(src)
                            omitted_ws = render_index.omitted_for_path(disp, wid=wid)
                            if omitted_ws is not None:
                                render_index.record_omitted_image(omitted_ws, key=f"ws:{disp}")
                                continue
                            if (
                                render_index.has_passage_index
                                and can_scrub_archive_text_file(src)
                                and src.stat().st_size <= 32 * 1024 * 1024
                            ):
                                scrub_binary_or_text_bytes(
                                    src.read_bytes(), suffix=src.suffix, index=render_index
                                )
                        except OSError:
                            continue

    return {"mode": mode, **render_index.document_omission_summary()}
