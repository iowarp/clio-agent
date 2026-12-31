"""The pictures and PDFs of a conversation that were shown to the model and are no workspace files.

A script may show the model a picture it wrote to the conversation's scratch folder. The app cannot
read that folder, and the picture may be another one by now, or gone. What the model saw is kept
(:mod:`clio_agent.gact.viewed_media`), named by its content, and this serves that copy::

    GET /v1/sessions/{session}/shown/{sha256}

The address is the ``uri`` of the block that says it was shown. Nothing else of the scratch folder is
reachable: a file that was never shown has no copy, and one that is neither a picture nor a PDF is
refused. 404 when there is no such copy.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response

__all__ = ["register_shown_file_routes", "shown_file_path"]

_SHA256 = re.compile(r"[0-9a-f]{64}")


def shown_file_path(session_id: str, sha256: str) -> str:
    """Where the copy of a file that was shown to the model in a conversation is read."""

    return f"/v1/sessions/{session_id}/shown/{sha256}"


def _kept(root: Path, session_id: str, sha256: str) -> tuple[bytes, str] | None:
    """The copy with this content, and its type; ``None``: there is none of a picture or a PDF."""

    from clio_agent.gact.resource_mime import detect_media_type  # noqa: PLC0415
    from clio_agent.gact.view_image_tool import VIEW_IMAGE_MEDIA_TYPES  # noqa: PLC0415
    from clio_agent.gact.viewed_media import kept_copy  # noqa: PLC0415

    path = kept_copy(root, session_id, sha256)
    if path is None:
        return None
    data = path.read_bytes()
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), sha256):
        return None
    media_type, _source = detect_media_type(path.name, data[:4096])
    if media_type not in VIEW_IMAGE_MEDIA_TYPES and media_type != "application/pdf":
        return None
    return data, media_type


def register_shown_file_routes(app: FastAPI) -> None:
    """Register the route."""

    @app.get("/v1/sessions/{sid}/shown/{sha256}")
    async def shown_file(sid: str, sha256: str) -> Response:
        from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415

        session = app.state.sessions.get(sid)
        root = _workspace_root(app, session.workspace_id) if session is not None else None
        found = None
        if root is not None and _SHA256.fullmatch(sha256):
            try:
                found = await asyncio.to_thread(_kept, root, sid, sha256)
            except OSError as exc:
                raise HTTPException(status_code=404, detail="The copy cannot be read") from exc
        if found is None:
            raise HTTPException(status_code=404, detail="No such file was shown to the model")
        data, media_type = found
        return Response(
            data,
            media_type=media_type,
            headers={
                "Cache-Control": "private, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )
