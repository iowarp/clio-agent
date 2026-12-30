"""The routes of plugin pages.

The app makes, renews and closes an opening on the workspace's authenticated routes. The
frame loads the outer document and the plugin's files from the two routes of
:data:`~clio_agent.gact.views.policy.VIEW_ROUTE`, which take no token, only read, and never
redirect.
"""

from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse

from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.contract import ViewOpeningRefusal, ViewOpeningRequest
from clio_agent.gact.views.frame_document import SCRIPT_SOURCE, STYLE_SOURCE, frame_document
from clio_agent.gact.views.openings import OpenView, open_view, view_openings
from clio_agent.gact.views.page_source import PageSourceError, view_file
from clio_agent.gact.views.policy import (
    frame_headers,
    page_address,
    page_headers,
    service_address,
)
from clio_agent.gact.views.protocol import ViewErrorReason, ViewProtocolError

__all__ = ["register_view_routes"]

#: What a browser checks before it runs or applies a file; the computer's own table may
#: call these something else.
_MEDIA_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}

_STATUS = {
    ViewOpeningRefusal.view_plugin_off: 409,
    ViewOpeningRefusal.view_not_found: 404,
    ViewOpeningRefusal.view_file_not_found: 404,
    ViewOpeningRefusal.view_file_not_matched: 422,
    ViewOpeningRefusal.view_page_missing: 404,
    ViewOpeningRefusal.view_address_unsupported: 400,
}


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, recoverable=False)
        ).model_dump(exclude_none=True),
    )


def _refusal(reason: ViewOpeningRefusal, message: str) -> HTTPException:
    return _error(_STATUS[reason], reason.value, message)


def _closed() -> HTTPException:
    return _error(
        404,
        ViewErrorReason.view_closed.value,
        "This view was closed, or its plugin was turned off. Open it again.",
    )


def _service(request: Request) -> str:
    """This service's address as the app reached it, which is where the frame loads from."""
    address = service_address(request.url.scheme, request.headers.get("host", ""))
    if address is None:
        raise _refusal(
            ViewOpeningRefusal.view_address_unsupported,
            "A plugin's page cannot be shown at this address. Open CLIO at 127.0.0.1 or by "
            "a host name.",
        )
    return address


def _media_type(path: Path) -> str:
    return _MEDIA_TYPES.get(path.suffix.lower()) or (
        mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    )


def register_view_routes(app: FastAPI) -> None:
    """Register the opening routes and the two a frame loads."""

    async def current(opening: str) -> OpenView:
        view = await asyncio.to_thread(view_openings(app).get, app, opening)
        if view is None:
            raise _closed()
        return view

    @app.post("/v1/workspaces/{workspace}/views/openings", status_code=201)
    async def create_view_opening(workspace: str, request: Request) -> dict[str, Any]:
        _service(request)
        if app.state.workspaces.get(workspace) is None:
            raise _error(404, "not_found", f"workspace not found: {workspace}")
        try:
            body = ViewOpeningRequest.decode(await request.json())
        except ViewProtocolError as exc:
            raise _error(422, exc.reason.value, str(exc)) from exc
        except ValueError as exc:
            raise _error(422, "invalid_request", "The body is not JSON.") from exc
        try:
            view = await open_view(app, workspace, body)
        except PageSourceError as exc:
            raise _refusal(exc.reason, str(exc)) from exc
        except LookupError as exc:
            raise _error(404, "not_found", str(exc)) from exc
        return view.opening.encode()

    @app.post("/v1/workspaces/{workspace}/views/openings/{opening}/renew")
    async def renew_view_opening(workspace: str, opening: str) -> dict[str, Any]:
        if (await current(opening)).opening.workspace_id != workspace:
            raise _closed()
        view = await asyncio.to_thread(view_openings(app).renew, app, opening)
        if view is None:
            raise _closed()
        return {"lease_seconds": view.opening.lease_seconds}

    @app.delete("/v1/workspaces/{workspace}/views/openings/{opening}", status_code=204)
    async def close_view_opening(workspace: str, opening: str) -> Response:
        view = await asyncio.to_thread(view_openings(app).get, app, opening)
        if view is not None and view.opening.workspace_id != workspace:
            raise _closed()
        view_openings(app).close(opening)
        return Response(status_code=204)

    @app.get("/v1/views/{opening}/frame")
    async def view_frame(opening: str, request: Request) -> Response:
        view = await current(opening)
        address = page_address(_service(request), opening)
        return HTMLResponse(
            frame_document(
                opening=opening,
                page=address + quote(view.source.entry),
                title=view.opening.title,
            ),
            headers=frame_headers(address, script=SCRIPT_SOURCE, style=STYLE_SOURCE),
        )

    @app.get("/v1/views/{opening}/page/{path:path}")
    async def view_page(opening: str, path: str, request: Request) -> Response:
        view = await current(opening)
        headers = page_headers(page_address(_service(request), opening), view.opening.network)
        target = await asyncio.to_thread(view_file, view.source.folder, path)
        if target is None:
            return Response("Not found", status_code=404, headers=headers)
        return FileResponse(target, media_type=_media_type(target), headers=headers)
