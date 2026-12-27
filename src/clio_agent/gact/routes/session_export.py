"""Authenticated raw transcripts and portable session export downloads."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.types import Receive, Scope, Send

from clio_agent.gact.routes.content_disposition import content_disposition
from clio_agent.gact.session_export import build_transcript, build_transcript_with_scopes
from clio_agent.gact.session_export_archive import (
    ExportMode,
    build_session_export,
    build_session_export_with_summary,
    preview_session_document_omissions,
)
from clio_agent.gact.session_export_document_media import (
    DocumentRenderIndex,
    scrub_transcript_document_renders,
)
from clio_agent.gact.session_export_downloads import ExportDownloads
from clio_agent.gact.session_export_review import review_summary
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


class VisualReview(BaseModel):
    """Frontend renderer and its captured, credential-free visual dependencies.

    The renderer is the UI build's own offline bundle, so its size follows the UI;
    a fixed cap here refused every export once the bundle outgrew it.
    """

    javascript: str = Field(min_length=1)
    stylesheet: str
    snapshot: dict[str, Any]


class VisualExport(BaseModel):
    """An offline review request; optional payloads follow the chosen scope."""

    mode: ExportMode = "transcript"
    omit_document_content: bool = False
    omit_document_renders: bool = False
    visual_review: VisualReview


class _ExportFileResponse(FileResponse):
    """Remove the temporary ZIP even when its browser download is interrupted."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # FileResponse's background task runs only after a successful send.
            # Its file handle is closed before this finally clause, including
            # cancellation; a single unlink must not itself await cancellation.
            Path(self.path).unlink(missing_ok=True)


def _error(status: int, reason: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=reason, message=message, recoverable=False)
        ).model_dump(exclude_none=True),
    )


def register_session_export_routes(app: FastAPI) -> None:
    """Register downloads without projecting away recorded payloads."""
    downloads = ExportDownloads()
    app.state.session_export_downloads = downloads

    @app.get("/v1/sessions/{sid}/export-review", response_model=None)
    async def export_review_summary(sid: str) -> dict[str, Any]:
        """Return references and child IDs for visual capture, without large raw trace payloads."""
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        try:
            transcript = await asyncio.to_thread(build_transcript, app, sid)
        except (OSError, ValueError) as exc:
            raise _error(409, "session_export_failed", str(exc)) from exc

        return await asyncio.to_thread(review_summary, app, transcript)

    @app.get("/v1/sessions/{sid}/export-document-omissions", response_model=None)
    async def export_document_omissions(
        sid: str, mode: ExportMode = "transcript"
    ) -> dict[str, Any]:
        """Preview per-document counts of passages and images omitted by document redaction."""
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        try:
            transcript, scopes = await asyncio.to_thread(build_transcript_with_scopes, app, sid)
            return await asyncio.to_thread(
                preview_session_document_omissions,
                app,
                transcript,
                mode,
                active_scopes=scopes,
            )
        except (OSError, ValueError) as exc:
            raise _error(409, "session_export_failed", str(exc)) from exc

    @app.get("/v1/session-export-downloads/{ticket}", response_model=None)
    async def download_prepared_export(ticket: str) -> FileResponse:
        """Stream one authenticated-prepared ZIP directly to the browser's download manager."""
        item = downloads.take(ticket)
        if item is None:
            raise _error(
                404, "export_download_unavailable", "Export download expired or was already used."
            )
        return _ExportFileResponse(
            item.path,
            media_type={".html": "text/html", ".png": "image/png"}.get(
                Path(item.filename).suffix, "application/zip"
            ),
            headers={
                "Content-Disposition": content_disposition(item.filename),
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        )

    @app.post("/v1/sessions/{sid}/export-download", response_model=None)
    async def prepare_export_download(sid: str, body: VisualExport) -> dict[str, Any]:
        """Prepare an archive without sending its potentially large bytes through UI memory."""
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        omit = bool(body.omit_document_content or body.omit_document_renders)
        try:
            transcript, scopes = await asyncio.to_thread(build_transcript_with_scopes, app, sid)
            path, document_omissions = await asyncio.to_thread(
                build_session_export_with_summary,
                app,
                transcript,
                body.mode,
                body.visual_review.model_dump(),
                omit_document_content=omit,
                active_scopes=scopes,
            )
            name = str(transcript["session"].get("title") or sid)
            name = "".join(c if c.isalnum() or c in "._-" else "-" for c in name).strip(".-") or sid
            extension = "html" if body.mode == "transcript" else "zip"
            filename = f"{name}.{body.mode}.{extension}"
            return {
                "download_path": downloads.add(path, filename),
                "filename": filename,
                "document_omissions": document_omissions,
            }
        except (OSError, ValueError) as exc:
            raise _error(409, "session_export_failed", str(exc)) from exc

    @app.get("/v1/sessions/{sid}/export", response_model=None)
    async def export_session(
        sid: str,
        mode: ExportMode | None = None,
        omit_document_content: bool = False,
        omit_document_renders: bool = False,
    ) -> Any:
        """Return raw JSON by default, or a portable ZIP for an explicit export mode."""
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        omit = bool(omit_document_content or omit_document_renders)
        try:
            transcript, scopes = await asyncio.to_thread(build_transcript_with_scopes, app, sid)
            if mode is None:
                if omit:

                    def _scrub_raw() -> dict[str, Any]:
                        idx = DocumentRenderIndex(app, transcript)
                        cleaned, _ = scrub_transcript_document_renders(transcript, idx)
                        cleaned["document_omissions"] = idx.document_omission_summary()
                        return cleaned

                    return await asyncio.to_thread(_scrub_raw)
                return transcript
            path = await asyncio.to_thread(
                build_session_export,
                app,
                transcript,
                mode,
                omit_document_content=omit,
                active_scopes=scopes,
            )
        except (OSError, ValueError) as exc:
            raise _error(409, "session_export_failed", str(exc)) from exc
        return _ExportFileResponse(
            path,
            media_type="text/html" if mode == "transcript" else "application/zip",
            headers={
                "Content-Disposition": content_disposition(
                    f"{sid}.{mode}.{'html' if mode == 'transcript' else 'zip'}"
                )
            },
        )

    @app.post("/v1/sessions/{sid}/export", response_model=None)
    async def export_visual_session(sid: str, body: VisualExport) -> FileResponse:
        """Package the client's offline renderer and captured visual dependencies.

        The server remains the authority for the raw transcript and effect/workspace
        bytes. Client snapshots are review data, never interpreted as file paths.
        """
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        omit = bool(body.omit_document_content or body.omit_document_renders)
        try:
            transcript, scopes = await asyncio.to_thread(build_transcript_with_scopes, app, sid)
            path = await asyncio.to_thread(
                build_session_export,
                app,
                transcript,
                body.mode,
                body.visual_review.model_dump(),
                omit_document_content=omit,
                active_scopes=scopes,
            )
        except (OSError, ValueError) as exc:
            raise _error(409, "session_export_failed", str(exc)) from exc
        return _ExportFileResponse(
            path,
            media_type="text/html" if body.mode == "transcript" else "application/zip",
            headers={
                "Content-Disposition": content_disposition(
                    f"{sid}.{body.mode}.{'html' if body.mode == 'transcript' else 'zip'}"
                )
            },
        )
