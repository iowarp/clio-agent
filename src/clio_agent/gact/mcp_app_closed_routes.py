"""HTTP routes for closed MCP App records and kept frames.

Bound to the view by the same ``data_ref`` capability as the other MCP App routes:
a wrong ``data_ref`` always receives a plain ``404 not_found``.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from clio_agent.gact.mcp_app_closed_views import (
    MAX_FRAME_BYTES,
    get_closed_view,
    normalize_image_mime_type,
    read_view_frame,
    save_view_frame,
)
from clio_agent.gact.routes._body import json_body

if TYPE_CHECKING:
    from clio_agent.gact.mcp_apps import MCPAppRecord

__all__ = ["register_closed_view_routes"]


def register_closed_view_routes(
    app: FastAPI, resolve: Callable[[str, str, str], "MCPAppRecord"]
) -> None:
    """Register closed-view metadata and kept-frame read/push routes."""
    from clio_agent.gact.mcp_apps import _not_found  # noqa: PLC0415

    @app.get("/v1/sessions/{sid}/mcp-apps/{app_id}/closed")
    async def get_mcp_app_closed(sid: str, app_id: str, data_ref: str) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
            raise _not_found()
        closed_view = get_closed_view(app, sid, app_id, data_ref)
        if closed_view is None:
            raise _not_found()
        return {"closed_view": closed_view}

    @app.get("/v1/sessions/{sid}/mcp-apps/{app_id}/frames/{frame_id}")
    async def get_mcp_app_frame(
        sid: str, app_id: str, frame_id: str, data_ref: str
    ) -> FileResponse:
        if app.state.sessions.get(sid) is None:
            raise _not_found()
        found = read_view_frame(app, sid, app_id, frame_id, data_ref)
        if found is None:
            raise _not_found()
        target, mime_type = found
        return FileResponse(
            target,
            media_type=mime_type,
            headers={
                "Cache-Control": "private, max-age=3600",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/v1/sessions/{sid}/mcp-apps/{app_id}/frames")
    async def post_mcp_app_frame(
        sid: str, app_id: str, data_ref: str, request: Request
    ) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
            raise _not_found()
        try:
            resolve(sid, app_id, data_ref)
        except HTTPException:
            # Allow a surface unmounting right as a view closes to save its last frame
            # when it presents the matching capability.
            if get_closed_view(app, sid, app_id, data_ref) is None:
                raise _not_found() from None
        body = await json_body(request, route="POST MCP App frame")
        raw_b64 = body.get("image")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise HTTPException(status_code=422, detail="image (base64) is required")
        mime_type = str(body.get("mime_type") or "image/png")
        if normalize_image_mime_type(mime_type) is None:
            raise HTTPException(status_code=422, detail=f"unsupported image mime_type: {mime_type}")
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="image must be valid base64") from exc
        if not raw or len(raw) > MAX_FRAME_BYTES:
            raise HTTPException(status_code=422, detail="image size out of bounds")
        frame = save_view_frame(
            app,
            sid,
            app_id,
            data=raw,
            mime_type=mime_type,
            source=str(body.get("source") or "surface")[:40],
            width=body.get("width"),
            height=body.get("height"),
            data_ref=data_ref,
        )
        if frame is None:
            raise HTTPException(status_code=422, detail="could not store frame")
        return {"frame": frame}
