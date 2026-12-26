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

import logging
import re
from pathlib import Path
from typing import Any

from clio_agent.paths import user_state_dir, workspace_key
from clio_agent.platform_paths import resolve_existing_path, win_extended_path
from clio_agent.runtime.session_scratch import WHY_SESSION_DELETED, remove_session_scratch
from clio_agent.tools.servers.shell_spill_store import (
    SPILL_DIRNAME,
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


def delete_session_tool_output(app: Any, workspace_id: str, session_id: str) -> int:
    """Remove ``session_id``'s spill folder and scratch folder; return spilled files removed.

    Args:
        app: The GACT app (its ``state.workspaces`` resolves the workspace root).
        workspace_id: The deleted session's workspace id.
        session_id: The deleted session's id.

    Returns:
        The number of spilled files removed (0 when there were none).
    """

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
    return delete_session_spills(root, session_id)


__all__ = [
    "NO_WORKSPACE_ROOT_REASON",
    "delete_session_tool_output",
    "prior_output_keys",
    "task_result_location",
    "task_result_path",
]
