"""FastAPI/Starlette mount helper for the CLIO telemetry dashboard SPA.

Designed with zero imports from ``clio_agent`` so the package stays
self-contained and movable across repository restructurings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import FileResponse

from clio_dashboard.console_api import register_console_api

DASHBOARD_MOUNT_PATH = "/dashboard"
DASHBOARD_ROUTE_NAME = "clio_dashboard"


def dashboard_dist_dir() -> Path:
    """Return the path to the packaged built dashboard assets."""
    return Path(__file__).resolve().parent / "dist"


class DashboardSPAStaticFiles(StaticFiles):
    """Static file handler with SPA fallback to ``index.html``."""

    async def get_response(self, path: str, scope: Any) -> Any:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                normalized = path.replace("\\", "/")
                # Do not swallow missing hashed asset files as HTML.
                if not normalized.startswith("assets/"):
                    return FileResponse(Path(str(self.directory)) / "index.html")
            raise


def mount_dashboard(
    app: FastAPI,
    *,
    dist_dir: Path | str | None = None,
    mount_path: str = DASHBOARD_MOUNT_PATH,
) -> bool:
    """Mount the built telemetry dashboard at ``mount_path`` if assets exist.

    Returns ``True`` when the dashboard bundle was found and mounted.
    """
    resolved = Path(dist_dir) if dist_dir is not None else dashboard_dist_dir()
    if not (resolved / "index.html").is_file():
        return False

    clean_path = "/" + mount_path.strip("/")

    @app.get(clean_path, include_in_schema=False)
    async def _redirect_dashboard_root(request: Request) -> RedirectResponse:
        target = f"{clean_path}/"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(url=target, status_code=307)

    register_console_api(app)
    app.mount(
        clean_path,
        DashboardSPAStaticFiles(directory=str(resolved), html=True),
        name=DASHBOARD_ROUTE_NAME,
    )
    return True
