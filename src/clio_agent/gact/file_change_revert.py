"""Undo one recorded agent write (``POST /v1/sessions/{sid}/diffs/revert``).

Undo puts the file back as it was before the write: it restores the recorded previous
text, or deletes a file the write created. It runs only when the file on disk is still
exactly what the write produced (its sha256 equals the recorded after-hash), so a later
change, by the agent or by the person, is never overwritten. A file tool's write is undone
from the live ledger; what a command did, and anything after a restart, from the artifact
record (:mod:`~clio_agent.gact.session_changes`), which also puts a deleted file back. Every refusal is a typed
:class:`FileChangeRefusal` the route turns into an error envelope:

* ``file_change_not_found`` (404) -- no recorded change with that id in the session;
* ``already_reverted`` (409) -- the change was undone before;
* ``undo_unavailable`` (409) -- no previous text was kept (the row names why);
* ``file_changed_since_write`` (409) -- the file is no longer what the write left;
* ``path_outside_workspace`` / ``file_policy`` / ``policy_denied`` (403) -- the same
  workspace, file-policy and permission boundary as any other write.

The undo goes through the same policy resolver as the live tool gate (as an
``fs_write_file`` call, passing the session's mode), lands an audit row in
``/v1/permissions``, and publishes ``file.diff.reverted``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact import session_changes
from clio_agent.gact.events import Event
from clio_agent.gact.file_changes import file_change_rows, file_change_to_wire
from clio_agent.gact.runtime.retention import ledger_guard
from clio_agent.runtime import plugin_places
from clio_agent.tools.execution import tool_workspace_context
from clio_agent.tools.file_policy import FilePolicyError, validate_write_path
from clio_agent.tools.fs_edit import UNDO_PREVIOUS_UNREADABLE
from clio_agent.tools.fs_write import write_bytes_with_policy, write_text_with_policy

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The permission-policy tool name an Undo is resolved and audited as.
REVERT_POLICY_TOOL = "fs_write_file"


@dataclass
class FileChangeRefusal(Exception):
    """A typed reason an Undo did not run."""

    code: str
    message: str
    status_code: int = 409
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def _live_change(app: "FastAPI", sid: str, change_id: str) -> dict[str, Any] | None:
    """The file tools' own row, which still holds the text a write replaced."""

    for row in file_change_rows(app, sid):
        if change_id in {row.get("id"), row.get("part_id")}:
            return row
    return None


def _bounded_target(app: "FastAPI", session: Any, path: str) -> tuple[Path, str | None]:
    """Resolve the target inside the session's workspace and the write file policy."""

    ws = app.state.workspaces.get(getattr(session, "workspace_id", ""))
    workspace_root = ws.root_path if ws is not None and ws.root_path else None
    target = Path(path).resolve(strict=False)
    if workspace_root is not None:
        try:
            target.relative_to(Path(workspace_root).resolve())
        except ValueError as exc:
            raise FileChangeRefusal(
                "path_outside_workspace",
                f"refused to undo a change to {target} outside workspace root {workspace_root}",
                403,
                {"path": str(target)},
            ) from exc
    plugin_places.open_once(target)  # the person asks for this one change to be undone
    try:
        with tool_workspace_context(workspace_root):
            return Path(
                validate_write_path(str(target), field="path", restores=True)
            ), workspace_root
    except FilePolicyError as exc:
        raise FileChangeRefusal(
            "file_policy", exc.message, 403, {"path": str(target), "code": exc.code}
        ) from exc


def _check_policy(app: "FastAPI", session: Any, target: Path, args: dict[str, Any]) -> None:
    from clio_agent.gact.permission_gate import (  # noqa: PLC0415
        _policy_action_for_tool,
        _record_resolved_permission,
    )

    action = _policy_action_for_tool(
        app,
        session_id=session.id,
        session=session,
        tool_name=REVERT_POLICY_TOOL,
        args=args,
        mode=str(getattr(session, "mode", "") or ""),
    )
    if action != "deny":
        return
    _record_resolved_permission(
        app,
        session_id=session.id,
        tool_name=REVERT_POLICY_TOOL,
        args=args,
        status="auto_denied",
        action="deny",
        summary=f"undo of a file change blocked by permission policy for {target}",
        reason="policy_deny",
    )
    raise FileChangeRefusal(
        "policy_denied",
        f"a permission policy denies writing {target}",
        403,
        {"path": str(target)},
    )


def _current_sha256(target: Path) -> str:
    try:
        with target.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except FileNotFoundError:
        return ""


def _refuse_unless_applied(row: dict[str, Any]) -> None:
    if row.get("status") == "reverted":
        raise FileChangeRefusal(
            "already_reverted", f"the change to {row['path']} was already undone"
        )


def _undo_unavailable(row: dict[str, Any]) -> FileChangeRefusal:
    reason = str(row.get("undo_unavailable_reason") or "")
    return FileChangeRefusal(
        "undo_unavailable",
        f"the change to {row['path']} can not be undone ({reason})",
        details={"path": row["path"], "reason": reason},
    )


