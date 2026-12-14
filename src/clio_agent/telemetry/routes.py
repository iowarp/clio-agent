"""FastAPI routes for local Plane B operational telemetry (``/v1/telemetry/*``)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI

from clio_agent.telemetry.exporter import get_telemetry_service


def register_telemetry_routes(app: FastAPI) -> None:
    """Mount personal ``This CLIO`` telemetry rollup and spool control routes."""

    @app.get("/v1/telemetry/summary")
    async def get_telemetry_summary(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        rollout_ring: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        svc = get_telemetry_service()
        summary = svc.local_store.query_summary(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
            rollout_ring=rollout_ring,
            provider_id=provider_id,
            model_id=model_id,
        )
        return summary.model_dump(mode="json")

    @app.get("/v1/telemetry/timeseries")
    async def get_telemetry_timeseries(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
    ) -> dict[str, Any]:
        svc = get_telemetry_service()
        points = svc.local_store.query_timeseries(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
        )
        return {
            "scope": "local",
            "points": [p.model_dump(mode="json") for p in points],
        }

    @app.get("/v1/telemetry/models")
    async def get_telemetry_models(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        provider_id: str | None = None,
    ) -> dict[str, Any]:
        svc = get_telemetry_service()
        rows = svc.local_store.query_models(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
            provider_id=provider_id,
        )
        return {
            "scope": "local",
            "rows": [r.model_dump(mode="json") for r in rows],
        }

    @app.get("/v1/telemetry/capabilities")
    async def get_telemetry_capabilities(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        capability_kind: str | None = None,
    ) -> dict[str, Any]:
        svc = get_telemetry_service()
        rows = svc.local_store.query_capabilities(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
            capability_kind=capability_kind,
        )
        return {
            "scope": "local",
            "rows": [r.model_dump(mode="json") for r in rows],
        }

    @app.get("/v1/telemetry/failures")
    async def get_telemetry_failures(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        svc = get_telemetry_service()
        rows = svc.local_store.query_failures(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
            error_code=error_code,
        )
        return {
            "scope": "local",
            "rows": [r.model_dump(mode="json") for r in rows],
        }

    @app.get("/v1/telemetry/status")
    async def get_telemetry_status() -> dict[str, Any]:
        return await asyncio.to_thread(get_telemetry_service().runtime_status)

    @app.post("/v1/telemetry/spool/flush")
    async def post_telemetry_spool_flush() -> dict[str, Any]:
        return await asyncio.to_thread(get_telemetry_service().flush_now)
