"""Reference resolution route (A2 remote media): ``artifact:``/``resource:`` -> fetch path.

A viewer connected to a (possibly remote) CLIO cannot dereference an
``artifact:`` or ``resource:`` reference itself: the scheme means nothing to a
browser, and the bytes live behind the service's bearer. This route turns one
reference into its metadata plus the service-relative ``fetch_path`` of the
existing byte route, which the client then reads through its authenticated
transport. The grammar lives in :mod:`clio_agent.gact.artifacts.references`;
this module only binds it to HTTP and to the requesting session's workspace.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse


def register_artifact_reference_routes(app: FastAPI) -> None:
    """Register ``GET /v1/sessions/{sid}/references/resolve`` and the plugin-asset bytes."""

    from clio_agent.gact import plugin_assets  # noqa: PLC0415
    from clio_agent.gact.artifacts.references import (  # noqa: PLC0415
        ReferenceResolutionError,
        resolve_reference,
    )
    from clio_agent.gact.routes.artifacts import (  # noqa: PLC0415
        _artifact_error,
        _audit,
        _session_workspace_id,
    )

    def _typed(exc: ReferenceResolutionError) -> Exception:
        return _artifact_error(
            status_code=exc.status_code,
            error=exc.error,
            message=exc.message,
            details=exc.details,
            recoverable=exc.status_code < 500,
        )

    @app.get("/v1/sessions/{sid}/references/resolve")
    async def resolve_session_reference(sid: str, uri: str) -> dict[str, Any]:
        """Resolve one A2UI content reference for a viewer of session ``sid``.

        Returns ``{uri, kind, workspace_id, name, media_type, size_bytes,
        fetch_path, ...}``; ``fetch_path`` is a ``/v1/...`` route the client GETs
        with its bearer. Workspace-less ``resource`` forms resolve in the
        session's workspace. Failures are typed: ``reference_uri_invalid`` (422),
        ``reference_not_found`` (404), ``reference_workspace_unresolved`` (409),
        and an unknown session is ``not_found`` (404).
        """

        workspace_id = _session_workspace_id(app, sid)
        if workspace_id is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        try:
            if plugin_assets.is_plugin_asset(uri):
                resolved = plugin_assets.resolve(app, sid, uri)
            else:
                resolved = await resolve_reference(app, uri, session_workspace_id=workspace_id)
        except ReferenceResolutionError as exc:
            if exc.status_code == 404:
                from clio_agent.gact.mcp_app_closed_views import (  # noqa: PLC0415
                    closed_view_for_reference,
                )

                closed_view = closed_view_for_reference(app, sid, uri)
                if closed_view is not None:
                    exc.details = {**exc.details, "closed_view": closed_view}
            raise _typed(exc) from exc
        _audit(app, route="resolve_session_reference", session_id=sid, kind=resolved["kind"])
        return resolved

    @app.get("/v1/sessions/{sid}/references/closed-frames/{app_id}/{frame_id}")
    async def read_closed_reference_frame(sid: str, app_id: str, frame_id: str) -> FileResponse:
        """Serve a kept frame for an already-closed view referenced from session ``sid``."""
        if _session_workspace_id(app, sid) is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        from clio_agent.gact.mcp_app_closed_views import (  # noqa: PLC0415
            read_closed_view_frame_for_session,
        )

        found = read_closed_view_frame_for_session(app, sid, app_id, frame_id)
        if found is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message="closed view frame not found",
                details={"session_id": sid, "app_instance_id": app_id, "frame_id": frame_id},
            )
        target, mime_type = found
        return FileResponse(
            target,
            media_type=mime_type,
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/v1/sessions/{sid}/plugin-assets/{plugin}/{path:path}")
    async def read_plugin_asset(sid: str, plugin: str, path: str) -> FileResponse:
        """The bytes of a file under ``plugin``'s ``assets/`` folder, for a viewer of
        ``sid``: only a plugin that session's agent resolves (``plugin_assets``)."""

        if _session_workspace_id(app, sid) is None:
            raise _artifact_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        try:
            target = plugin_assets.asset_file(app, sid, plugin, path)
        except ReferenceResolutionError as exc:
            raise _typed(exc) from exc
        return FileResponse(target, media_type=plugin_assets.media_type(target))


__all__ = ["register_artifact_reference_routes"]
