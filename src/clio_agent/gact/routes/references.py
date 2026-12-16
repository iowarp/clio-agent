"""Unified same-workspace reference discovery route."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import FastAPI, Query

from clio_agent.gact.code_git.files import list_worktree_files, worktree_reference
from clio_agent.gact.code_git.worktrees import CodeGitError
from clio_agent.gact.context_reference_domain import ContextReferenceError
from clio_agent.gact.context_reference_search import (
    search_workspace_references,
    workspace_search_degradations,
)
from clio_agent.gact.routes.code_git import _map_code_git_error, _resolve_code_worktree


def register_reference_routes(app: FastAPI) -> None:
    """Register the structured context-reference discovery endpoint."""

    @app.get("/v1/workspaces/{wid}/references")
    async def list_workspace_references(
        wid: str,
        q: str = "",
        kinds: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        """Search files, resources, artifacts, sessions, and agent runs."""

        selected: list[str] | None = None
        if kinds:
            selected = []
            for value in kinds:
                selected.extend(kind.strip() for kind in value.split(",") if kind.strip())
        if wid.startswith("code:"):
            if selected and "workspace_file" not in selected:
                return {"references": [], "degradations": []}
            sid = wid.removeprefix("code:")
            _, _, root = _resolve_code_worktree(app, sid)
            try:
                paths = await asyncio.to_thread(list_worktree_files, root, q, 50)
            except CodeGitError as exc:
                raise _map_code_git_error(exc) from exc
            return {
                "references": [worktree_reference(sid, root, p) for p in paths],
                "degradations": [],
            }
        try:
            results = await search_workspace_references(
                app,
                wid,
                query=q,
                kinds=selected,
            )
        except ContextReferenceError as exc:
            raise exc.http_exception() from exc
        # Same contract the A2UI surface listing keeps: a repository that could not
        # be read, or a row deliberately hidden, rides the response so a short list
        # is never mistaken for an empty workspace. Scoped to THIS workspace and
        # reset by the search that just ran, so it neither leaks another
        # workspace's trouble nor outlives a repository's recovery.
        return {
            "references": results,
            "degradations": workspace_search_degradations(app, wid),
        }


__all__ = ["register_reference_routes"]