def _announce(app: "FastAPI", session: Any, wire: dict[str, Any], *, deleted: bool) -> None:
    app.state.bus.publish(
        Event(
            type="file.diff.reverted",
            session_id=session.id,
            payload={"session_id": session.id, "deleted": deleted, "diff": wire},
        )
    )


def _audit(app: "FastAPI", session: Any, target: Path, args: dict[str, Any], what: str) -> None:
    from clio_agent.gact.permission_gate import _record_resolved_permission  # noqa: PLC0415

    _record_resolved_permission(
        app,
        session_id=session.id,
        tool_name=REVERT_POLICY_TOOL,
        args=args,
        status="auto_approved",
        action="allow",
        summary=f"undo: {what} {target}",
        reason="user_requested_revert",
    )


def _changed_since(target: Path, **details: Any) -> FileChangeRefusal:
    return FileChangeRefusal(
        "file_changed_since_write",
        f"{target} changed after the agent wrote it; undo would overwrite that change",
        details={"path": str(target), **details},
    )


def revert_file_change(app: "FastAPI", session: Any, change_id: str) -> dict[str, Any]:
    """Undo one recorded change; return its wire row. Raises :class:`FileChangeRefusal`."""

    row = _live_change(app, session.id, change_id)
    if row is None:
        return _revert_recorded(app, session, change_id)
    _refuse_unless_applied(row)
    created = bool(row.get("created"))
    previous = row.get("previous_content")
    if not created and previous is None:
        raise _undo_unavailable(row)
    target, workspace_root = _bounded_target(app, session, str(row["path"]))
    args = {"path": str(target), "revert_of": row["id"], "delete": created}
    _check_policy(app, session, target, args)
    current = _current_sha256(target)
    if current != row["sha256_after"]:
        raise _changed_since(target, expected_sha256=row["sha256_after"], sha256=current)
    _audit(app, session, target, args, "delete" if created else "restore")
    if created:
        target.unlink()
    else:
        with tool_workspace_context(workspace_root):
            written = write_text_with_policy(str(target), str(previous), restores=True)
        from clio_agent.gact.artifacts.minting import mint_harness_write  # noqa: PLC0415

        mint_harness_write(app, session, str(target), written, tool="diffs.revert")
    with ledger_guard(app):
        row["status"] = "reverted"
        row["reverted_at"] = datetime.now(timezone.utc).isoformat()
        row["previous_content"] = None  # restored; never needed again
        if not created:
            row["notes"] = [*(row.get("notes") or []), *written.get("notes", [])]
    wire = file_change_to_wire(row)
    _announce(app, session, wire, deleted=created)
    session_changes.record_revert(app, session, row, row["reverted_at"])
    return wire


def _revert_recorded(app: "FastAPI", session: Any, change_id: str) -> dict[str, Any]:
    """Undo a change the artifact record holds: a command's, or any after a restart."""

    row = session_changes.find_change(app, session, change_id)
    if row is None:
        raise FileChangeRefusal(
            "file_change_not_found",
            f"no recorded file change {change_id!r} in session {session.id}",
            404,
            {"session_id": session.id, "id": change_id},
        )
    _refuse_unless_applied(row)
    if not row["undo_available"]:
        raise _undo_unavailable(row)
    delete = row["kind"] == "created"
    target, workspace_root = _bounded_target(app, session, str(row["path"]))
    args = {"path": str(target), "revert_of": row["id"], "delete": delete}
    _check_policy(app, session, target, args)
    if not session_changes.is_as_changed(row, target):
        raise _changed_since(target)
    kept = None if delete else session_changes.earlier_content(app, session, row)
    data = kept.read_bytes() if kept is not None else b""
    if not delete and hashlib.sha256(data).hexdigest() != row["before"]["sha256"]:
        raise _undo_unavailable({**row, "undo_unavailable_reason": UNDO_PREVIOUS_UNREADABLE})
    _audit(app, session, target, args, "delete" if delete else "restore")
    if delete:
        target.unlink()
    else:
        with tool_workspace_context(workspace_root):
            written = write_bytes_with_policy(str(target), data, restores=True)
        from clio_agent.gact.artifacts.minting import mint_harness_write  # noqa: PLC0415

        mint_harness_write(app, session, str(target), written, tool="diffs.revert")
    at = datetime.now(timezone.utc).isoformat()
    session_changes.record_revert(app, session, row, at)
    wire = {**row, "status": "reverted", "undo_available": False, "reverted_at": at}
    if not delete and written.get("notes"):
        wire["notes"] = [*(row.get("notes") or []), *written["notes"]]
    _announce(app, session, wire, deleted=delete)
    return wire


__all__ = ["REVERT_POLICY_TOOL", "FileChangeRefusal", "revert_file_change"]
