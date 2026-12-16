"""Code thread worktree files: the `@` mention search and the file viewer's reads."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, Query

from clio_agent.gact.code_git.files import list_worktree_files, worktree_reference
from clio_agent.gact.code_git.worktrees import CodeGitError
from clio_agent.gact.routes.code_git import _map_code_git_error, _resolve_code_worktree

#: Rows one mention search returns; the menu shows fewer, a typed path narrows the rest.
_REFERENCE_LIMIT = 50


def register_code_file_routes(app: FastAPI) -> None:
    """Register ``/v1/code/sessions/{sid}/references`` on ``app``."""

    @app.get("/v1/code/sessions/{sid}/references")
    async def list_code_references(
        sid: str, q: str = "", limit: int = Query(_REFERENCE_LIMIT, ge=1, le=500)
    ) -> dict[str, Any]:
        _, _, root = _resolve_code_worktree(app, sid)
        try:
            paths = await asyncio.to_thread(list_worktree_files, root, q, limit)
        except CodeGitError as exc:
            raise _map_code_git_error(exc) from exc
        return {"references": [worktree_reference(sid, root, p) for p in paths], "degradations": []}
