"""Standalone CLIO Organization Telemetry Console service.

Run inside an organization's network to receive OTLP/HTTP 1.3 signals from the
organization's OTel Collector (or directly from enrolled CLIO clients) and serve
the Organization Console UI without booting a local agent runtime.

Example::

    clio-console --host 0.0.0.0 --port 18400 \
        --storage-dir /var/lib/clio-console \
        --ingest-token "$CLIO_INGEST_TOKEN" \
        --retention-days 90
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from clio_dashboard.console_api import register_console_api
from clio_dashboard.mount import mount_dashboard


def create_console_app(
    *,
    bind_address: str = "127.0.0.1:18400",
    storage_dir: str | None = None,
    ingest_token: str | None = None,
    retention_days: int = 90,
) -> FastAPI:
    """Build the standalone FastAPI application for the CLIO Organization Console."""
    os.environ["CLIO_HUB_ENABLED"] = "true"
    os.environ["CLIO_HUB_RETENTION_DAYS"] = str(retention_days)
    if storage_dir:
        resolved = str(Path(storage_dir).resolve())
        Path(resolved).mkdir(parents=True, exist_ok=True)
        os.environ["CLIO_AGENT_HOME"] = resolved
        os.environ["CLIO_RUNTIME_STATE_DIR"] = str(Path(resolved) / "state")
        Path(resolved, "state").mkdir(parents=True, exist_ok=True)

    app = FastAPI(
        title="CLIO Organization Console",
        description="Standalone OTLP/HTTP telemetry receiver and organization dashboard for CLIO.",
        docs_url="/v1/docs",
        openapi_url="/v1/openapi.json",
    )

    # Register Hub OTLP/HTTP ingest (/v1/otel/v1/*) and rollup (/v1/org/*) routes.
    from clio_agent.hub.routes import register_hub_routes  # noqa: PLC0415

    register_hub_routes(app)
    register_console_api(
        app,
        bind_address=bind_address,
        storage_dir=storage_dir or os.environ.get("CLIO_AGENT_HOME", ""),
        retention_days=retention_days,
        ingest_token=ingest_token or "",
    )

    @app.get("/v1/health")
    async def get_console_health() -> dict[str, str]:
        return {
            "status": "ok",
            "readiness": "ready",
            "mode": "organization_console",
        }

    @app.get("/", include_in_schema=False)
    async def redirect_root() -> RedirectResponse:
        return RedirectResponse(url="/dashboard/", status_code=307)

    mount_dashboard(app)
    return app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-console",
        description="Run the standalone CLIO Organization Telemetry Console.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("CLIO_CONSOLE_HOST", "127.0.0.1"),
        help="Bind host address (env: CLIO_CONSOLE_HOST, default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CLIO_CONSOLE_PORT", "18400")),
        help="Bind TCP port (env: CLIO_CONSOLE_PORT, default: 18400)",
    )
    parser.add_argument(
        "--storage-dir",
        default=os.environ.get("CLIO_CONSOLE_STORAGE_DIR", ""),
        help="Directory for Hub SQLite store, Parquet archives, and budgets (env: CLIO_CONSOLE_STORAGE_DIR)",
    )
    parser.add_argument(
        "--ingest-token",
        default=os.environ.get("CLIO_CONSOLE_INGEST_TOKEN", ""),
        help="Optional Bearer / X-CLIO-Ingest-Token secret required on /v1/otel/v1/* (env: CLIO_CONSOLE_INGEST_TOKEN)",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=int(os.environ.get("CLIO_CONSOLE_RETENTION_DAYS", "90")),
        help="Operational rollup retention window in days (env: CLIO_CONSOLE_RETENTION_DAYS, default: 90)",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    bind_address = f"{args.host}:{args.port}"
    app = create_console_app(
        bind_address=bind_address,
        storage_dir=args.storage_dir or None,
        ingest_token=args.ingest_token or None,
        retention_days=args.retention_days,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
