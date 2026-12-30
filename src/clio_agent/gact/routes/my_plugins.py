"""The person's plugin files over HTTP: listing them, and deciding about them.

==============================================  ====================================================
``GET /v1/plugins/mine``                        Every plugin file, with its card, what waits and what
                                                is wrong with it. ``workspace_id`` adds its project's.
``GET /v1/plugins/mine/changes``                What the waiting version of ``ref`` changes, as text;
                                                ``applied``: what the running one changed
``POST /v1/plugins/mine/accept``                ``{ref, version, workspace_id?, keep_applying?}``
``POST /v1/plugins/mine/decline``               ``{ref, version, workspace_id?}``
``POST /v1/plugins/mine/undo``                  ``{ref, workspace_id?}``
``POST /v1/plugins/mine/update-packages``       ``{ref, workspace_id?}``: newer packages wait then
``PATCH /v1/plugins/mine``                      ``{ref, workspace_id?, only_when_picked?,
                                                keep_applying?}``
``DELETE /v1/plugins/approved-hosts``           ``ref`` and ``host``: take an approval back
==============================================  ====================================================

Each change answers the plugin's new row, except the last, which answers the hosts left. What
the store refuses is a typed error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.plugin_authoring import installed_changed
from clio_agent.gact.project_plugins import workspace_project
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.hosts import withdraw_host
from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow, Waiting
from clio_agent.plugins.store import Approved, StoreError

#: What a refusal of the store is over HTTP; any other is 422.
_STATUS = {
    "plugin_not_installed": 404,
    "trust_content_changed": 409,
    "plugin_id_taken": 409,
    "nothing_to_undo": 409,
}


def _error(
    status: int, code: str, message: str, details: dict[str, Any] | None = None
) -> HTTPException:
    info = ErrorInfo(error=code, message=message, details=details or {}, recoverable=True)
    return HTTPException(status, detail=ErrorEnvelope(error=info).model_dump(exclude_none=True))


async def _call[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except StoreError as exc:
        raise _error(_STATUS.get(exc.code, 422), exc.code, str(exc), exc.details) from exc


def waiting_row(row: Waiting) -> dict[str, Any]:
    """A version that waits for the person, as JSON."""

    return {
        "ref": row.ref,
        "place": row.place.value,
        "path": str(row.path),
        "version": row.version,
        "card": row.card.model_dump(mode="json") if row.card else None,
        "difference": row.difference.model_dump(mode="json") if row.difference else None,
        "code_changed": row.code_changed,
        "packages": [{"name": name, "version": version} for name, version in row.packages],
        "packages_changed": row.packages_changed,
        "can_keep_applying": row.can_keep_applying,
        "set_aside": row.set_aside,
    }


def file_row(row: PluginFileRow) -> dict[str, Any]:
    """One plugin file, as JSON."""

    running = row.running
    return {
        "ref": row.ref,
        "plugin": row.plugin,
        "place": row.place.value,
        "path": str(row.path),
        "running": running and {"version": running.version, "description": running.description},
        "card": row.running_card.model_dump(mode="json") if row.running_card else None,
        "waiting": waiting_row(row.waiting) if row.waiting else None,
        "diagnostics": [diagnostic.to_dict() for diagnostic in row.diagnostics],
        "left_out": list(row.left_out),
        "taken_by": list(row.taken_by),
        "only_when_picked": row.only_when_picked,
        "keep_applying": row.keep_applying,
        "approved_hosts": list(row.approved_hosts),
        "approved_methods": list(row.approved_methods),
        "approved_sign_ins": list(row.approved_sign_ins),
        "can_undo": row.can_undo,
    }


def register_my_plugin_routes(app: FastAPI) -> None:
    """Register the routes of the module's table."""

    def mine(workspace_id: str) -> PersonalPlugins:
        service = plugin_service(app)
        service.ready()
        if workspace_id and app.state.workspaces.get(workspace_id) is None:
            raise StoreError("workspace_not_found", f"no workspace {workspace_id!r}")
        return PersonalPlugins(service.store, workspace_project(app, workspace_id))

    def look(files: PersonalPlugins) -> None:
        if files.refresh():
            installed_changed(app)

    def text(body: dict[str, Any], key: str, *, optional: bool = False) -> str:
        value = body.get(key)
        if (value is None and optional) or (isinstance(value, str) and value):
            return value or ""
        raise _error(422, "invalid_request", f"{key} must be text")

    def flag(body: dict[str, Any], key: str) -> bool | None:
        value = body.get(key)
        if value is None or isinstance(value, bool):
            return value
        raise _error(422, "invalid_request", f"{key} must be true or false")

    async def change(
        request: Request, act: Callable[[PersonalPlugins, str, dict[str, Any]], Any]
    ) -> dict[str, Any]:
        """Do what a request asks of one plugin file, and answer its row."""

        body = await json_body(request, route=f"{request.method} {request.url.path}")
        ref, workspace = text(body, "ref"), text(body, "workspace_id", optional=True)

        def changed() -> dict[str, Any]:
            files = mine(workspace)
            act(files, ref, body)
            installed_changed(app)
            row = next((row for row in files.listed() if row.ref == ref), None)
            if row is None:
                raise StoreError("plugin_not_installed", f"{ref!r} is no plugin file here")
            return file_row(row)

        return await _call(changed)

    @app.get("/v1/plugins/mine")
    async def list_mine(workspace_id: str = "") -> dict[str, Any]:
        def rows() -> dict[str, Any]:
            files = mine(workspace_id)
            look(files)
            return {
                "folders": files.folders(),
                "plugins": [file_row(row) for row in files.listed()],
            }

        return await _call(rows)

    @app.get("/v1/plugins/mine/changes")
    async def changes(ref: str, workspace_id: str = "", applied: bool = False) -> dict[str, Any]:
        return await _call(lambda: mine(workspace_id).changes(ref, applied=applied))

    @app.post("/v1/plugins/mine/accept")
    async def accept(request: Request) -> dict[str, Any]:
        def act(files: PersonalPlugins, ref: str, body: dict[str, Any]) -> None:
            files.accept(
                ref, text(body, "version"), keep_applying=bool(flag(body, "keep_applying"))
            )

        return await change(request, act)

    @app.post("/v1/plugins/mine/decline")
    async def decline(request: Request) -> dict[str, Any]:
        return await change(
            request, lambda files, ref, body: files.decline(ref, text(body, "version"))
        )

    @app.post("/v1/plugins/mine/undo")
    async def undo(request: Request) -> dict[str, Any]:
        return await change(request, lambda files, ref, _body: files.undo(ref))

    @app.post("/v1/plugins/mine/update-packages")
    async def update_packages(request: Request) -> dict[str, Any]:
        return await change(request, lambda files, ref, _body: files.update_packages(ref))

    @app.patch("/v1/plugins/mine")
    async def settings(request: Request) -> dict[str, Any]:
        def act(files: PersonalPlugins, ref: str, body: dict[str, Any]) -> None:
            picked, keep = flag(body, "only_when_picked"), flag(body, "keep_applying")
            if picked is not None:
                files.only_when_picked(ref, picked)
            if keep is not None:
                files.keep_applying(ref, keep)

        return await change(request, act)

    @app.delete("/v1/plugins/approved-hosts")
    async def withdraw(ref: str, host: str, method: str = "", sign_in: str = "") -> dict[str, Any]:
        """Of any plugin, whatever marketplace it is from: a host, or with ``method`` or
        ``sign_in`` only that at the host."""

        market, _, plugin = ref.partition("/")
        store = plugin_service(app).store
        if method or sign_in:
            kind = Approved.method if method else Approved.sign_in
            entry = f"{method or sign_in} {host}"
            known = await _call(store.withdraw, market, plugin, kind, entry)
        else:
            entry, known = host, await _call(withdraw_host, app, market, plugin, host)
        if not known:
            raise _error(404, "host_not_approved", f"{entry} is not approved for {ref}")
        kept = {kind.value: list(store.approved(market, plugin, kind)) for kind in Approved}
        return {"ref": ref, **kept}


__all__ = ["file_row", "register_my_plugin_routes", "waiting_row"]
