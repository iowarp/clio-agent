"""Session-bound worktree file-scope resolution for ``/v1/workspaces/{wid}/*`` routes.

Supports normal workspace IDs as well as ``session:<sid>`` (canonical) and
``code:<sid>`` (alias) scopes bound to an external-agent session's isolated
worktree. Never falls back to ``repo_root`` or the parent workspace root when a
worktree-bound session's worktree is missing or recovering from rewind.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from fastapi import FastAPI, HTTPException

from clio_agent.gact.external_agents.manager import EXTERNAL_AGENT_METADATA_KEY
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

SESSION_SCOPE_PREFIX = "session:"
CODE_SCOPE_PREFIX = "code:"
_EXPLICIT_NON_WORKTREE_MODES = frozenset({"cwd", "workspace"})


@dataclass(frozen=True)
class WorkspaceFileScope:
    """Resolved root boundary for a workspace or session-bound worktree file route."""

    workspace_id: str
    root: Path
    worktree: bool
    session_id: str | None = None
    backing_workspace_id: str = ""
    external_agent_id: str | None = None


def is_session_file_scope(wid: str) -> bool:
    """Return True if ``wid`` targets a session-bound external-agent worktree."""
    return wid.startswith(SESSION_SCOPE_PREFIX) or wid.startswith(CODE_SCOPE_PREFIX)


def extract_scoped_session_id(wid: str) -> str | None:
    """Return the session ID from ``session:<sid>`` or ``code:<sid>``, or ``None``."""
    if wid.startswith(SESSION_SCOPE_PREFIX):
        return wid[len(SESSION_SCOPE_PREFIX) :].strip() or None
    if wid.startswith(CODE_SCOPE_PREFIX):
        return wid[len(CODE_SCOPE_PREFIX) :].strip() or None
    return None


def _refuse(
    status: int, code: str, message: str, *, details: dict[str, object] | None = None
) -> NoReturn:
    raise HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=code,
                message=message,
                details=details or {},
                recoverable=status < 500,
            )
        ).model_dump(exclude_none=True),
    )


def _binding_explicitly_non_worktree(app: FastAPI, binding: Mapping[str, Any]) -> bool:
    """Return True only when the session is explicitly declared non-worktree.

    Fails closed whenever a worktree is required, implied by Git binding fields,
    or unconfirmed (including pre-provisioning startup when only ``cwd`` exists).
    """
    if binding.get("repo_root") or binding.get("branch") or binding.get("base_branch"):
        return False
    raw_mode = str(binding.get("workspace_mode") or "").strip()
    if raw_mode == "worktree":
        return False
    agent_id = str(binding.get("id") or "").strip()
    mgr = getattr(app.state, "external_agents", None)
    decl = mgr.get_declaration(agent_id) if (mgr is not None and agent_id) else None
    if decl is not None:
        return (
            str(getattr(decl, "workspace_mode", "") or "").strip() in _EXPLICIT_NON_WORKTREE_MODES
        )
    return raw_mode in _EXPLICIT_NON_WORKTREE_MODES


def resolve_external_agent_worktree_root(
    app: FastAPI,
    session_id: str,
    binding: Mapping[str, Any],
) -> Path:
    """Resolve the strict root directory for session-bound file and Git routes.

    Never infers an isolated worktree from ``cwd``: when a required worktree is
    absent, unprovisioned, or missing on disk, raises HTTP 409
    ``code_worktree_missing``.
    """
    if binding.get("pending_rewind"):
        _refuse(
            409,
            "rewind_recovery_required",
            "Session is recovering from a checkpoint rewind",
            details={"session_id": session_id},
        )

    wt = str(binding.get("worktree_path") or "").strip()
    if wt:
        root = Path(wt).expanduser().resolve()
        if not root.is_dir():
            _refuse(
                409,
                "code_worktree_missing",
                f"Session worktree directory is missing: {wt}",
                details={"session_id": session_id, "worktree_path": wt},
            )
        return root

    if not _binding_explicitly_non_worktree(app, binding):
        _refuse(
            409,
            "code_worktree_missing",
            "Session is missing its isolated worktree path",
            details={"session_id": session_id},
        )

    cwd = str(binding.get("cwd") or "").strip()
    if not cwd:
        _refuse(
            409,
            "code_worktree_missing",
            "Session has no working directory",
            details={"session_id": session_id},
        )
    root = Path(cwd).expanduser().resolve()
    if not root.is_dir():
        _refuse(
            409,
            "code_worktree_missing",
            f"Session working directory is missing: {cwd}",
            details={"session_id": session_id, "path": cwd},
        )
    return root


def resolve_workspace_file_scope(app: FastAPI, wid: str) -> WorkspaceFileScope:
    """Resolve ``wid`` to either a normal workspace root or a strict session worktree root."""
    if not is_session_file_scope(wid):
        ws = app.state.workspaces.get(wid)
        if ws is None:
            _refuse(
                404,
                "not_found",
                f"workspace not found: {wid}",
                details={"workspace_id": wid},
            )
        root = Path(ws.root_path or os.getcwd()).expanduser().resolve()
        return WorkspaceFileScope(
            workspace_id=wid,
            root=root,
            worktree=False,
            backing_workspace_id=wid,
        )

    sid = extract_scoped_session_id(wid)
    if not sid:
        _refuse(404, "session_not_found", f"session not found: {wid}")

    session = app.state.sessions.get(sid)
    if session is None:
        _refuse(
            404,
            "session_not_found",
            f"session not found: {sid}",
            details={"session_id": sid},
        )

    meta = session.metadata if isinstance(session.metadata, dict) else {}
    binding = meta.get(EXTERNAL_AGENT_METADATA_KEY)
    if not isinstance(binding, dict):
        _refuse(
            422,
            "session_not_external",
            f"session {sid!r} is not bound to an external agent",
            details={"session_id": sid},
        )

    root = resolve_external_agent_worktree_root(app, sid, binding)

    return WorkspaceFileScope(
        workspace_id=wid,
        root=root,
        worktree=True,
        session_id=sid,
        backing_workspace_id=str(session.workspace_id or ""),
        external_agent_id=str(binding.get("id") or "").strip() or None,
    )


def http_error_parts(exc: HTTPException) -> tuple[int, str, str]:
    """Extract ``(status, code, message)`` from a structured ``HTTPException``."""
    detail = exc.detail
    if isinstance(detail, dict):
        err = detail.get("error")
        if isinstance(err, dict):
            code = str(err.get("error") or "workspace_scope_error")
            msg = str(err.get("message") or code)
            return (exc.status_code, code, msg)
    return (exc.status_code, "workspace_scope_error", str(detail or "scope error"))
