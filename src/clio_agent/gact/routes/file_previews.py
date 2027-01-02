"""Workspace file previews: a PDF of any workspace file, no conversation required."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from clio_agent.gact.documents.file_previews import (
    FilePreviewError,
    preview_file,
    preview_pdf,
)
from clio_agent.gact.documents.renditions import (
    RenditionError,
    RenditionPreparingError,
    RenditionUnavailableError,
)
from clio_agent.gact.routes.documents import (
    _error,
    preparing_error,
    run_while_connected,
    unavailable_error,
)

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


class CreateFilePreviewRequest(BaseModel):
    """A workspace file to preview, by workspace-relative or absolute path."""

    path: str = Field(min_length=1)
    format: Literal["pdf"] = "pdf"
    #: Make a new PDF where a font has come since that the kept one lacked.
    again: bool = False


def register_file_preview_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register sessionless PDF previews of workspace files."""

    del deps

    @app.post("/v1/workspaces/{workspace_id}/file-previews")
    async def create_file_preview(
        workspace_id: str,
        request: CreateFilePreviewRequest,
        http: Request,
    ) -> dict[str, object]:
        try:
            preview = await run_while_connected(
                http, lambda: preview_file(app, workspace_id, request.path, again=request.again)
            )
        except FilePreviewError as exc:
            raise _error(exc.status, exc.code, str(exc), path=request.path) from exc
        except RenditionPreparingError as exc:
            raise preparing_error(exc) from exc
        except RenditionUnavailableError as exc:
            raise unavailable_error(exc) from exc
        except RenditionError as exc:
            raise _error(
                422, "rendition_failed", str(exc), path=request.path, reason=exc.reason
            ) from exc
        except OSError as exc:
            raise _error(422, "rendition_failed", str(exc), path=request.path) from exc
        return preview.to_json()

    @app.get("/v1/workspaces/{workspace_id}/file-previews/{source_sha256}/pdf")
    async def get_file_preview_pdf(
        workspace_id: str, source_sha256: str, pdf_sha256: str
    ) -> FileResponse:
        try:
            prepared = await asyncio.to_thread(
                preview_pdf, app, workspace_id, source_sha256, pdf_sha256
            )
        except FilePreviewError as exc:
            raise _error(exc.status, exc.code, str(exc)) from exc
        except RenditionError as exc:
            raise _error(422, "rendition_failed", str(exc)) from exc
        name = Path(prepared.pdf).name
        return FileResponse(
            prepared.pdf,
            media_type="application/pdf",
            headers={
                "ETag": f'"sha256:{prepared.pdf_sha256}"',
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}",
            },
        )


__all__ = ["CreateFilePreviewRequest", "register_file_preview_routes"]
