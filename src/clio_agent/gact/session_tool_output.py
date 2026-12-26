"""Resolve session-owned tool output across moves and clean it up on deletion.

The shell tool spills oversize output to
``<workspace state>/tool-output/<session_id>/``
(:mod:`clio_agent.tools.servers.shell_spill_store`). The session owns those
files, so the session-delete route calls :func:`delete_session_tool_output`
next to the other per-session cleanups. Retention is tied to the session's
life, never a timer or a TTL. The same call removes the session's own scratch folder
(:func:`clio_agent.runtime.session_scratch.remove_session_scratch`); a scratch folder
left behind by a session that was never deleted is swept after its retention.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import stat
from pathlib import Path
from typing import Any

from clio_agent.paths import user_state_dir, workspace_key
from clio_agent.platform_paths import resolve_existing_path, win_extended_path
from clio_agent.runtime.session_scratch import WHY_SESSION_DELETED, remove_session_scratch
from clio_agent.tools.servers.shell_spill_store import (
    SPILL_DIRNAME,
    SPILLS_DELETE_FAILED_REASON,
    delete_session_spills,
    spill_directory,
)

logger = logging.getLogger(__name__)

#: Typed reason when a deleted session's workspace root cannot be resolved.
NO_WORKSPACE_ROOT_REASON = "tool_output_cleanup_no_workspace_root"


def prior_output_keys(app: Any, session: Any) -> set[str]:
    """Workspace keys whose absolute links can still appear in this session's history."""
    move = getattr(session, "metadata", {}).get("last_workspace_move")
    if not isinstance(move, dict):
        return set()
    keys = move.get("tool_output_keys")
    if isinstance(keys, list):
        return {key for key in keys if isinstance(key, str) and re.fullmatch("[0-9a-f]{24}", key)}
    # Moves recorded before keys were retained only named the previous workspace.
    prior = app.state.workspaces.get(str(move.get("from_workspace_id") or ""))
    return {workspace_key(prior.root_path)} if prior and prior.root_path else set()


def task_result_location(
    app: Any, requested: Path, *, workspace_id: str | None = None, session_id: str | None = None
) -> Path | None:
    """Locate a recorded primary link in the current owner's store, not a read grant.

    A preview supplies its authorized workspace, a citation or model read its session.
    Prior workspace paths identify links; they are never opened or searched.
    """
    if (
        not (workspace_id or session_id)
        or not requested.is_absolute()
        or not re.fullmatch(r"r-[0-9a-f]{16}(?:-v[1-9][0-9]*)?\.(?:txt|json)", requested.name)
    ):
        return None
    state = user_state_dir()
    try:
        key, store, sid = requested.parent.relative_to(state / "workspaces").parts
    except ValueError:
        return None
    if store != SPILL_DIRNAME or (session_id is not None and sid != session_id):
        return None
    session = app.state.sessions.get(sid)
    if session is None or (workspace_id is not None and session.workspace_id != workspace_id):
        return None
    workspace = app.state.workspaces.get(session.workspace_id)
    if not workspace or not workspace.root_path:
        return None
    folder = spill_directory(workspace.root_path, session_id=sid)
    if folder.name != sid or folder.parent.name != SPILL_DIRNAME:
        return None
    if requested.parent != folder and key not in prior_output_keys(app, session):
        return None
    return folder / requested.name


def task_result_path(
    app: Any, requested: Path, *, workspace_id: str | None = None, session_id: str | None = None
) -> Path | None:
    """Openable primary path for previews and citations; reject redirected storage."""
    current = task_result_location(app, requested, workspace_id=workspace_id, session_id=session_id)
    if current is None:
        return None
    state = user_state_dir()
    target = resolve_existing_path(current)
    if target != resolve_existing_path(state) / current.relative_to(state):
        raise PermissionError("Managed result path is redirected")
    return Path(win_extended_path(target))


