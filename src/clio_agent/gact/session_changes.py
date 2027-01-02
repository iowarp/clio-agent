"""The files a session changed: ``changes`` of ``GET /v1/sessions/{sid}/diffs``.

The list is read from the ``file_change`` notes on the session's TransformRecords
(:mod:`~clio_agent.gact.artifacts.change_tracking`), so it holds what shell commands, code
and tool servers did beside the file tools' own writes, deletions included, and it is the
same after a restart. While the server runs, a file tool's row on the live ledger
(:mod:`~clio_agent.gact.file_changes`) stands in for its note: it has the diff and the text
Undo needs. A file the session registered some other way (``create_artifact``, a flow's
workspace write) is listed from its artifact version.

A row says how the change was found (``detected_by``: ``content_hash`` or
``metadata_hash``), who made it (``made_by``: ``agent``, ``person`` for a save from a view, or
``unknown`` when a file the session knew changed while none of its calls ran) and whether Undo can take it back, which
needs the earlier bytes in the artifact store.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.change_tracking import (
    BEFORE_CHANGE,
    BY_CONTENT,
    BY_METADATA,
    FILE_CHANGE_NOTE,
    FileVersion,
    MadeBy,
    read_version,
    session_files,
)
from clio_agent.gact.artifacts.records import ArtifactKind, ArtifactVersion
from clio_agent.gact.file_changes import file_change_rows, file_change_to_wire
from clio_agent.platform_paths import win_extended_path
from clio_agent.tools.file_diff import unified_file_diff
from clio_agent.tools.fs_edit import (
    UNDO_CAPTURE_MAX_BYTES,
    UNDO_NOT_CAPTURED,
    UNDO_PREVIOUS_TOO_LARGE,
    diff_counts,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The ``reason`` of the note that records an Undo.
REVERTED_NOTE = "file_change_reverted"
#: The activity name of an Undo on the record.
REVERT_ACTIVITY = "diffs.revert"
#: Why Undo refuses a change the session did not make.
UNDO_NOT_THIS_SESSIONS = "not_made_by_this_session"
#: Why Undo refuses a file whose state before the session registered it is not known.
UNDO_EARLIER_UNKNOWN = "earlier_version_unknown"

#: Designations of versions that record what was seen, not what the session wrote.
_OBSERVED = ("used-", "reconcile-")


def session_changes(app: FastAPI, session: Any) -> list[dict[str, Any]]:
    """Every recorded change of one session's files, oldest first, as wire rows."""

    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    sid = str(session.id)
    ledger = {
        (str(row.get("call_id") or ""), _resolved(row["path"])): file_change_to_wire(row)
        for row in file_change_rows(app, sid)
    }
    notes: list[dict[str, Any]] = []
    reverted: dict[tuple[str, str], str] = {}
    for record in get_registry(app).transforms_for_session(sid):
        for note in record.notes:
            if note.get("reason") == FILE_CHANGE_NOTE:
                notes.append(note)
            elif note.get("reason") == REVERTED_NOTE:
                key = (str(note.get("call_id") or ""), str(note.get("path") or ""))
                reverted[key] = str(note.get("at") or "")
    rows = []
    for note in notes:
        row = _note_row(app, session, note)
        key = (row["call_id"], row["path"])
        if row["made_by"] != MadeBy.unknown:
            live = ledger.pop(key, None)
            if live is not None:
                row.pop("undo_unavailable_reason", None)  # the ledger may hold the text
                row.update(live)
            elif key in reverted:
                row.update(status="reverted", undo_available=False, reverted_at=reverted[key])
        rows.append(row)
    # A file tool's write whose call could not be recorded is still on the live ledger.
    for row in ledger.values():
        kind = "created" if row["created"] else "modified"
        rows.append({**row, "kind": kind, "detected_by": BY_CONTENT, "made_by": "agent"})
    rows += _registered_only(app, session, notes)
    return sorted(rows, key=lambda row: _moment(row.get("recorded_at")))


