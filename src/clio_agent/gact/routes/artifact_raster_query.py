"""Resample registered raster artifacts for an interactive viewport."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.routes.artifact_table_preview import _error
from clio_agent.gact.routes.table_route_shared import table_source


class RasterOverlayRequest(BaseModel):
    """An integer variable of the same store to sample on the same cells."""

    model_config = ConfigDict(extra="forbid")

    variable: str = Field(min_length=1, max_length=256)


class RasterQueryRequest(BaseModel):
    """Visible extent and target sample count for one viewport request."""

    width: int = Field(default=512, ge=1, le=1024)
    height: int = Field(default=512, ge=1, le=1024)
    extent: tuple[float, float, float, float] | None = None
    variable: str | None = None
    band: int = Field(default=1, ge=1)
    #: Leading-dimension values to draw (nearest), e.g. {"time": "2024-09-26T12:00"}.
    select: dict[str, str | float | int] | None = None
    #: A second, integer variable returned as categories for the same cells.
    overlay: RasterOverlayRequest | None = None


def register_artifact_raster_query_routes(app: FastAPI) -> None:
    """Add the bounded raster-query owner route to the GACT application."""

    semaphore = asyncio.Semaphore(4)

    @app.post("/v1/artifacts/{artifact_id}/raster-query")
    async def artifact_raster_query(
        artifact_id: str, body: RasterQueryRequest, request: Request
    ) -> dict[str, Any]:
        """Return finite/null samples for the visible extent of a registered grid."""

        registry = await asyncio.to_thread(get_registry, app)
        found = registry.get_by_artifact_id(artifact_id)
        if found is None:
            raise _error(
                404, "not_found", f"artifact not found: {artifact_id}", artifact_id=artifact_id
            )
        record, version = found
        from clio_agent.gact.artifacts.raster_query import RasterQueryError  # noqa: PLC0415

        try:
            path = await asyncio.to_thread(table_source, app, record, version)
            if await request.is_disconnected():
                raise _error(499, "client_disconnected", "Raster query client disconnected.")
            return await _run_bounded_query(semaphore, path, record.name, body, timeout=30)
        except RasterQueryError as exc:
            raise _error(exc.status_code, exc.code, str(exc), artifact_id=artifact_id) from exc
        except TimeoutError as exc:
            raise _error(504, "raster_query_timeout", "Raster query exceeded 30 seconds.") from exc


async def _run_bounded_query(
    semaphore: asyncio.Semaphore,
    path: Path,
    name: str,
    body: RasterQueryRequest,
    *,
    timeout: float,
) -> dict[str, Any]:
    """Hold the concurrency slot until the worker thread actually exits."""

    await semaphore.acquire()
    try:
        worker = asyncio.create_task(asyncio.to_thread(_query, path, name, body))
    except BaseException:
        semaphore.release()
        raise

    def release_when_done(done: asyncio.Task[dict[str, Any]]) -> None:
        semaphore.release()
        if not done.cancelled():
            done.exception()  # Consume errors if the client stopped waiting.

    worker.add_done_callback(release_when_done)
    return await asyncio.wait_for(asyncio.shield(worker), timeout=timeout)


def _query(path: Path, name: str, body: RasterQueryRequest) -> dict[str, Any]:
    """Keep source decoding and sampling on the bounded worker pool."""
    from clio_agent.gact.artifacts.raster_overlay import (  # noqa: PLC0415
        load_raster_overlay,
        resample_overlay,
    )
    from clio_agent.gact.artifacts.raster_query import (  # noqa: PLC0415
        RasterQueryError,
        load_raster,
        resample_raster,
    )

    grid = load_raster(path, name=name, variable=body.variable, band=body.band, select=body.select)
    result = resample_raster(grid, width=body.width, height=body.height, extent=body.extent)
    if body.overlay is None:
        return result
    variable = body.overlay.variable
    try:
        plane = load_raster_overlay(
            path, name=name, variable=variable, base=grid, select=body.select
        )
    except RasterQueryError as exc:
        # The grid itself is good: return it, and say why the overlay is not on it.
        result["overlayError"] = {"variable": variable, "code": exc.code, "message": str(exc)}
        return result
    left, top, right, bottom = result["extent"]
    result["overlay"] = {
        "variable": variable,
        "values": resample_overlay(
            grid, plane, width=body.width, height=body.height, extent=(left, top, right, bottom)
        ),
    }
    return result
