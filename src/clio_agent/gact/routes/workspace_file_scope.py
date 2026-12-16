"""The folder a workspace file route serves: a workspace's root, or a Code thread's worktree.

A Code thread's panel names its scope ``code:<session id>``, so the Files tab and every
viewer behind it (text, PDF, tables, HDF5) read the thread's worktree through the same
routes the Agent workbench uses. Such a scope reads only inside the worktree: no granted
folders, uploaded inputs or plan files reach it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException

from clio_agent.gact.routes.code_git import _resolve_code_worktree
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

CODE_SCOPE_PREFIX = "code:"


@dataclass(frozen=True)
class FileScope:
    """Where a file route reads, and whether it is fenced to a Code thread's worktree."""

    root: Path
    worktree: bool = False


def file_scope(app: FastAPI, scope_id: str) -> FileScope:
    """Resolve ``scope_id`` to its folder, refusing an unknown workspace or Code thread."""

    if scope_id.startswith(CODE_SCOPE_PREFIX):
        _, _, root = _resolve_code_worktree(app, scope_id.removeprefix(CODE_SCOPE_PREFIX))
        return FileScope(root.expanduser(), worktree=True)
    workspace = app.state.workspaces.get(scope_id)
    if workspace is None:
        raise HTTPException(
            status_code=404,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="not_found",
                    message=f"workspace not found: {scope_id}",
                    recoverable=False,
                )
            ).model_dump(exclude_none=True),
        )
    return FileScope(Path(workspace.root_path or os.getcwd()).expanduser())


__all__ = ["CODE_SCOPE_PREFIX", "FileScope", "file_scope"]