def output_stat(path: Path) -> os.stat_result:
    """Check a managed entry without following redirected storage."""
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise OSError(f"Refusing redirected tool output: {path}")
    return info


def output_directory_exists(folder: Path) -> bool:
    """Check every directory below the managed state root, including junctions."""
    path = Path(win_extended_path(user_state_dir()))
    for part in folder.relative_to(path).parts:
        path = path / part
        try:
            if not stat.S_ISDIR(output_stat(path).st_mode):
                raise NotADirectoryError(str(path))
        except FileNotFoundError:
            return False
    return True


def _retire_matching_links(current: Path, other: Path) -> int:
    """Enumerate only the owner; probe the same relative names in one other store."""
    removed = 0
    for entry in current.iterdir():
        candidate = other / entry.name
        try:
            owner = output_stat(entry)
            link = output_stat(candidate)
            if stat.S_ISDIR(link.st_mode) and stat.S_ISDIR(owner.st_mode):
                removed += _retire_matching_links(entry, candidate)
            elif (
                stat.S_ISREG(owner.st_mode)
                and stat.S_ISREG(link.st_mode)
                and link.st_ino
                and link.st_nlink > 1
                and os.path.samestat(owner, link)
            ):
                candidate.unlink()
                removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "reason=%s path=%s error=%r", SPILLS_DELETE_FAILED_REASON, candidate, exc
            )
    if removed:
        try:
            other.rmdir()
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY:
                raise
    return removed


def retire_output_links(app: Any, session: Any, root: str, family_workspace_id: str = "") -> int:
    """After confirmation, retire only proven hard links, never equal-byte copies."""
    keys = prior_output_keys(app, session)
    if family_workspace_id and family_workspace_id != session.workspace_id:
        family = app.state.workspaces.get(family_workspace_id)
        if family and family.root_path:
            keys.add(workspace_key(family.root_path))
    if not keys:
        return 0
    folder = Path(win_extended_path(spill_directory(root, session_id=session.id)))
    if folder.name != session.id or folder.parent.name != SPILL_DIRNAME:
        return 0
    removed = 0
    workspace = folder.parent.parent
    keys.discard(workspace.name)
    for key in keys:
        other = workspace.with_name(key) / SPILL_DIRNAME / session.id
        try:
            if output_directory_exists(other) and output_directory_exists(folder):
                removed += _retire_matching_links(folder, other)
        except OSError as exc:
            logger.warning("reason=%s path=%s error=%r", SPILLS_DELETE_FAILED_REASON, other, exc)
    return removed


def delete_session_tool_output(app: Any, session: Any, family_workspace_id: str) -> int:
    """Remove the confirmed deleted row's own spills, scratch and verified move links."""
    session_id, workspace_id = session.id, session.workspace_id

    remove_session_scratch(session_id, why=WHY_SESSION_DELETED)  # needs no workspace
    workspaces = getattr(app.state, "workspaces", None)
    workspace = workspaces.get(workspace_id) if workspaces is not None and workspace_id else None
    root = str(getattr(workspace, "root_path", "") or "")
    if not root:
        logger.info(
            "tool output cleanup skipped reason=%s session=%s workspace=%s",
            NO_WORKSPACE_ROOT_REASON,
            session_id,
            workspace_id,
        )
        return 0
    folder = Path(win_extended_path(spill_directory(root, session_id=session_id)))
    try:
        if not output_directory_exists(folder):
            return 0
    except OSError as exc:
        logger.warning("reason=%s path=%s error=%r", SPILLS_DELETE_FAILED_REASON, folder, exc)
        return 0
    links = retire_output_links(app, session, root, family_workspace_id)
    return links + delete_session_spills(root, session_id)


__all__ = [
    "NO_WORKSPACE_ROOT_REASON",
    "delete_session_tool_output",
    "output_directory_exists",
    "output_stat",
    "prior_output_keys",
    "retire_output_links",
    "task_result_location",
    "task_result_path",
]
