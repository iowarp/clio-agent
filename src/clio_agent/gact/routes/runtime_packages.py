"""HTTP routes for ``/v1/runtime/packages``."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Query, status
from fastapi.responses import JSONResponse

from clio_agent.gact import shared_result
from clio_agent.runtime.runtime_packages.models import (
    EcosystemId,
    InstallPackageRequest,
)
from clio_agent.runtime.runtime_packages.service import (
    PackageImpactConfirmationRequired,
    PackageNotFoundError,
    RuntimePackagesService,
)

_VALID_ECOSYSTEMS: frozenset[str] = frozenset({"python", "npm", "browser"})


def _parse_ecosystem(raw: str) -> EcosystemId:
    if raw not in _VALID_ECOSYSTEMS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported ecosystem {raw!r}; expected one of: python, npm, browser",
        )
    return raw  # type: ignore[return-value]


def register_runtime_packages_routes(app: FastAPI) -> None:
    """Attach the runtime-packages service and register ``/v1/runtime/packages`` routes."""
    service = RuntimePackagesService(
        app.state.infrastructure_store,
        app.state.infrastructure_runtime.events,
        on_state_change=lambda: shared_result.invalidate(app, "health_report"),
    )
    app.state.runtime_packages_service = service

    def svc() -> RuntimePackagesService:
        return app.state.runtime_packages_service

    @app.get("/v1/runtime/packages")
    async def list_runtime_packages() -> dict[str, object]:
        """List managed Python, npm, and browser packages from live disk state."""
        snapshot = await svc().list_packages()
        return snapshot.model_dump(mode="json")

    @app.get("/v1/runtime/packages/history")
    async def runtime_packages_history(
        limit: int = Query(default=50, ge=1, le=200),
        before: str | None = Query(default=None),
    ) -> dict[str, object]:
        """Return newest-first package install/uninstall/restore/update history."""
        page = svc().history(limit=limit, before=before)
        return page.model_dump(mode="json")

    @app.post("/v1/runtime/packages", status_code=status.HTTP_202_ACCEPTED)
    async def install_runtime_package(body: InstallPackageRequest) -> dict[str, object]:
        """Start an asynchronous package install operation."""
        try:
            op = await svc().start_install(body.ecosystem, body.name, body.version)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        return op.model_dump(mode="json")

    @app.post(
        "/v1/runtime/packages/{ecosystem}/repair",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def repair_runtime_ecosystem(ecosystem: str) -> dict[str, object]:
        """Rebuild a managed runtime ecosystem with all defaults plus active additions."""
        eco = _parse_ecosystem(ecosystem)
        op = await svc().start_repair(eco)
        return op.model_dump(mode="json")

    @app.post(
        "/v1/runtime/packages/{ecosystem}/{name:path}/restore",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def restore_runtime_package(ecosystem: str, name: str) -> dict[str, object]:
        """Reinstall a pinned default runtime package."""
        eco = _parse_ecosystem(ecosystem)
        try:
            op = await svc().start_restore(eco, name)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        except PackageNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return op.model_dump(mode="json")

    @app.delete(
        "/v1/runtime/packages/{ecosystem}/{name:path}",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def uninstall_runtime_package(
        ecosystem: str,
        name: str,
        confirm: bool = Query(default=False),
    ) -> JSONResponse:
        """Start an asynchronous package uninstall operation (409 when impact confirmation needed)."""
        eco = _parse_ecosystem(ecosystem)
        try:
            op = await svc().start_uninstall(eco, name, confirm=confirm)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        except PackageNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except PackageImpactConfirmationRequired as exc:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content=exc.detail.model_dump(mode="json"),
            )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=op.model_dump(mode="json"),
        )


__all__ = ["register_runtime_packages_routes"]
