"""Unified same-workspace reference discovery route."""

from __future__ import annotations

from collections.abc import Coroutine
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request
from starlette.requests import ClientDisconnect

from clio_agent.gact.context_reference_domain import ContextReferenceError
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
from clio_agent.gact.mentions import find_items, find_places, mention_rows
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.request_disconnect import while_connected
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
            sid = scope.session_id or ""
            agent_inst = mgr.session_agent(sid, mgr.session_binding(sid) or {})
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


async def _from_plugin(
    app: FastAPI, request: Request, wid: str, query: str, session_id: str, mention: str
) -> dict[str, Any] | None:
    """What a plugin lists for ``query``; ``None``: it is for CLIO's own search.

    When the request goes away, because more was typed, the plugin's function is stopped.
    """

    workspace = resolve_workspace_file_scope(app, wid).backing_workspace_id
    work: Coroutine[Any, Any, dict[str, Any] | None]
    if mention:
        work = find_items(app, workspace, session_id, mention, query)
    else:
        work = find_places(
            app,
            workspace,
            session_id,
            query,
            lambda file: readable_workspace_file(app, wid, file, whole_file=False),
        )
    try:
        return await while_connected(request, work)
    except ClientDisconnect as exc:
        raise HTTPException(409, "The list was no longer wanted.") from exc


def register_reference_routes(app: FastAPI) -> None:
    """Register the discovery of what a message can reference."""

    @app.get("/v1/workspaces/{wid}/mentions")
    def list_mentions(wid: str, session_id: str = "") -> dict[str, Any]:
        """What plugins add to ``@``: a group of the menu each, or the files they look into."""

        workspace = resolve_workspace_file_scope(app, wid).backing_workspace_id
        rows = mention_rows(app, workspace, session_id)
        return {"mentions": [row.model_dump(mode="json") for row in rows]}

    @app.get("/v1/workspaces/{wid}/references")
    async def list_workspace_references(
        request: Request,
        wid: str,
        q: str = "",
        session_id: str = "",
        mention: str = "",
        kinds: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        """Search files, resources, artifacts, sessions, and agent runs.

        ``mention`` is one of ``/mentions``: its plugin lists what fits ``q``. A ``q`` such as
        ``run.h5::/entry/da`` lists what is at that place in the file, by the plugin that looks
        into such files. Of the plugins it is those of the conversation ``session_id``.
        """

        query = q.strip()
        if mention or "::" in query:
            found = await _from_plugin(app, request, wid, query, session_id, mention)
            if found is not None:
                return found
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
