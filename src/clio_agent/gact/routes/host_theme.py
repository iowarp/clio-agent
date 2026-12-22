"""Host theme routes: publish and read CLIO's resolved appearance tokens for plugins."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.runtime.theme_tokens import read_theme_snapshot, write_theme_snapshot


def register_host_theme_routes(app: FastAPI) -> None:
    """Register ``GET /v1/host/theme`` and ``PUT /v1/host/theme``."""

    @app.get("/v1/host/theme")
    async def get_host_theme() -> dict[str, Any]:
        return read_theme_snapshot()

    @app.put("/v1/host/theme")
    async def put_host_theme(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="PUT /v1/host/theme")
        try:
            return write_theme_snapshot(body)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message=str(exc),
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            ) from exc


__all__ = ["register_host_theme_routes"]