def find_change(app: FastAPI, session: Any, change_id: str) -> dict[str, Any] | None:
    """The row with ``change_id``, or ``None``."""

    return next((row for row in session_changes(app, session) if row["id"] == change_id), None)


def earlier_content(app: FastAPI, session: Any, row: Mapping[str, Any]) -> Path | None:
    """The kept bytes of the file before the change, when the artifact store has them."""

    return _kept(app, session, row.get("before"))


def is_as_changed(row: Mapping[str, Any], target: Path) -> bool:
    """Whether ``target`` is still exactly what the change left (gone, for a deletion)."""

    after = row.get("after")
    now = read_version(target)
    if not after:
        return now is None
    left = FileVersion(int(after["size_bytes"]), float(after["mtime"]), after.get("sha256"))
    return left.same_as(now)


def record_revert(app: FastAPI, session: Any, row: Mapping[str, Any], at: str) -> None:
    """Record an Undo beside the change it took back, and the state it left the file in."""

    from clio_agent.gact.artifacts.transforms import record_transform  # noqa: PLC0415

    sid, path = str(session.id), _resolved(row["path"])
    note = {
        "reason": REVERTED_NOTE,
        "call_id": str(row.get("call_id") or ""),
        "path": path,
        "at": at,
    }
    record_transform(
        app,
        sid,
        tool_name=REVERT_ACTIVITY,
        args={"id": row["id"], "path": path},
        call_id=f"revert_{row['id']}",
        ok=True,
        result=None,
        minted=[],
        workspace_id=str(getattr(session, "workspace_id", "") or ""),
        used_edges=[],
        change_notes=[note],
    )
    files = session_files(app, sid)
    with files.lock:
        known = files.known.get(Path(path))
        files.learn(Path(path), read_version(Path(path), known=known))


def _resolved(path: Any) -> str:
    return str(Path(str(path)).resolve(strict=False))


def _moment(stamp: Any) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except ValueError:
        return 0.0


def _kept(app: FastAPI, session: Any, version: Any) -> Path | None:
    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import resolve_owned_artifact_path  # noqa: PLC0415

    artifact_id = str((version or {}).get("artifact_id") or "")
    found = get_registry(app).get_by_artifact_id(artifact_id) if artifact_id else None
    if found is None:
        return None
    root = _workspace_root(app, str(getattr(session, "workspace_id", "") or ""))
    return resolve_owned_artifact_path(app, found[1], workspace_root=root)


def _undo_reason(
    app: FastAPI, session: Any, kind: str, made_by: str, before: Mapping[str, Any] | None
) -> str:
    if made_by == MadeBy.unknown:
        return UNDO_NOT_THIS_SESSIONS
    if kind == "created" or _kept(app, session, before) is not None:
        return ""
    size = int((before or {}).get("size_bytes") or 0)
    return UNDO_PREVIOUS_TOO_LARGE if size > UNDO_CAPTURE_MAX_BYTES else UNDO_NOT_CAPTURED


def _row(
    app: FastAPI,
    session: Any,
    *,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    kind: str,
    made_by: str,
    undo_reason: str,
    fields: Mapping[str, Any],
) -> dict[str, Any]:
    diff = _text_diff(app, session, before, after, Path(str(fields["path"])).name)
    added, removed = diff_counts(diff)
    row: dict[str, Any] = {
        "status": "applied",
        "kind": kind,
        "created": kind == "created",
        "made_by": made_by,
        "unified_diff": diff,
        "lines_added": added,
        "lines_removed": removed,
        "before": dict(before) if before else None,
        "after": dict(after) if after else None,
        "undo_available": not undo_reason,
        **fields,
    }
    if undo_reason:
        row["undo_unavailable_reason"] = undo_reason
    return row


