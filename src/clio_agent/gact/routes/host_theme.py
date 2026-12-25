"""Host theme routes: publish and read CLIO's resolved appearance tokens for plugins."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from starlette.requests import ClientDisconnect

from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.platform_paths import ReplaceBlockedError
from clio_agent.runtime.theme_tokens import read_theme_snapshot, write_theme_snapshot


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, recoverable=True)
        ).model_dump(exclude_none=True),
    )


def register_host_theme_routes(app: FastAPI) -> None:
    """Register ``GET /v1/host/theme`` and ``PUT /v1/host/theme``."""

    # Keep writes, notifications and reads in order while Windows retries a busy file.
    publication = asyncio.Lock()

    @app.get("/v1/host/theme")
    async def get_host_theme() -> dict[str, Any]:
        async with publication:
            return await join_off_loop(read_theme_snapshot)

    @app.put("/v1/host/theme")
    async def put_host_theme(request: Request) -> dict[str, Any]:
        try:
            body = await json_body(request, route="PUT /v1/host/theme")
        except ClientDisconnect as exc:
            raise _error(499, "client_disconnected", "Theme publisher disconnected.") from exc
        try:
            async with publication:
                return await join_off_loop(write_theme_snapshot, body)
        except ValueError as exc:
            raise _error(422, "validation_error", str(exc)) from exc
        except ReplaceBlockedError as exc:
            raise _error(503, exc.reason, "The theme file is busy. Try again.") from exc


__all__ = ["register_host_theme_routes"]
