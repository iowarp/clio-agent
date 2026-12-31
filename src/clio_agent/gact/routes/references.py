"""Unified same-workspace reference discovery route."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Query

from clio_agent.gact.context_reference_domain import ContextReferenceError
from clio_agent.gact.context_reference_hdf5 import (
    LOCATOR_SEPARATOR,
    SUFFIXES,
    LocatorError,
    mentioned_objects,
)
from clio_agent.gact.context_reference_result import reference_result as _reference_result
from clio_agent.gact.context_reference_search import (
    empty_query_limit_per_kind,
    search_limit,
    search_workspace_references,
    workspace_search_degradations,
)
from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.manager import ExternalAgentManager
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.routes.workspace_file_listing import collect_workspace_file_entries
from clio_agent.gact.routes.workspace_file_read import readable_workspace_file
from clio_agent.gact.routes.workspace_file_scope import (
    WorkspaceFileScope,
    is_session_file_scope,
    resolve_workspace_file_scope,
)


async def _worktree_references(
    app: FastAPI,
    scope: WorkspaceFileScope,
    *,
    query: str,
    selected_kinds: list[str] | None,
) -> dict[str, Any]:
    """Enumerate ``@`` references strictly inside an external-agent session's worktree."""
    if selected_kinds and not ({"workspace_file", "file"} & set(selected_kinds)):
        return {"references": [], "degradations": []}

    limit = search_limit() if query.strip() else empty_query_limit_per_kind()
    rows: list[dict[str, Any]] | None = None
    if scope.external_agent_id:
        mgr = getattr(app.state, "external_agents", None)
        if mgr is None:
            mgr = ExternalAgentManager(app)
            app.state.external_agents = mgr
        try:
            agent_inst = mgr.get_agent(scope.external_agent_id)
            launcher = (
                agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
            )
        except ExternalAgentError:
            launcher = None
        list_fn = getattr(launcher, "list_worktree_files", None)
        if callable(list_fn):
            rows = list(await run_off_loop(list_fn, str(scope.root), query=query, limit=limit))

    if rows is None:
        walk = await collect_workspace_file_entries(
            app,
            scope.workspace_id,
            scope.root,
            limit=max(limit * 4, 200),
            include_hidden=False,
            exclude_service_storage=True,
            worktree=True,
        )
        needle = query.strip().casefold()
        rows = []
        for entry in walk.entries:
            if entry.get("type") != "file":
                continue
            rel = str(entry.get("path") or "").replace("\\", "/")
            name = rel.rsplit("/", 1)[-1]
            if needle and needle not in f"{name} {rel}".casefold():
                continue
            rows.append(
                {
                    "path": rel,
                    "name": name,
                    "size": int(entry.get("size") or 0),
                    "media_type": str(entry.get("media_type") or "application/octet-stream"),
                    "modified": str(entry.get("modified") or ""),
                }
            )
            if len(rows) >= limit:
                break

    results: list[dict[str, Any]] = []
    for row in rows[:limit]:
        rel = str(row.get("path") or "")
        if not rel:
            continue
        name = str(row.get("name") or rel.rsplit("/", 1)[-1])
        size = int(row.get("size") or 0)
        results.append(
            _reference_result(
                kind="workspace_file",
                ref_id=rel,
                label=name,
                detail=f"{rel} ({size} bytes)",
                media_type=str(row.get("media_type") or "application/octet-stream"),
                revision=str(row.get("modified") or ""),
                navigation={
                    "workspace_id": scope.workspace_id,
                    "path": rel,
                    "route": "/v1/workspaces/{workspace_id}/files/read",
                },
            )
        )
    return {"references": results, "degradations": []}


async def _inside_file(app: FastAPI, wid: str, query: str) -> dict[str, Any] | None:
    """The objects a mention such as ``run.h5::/entry/da`` is about; ``None``: it is no such."""

    file_id, separator, locator = query.strip().partition(LOCATOR_SEPARATOR)
    if not separator or Path(file_id).suffix.lower() not in SUFFIXES:
        return None
    root = resolve_workspace_file_scope(app, wid).root

    def rows() -> list[dict[str, Any]]:
        path = readable_workspace_file(app, wid, file_id, whole_file=False)
        return mentioned_objects(root, path, file_id, locator or "/")

    try:
        return {"references": await run_off_loop(rows), "degradations": []}
    except LocatorError as exc:
        raise ContextReferenceError(
            status_code=exc.status,
            error=exc.code,
            message=str(exc),
            details={"ref_kind": "workspace_file", "ref_id": query.strip()},
            recoverable=True,
        ).http_exception() from exc


def register_reference_routes(app: FastAPI) -> None:
    """Register the structured context-reference discovery endpoint."""

    @app.get("/v1/workspaces/{wid}/references")
    async def list_workspace_references(
        wid: str,
        q: str = "",
        kinds: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        """Search files, resources, artifacts, sessions, and agent runs.

        ``q`` of the form ``run.h5::/entry/da`` lists the objects of that group of the file.
        """

        if (inside := await _inside_file(app, wid, q)) is not None:
            return inside
        selected: list[str] | None = None
        if kinds:
            selected = []
            for value in kinds:
                selected.extend(kind.strip() for kind in value.split(",") if kind.strip())
        if is_session_file_scope(wid):
            scope = resolve_workspace_file_scope(app, wid)
            return await _worktree_references(app, scope, query=q, selected_kinds=selected)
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