def _note_row(app: FastAPI, session: Any, note: Mapping[str, Any]) -> dict[str, Any]:
    kind, made_by = str(note.get("kind") or ""), str(note.get("made_by") or "unknown")
    before, after = note.get("before"), note.get("after")
    return _row(
        app,
        session,
        before=before,
        after=after,
        kind=kind,
        made_by=made_by,
        undo_reason=_undo_reason(app, session, kind, made_by, before),
        fields={
            "id": str(note.get("id") or ""),
            "path": str(note.get("path") or ""),
            "detected_by": str(note.get("detected_by") or ""),
            "call_id": str(note.get("call_id") or ""),
            "tool_name": str(note.get("tool") or ""),
            "turn_id": str(note.get("turn_id") or ""),
            "recorded_at": str(note.get("at") or ""),
            **({"notes": note["notes"]} if note.get("notes") else {}),
        },
    )


def _text_diff(
    app: FastAPI, session: Any, before: Any, after: Any, name: str, limit: int = 256 * 1024
) -> str:
    """The change as a unified diff when both kept versions are small text, else ``""``."""

    texts = []
    for version in (before, after):
        if not version:
            texts.append("")
            continue
        kept = _kept(app, session, version)
        if kept is None or int(version.get("size_bytes") or 0) > limit:
            return ""
        try:
            with open(win_extended_path(kept), encoding="utf-8", newline="") as handle:
                texts.append(handle.read())
        except (OSError, UnicodeDecodeError):
            return ""
    return unified_file_diff(texts[0], texts[1], name)


def _registered_only(
    app: FastAPI, session: Any, notes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Rows for files the session registered without a call on record that wrote them."""

    from clio_agent.gact.artifacts.change_tracking import is_session_work  # noqa: PLC0415
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    noted = {
        (note.get("path"), (note.get("after") or {}).get("sha256") or "")
        for note in notes
        if note.get("after")
    }
    began = _moment(getattr(session, "created_at", ""))
    rows = []
    for record, version in get_registry(app).versions_produced_in([str(session.id)]):
        producer = version.producer or {}
        designation = str(producer.get("designation") or "")
        if (
            not version.path
            or version.kind is ArtifactKind.UI_PAYLOAD
            or designation.startswith(_OBSERVED)
            or designation == BEFORE_CHANGE
            or producer.get("tool") == REVERT_ACTIVITY
            or (_resolved(version.path), version.sha256 or "") in noted
            # Registered as it was: the file is older than the conversation.
            or (version.evidence.mtime is not None and version.evidence.mtime < began)
            or not is_session_work(app, str(session.id), version.path)
        ):
            continue
        prior = next((v for v in record.versions if v.version == version.prior_version), None)
        earlier = prior if prior is not None and prior.path == version.path else None
        rows.append(
            _row(
                app,
                session,
                before=_version_note(earlier) if earlier is not None else None,
                after=_version_note(version),
                kind="created" if earlier is None else "modified",
                made_by="agent",
                # Whether the file was there before is not recorded, so Undo, which would
                # delete a created file, is not offered.
                undo_reason=UNDO_EARLIER_UNKNOWN,
                fields={
                    "id": f"chg_{version.artifact_id}",
                    "path": _resolved(version.path),
                    "detected_by": BY_CONTENT if version.sha256 else BY_METADATA,
                    "call_id": str(producer.get("call_id") or ""),
                    "tool_name": str(producer.get("tool") or ""),
                    "turn_id": str(producer.get("turn_id") or ""),
                    "recorded_at": version.created_at,
                },
            )
        )
    return rows


def _version_note(version: ArtifactVersion) -> dict[str, Any]:
    evidence = version.evidence
    return FileVersion(
        int(evidence.size_bytes or 0),
        float(evidence.mtime or 0.0),
        evidence.sha256,
        version.artifact_id,
    ).to_note()


__all__ = [
    "REVERTED_NOTE",
    "earlier_content",
    "find_change",
    "is_as_changed",
    "record_revert",
    "session_changes",
]
