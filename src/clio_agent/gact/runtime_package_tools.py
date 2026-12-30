"""Native agent tool for persistently installing or uninstalling CLIO runtime packages."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from clio_agent.runtime.runtime_packages.models import Actor, EcosystemId
from clio_agent.runtime.runtime_packages.service import (
    PackageImpactConfirmationRequired,
    PackageNotFoundError,
    RuntimePackagesService,
)


def _session_title(app: Any, session_id: str) -> str | None:
    if app is None or not session_id:
        return None
    store = getattr(app.state, "session_store", None)
    if store is None:
        return None
    try:
        session = store.get(session_id)
    except Exception:
        return None
    title = getattr(session, "title", None) if session is not None else None
    return str(title).strip() if title else None


def _run_on_app_loop(app: Any, coro: Any) -> Any:
    loop = getattr(getattr(app, "state", None), "mcp_app_loop", None)
    if loop is not None and loop.is_running():
        return asyncio.run_coroutine_threadsafe(coro, loop).result()
    return asyncio.run(coro)


def build_manage_runtime_package_tool() -> Any:
    """Build the native tool that installs or uninstalls packages in CLIO's runtime."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool

    def manage_runtime_package(
        action: Literal["install", "uninstall"],
        ecosystem: EcosystemId,
        name: str,
        version: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Install or uninstall a lasting package in CLIO's managed runtime.

        Use this tool when a Python package, npm package, or bundled Chromium browser
        is needed across turns or scripts in CLIO's own runtime. Additions are saved in
        a persistent overlay so they survive document-runtime repairs and resyncs, and
        every change is recorded in CLIO's package history with this session and turn.
        For one-off throwaway Python dependencies, prefer ``uv run --no-project --with``.

        Args:
            action: ``"install"`` or ``"uninstall"``.
            ecosystem: ``"python"``, ``"npm"``, or ``"browser"``.
            name: Plain PEP 508 Python package name, npm package name, or ``"chromium"``.
                URLs, filesystem paths, and extras are rejected.
            version: Optional version specifier for ``install`` (e.g. ``"==1.16.0"`` or
                ``"^2.1.3"``). Omit for the latest compatible release or for Chromium.
            confirm: Required (``true``) to uninstall a default package or one required by
                other installed packages.
        """
        from clio_agent.gact import context as _ctx  # noqa: PLC0415

        if action not in {"install", "uninstall"}:
            return {
                "ok": False,
                "status": "failed",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": "action must be 'install' or 'uninstall'",
            }
        if ecosystem not in {"python", "npm", "browser"}:
            return {
                "ok": False,
                "status": "failed",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": "ecosystem must be 'python', 'npm', or 'browser'",
            }

        app = _ctx.active_app()
        session_id = _ctx.active_session_id() or None
        turn_id = _ctx.active_turn_id() or None
        if app is not None:
            from clio_agent.gact.lazy_routes import ensure_group_mounted  # noqa: PLC0415

            ensure_group_mounted(app, "session_extras")  # its routes own the service
        service: RuntimePackagesService | None = (
            getattr(app.state, "runtime_packages_service", None) if app is not None else None
        )
        if service is None:
            return {
                "ok": False,
                "status": "failed",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": "Runtime packages service is not available in this server instance",
            }

        actor = Actor(
            kind="agent",
            session_id=session_id,
            turn_id=turn_id,
            session_title=_session_title(app, session_id or ""),
        )

        try:
            if action == "install":
                op = _run_on_app_loop(
                    app,
                    service.start_install(
                        ecosystem,
                        name,
                        version,
                        actor=actor,
                        wait=True,
                    ),
                )
            else:
                op = _run_on_app_loop(
                    app,
                    service.start_uninstall(
                        ecosystem,
                        name,
                        confirm=confirm,
                        actor=actor,
                        wait=True,
                    ),
                )
        except ValueError as exc:
            return {
                "ok": False,
                "status": "failed",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": str(exc),
            }
        except PackageNotFoundError as exc:
            return {
                "ok": False,
                "status": "failed",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": str(exc),
            }
        except PackageImpactConfirmationRequired as exc:
            return {
                "ok": False,
                "status": "confirmation_required",
                "action": action,
                "ecosystem": ecosystem,
                "name": name,
                "error": exc.detail.impact,
                "impact": exc.detail.impact,
                "required_by": exc.detail.required_by,
                "hint": "Call again with confirm=true only if removing this package is intended.",
            }

        succeeded = op.state == "succeeded"
        pkg, _ = service._find_package_sync(ecosystem, name)
        return {
            "ok": succeeded,
            "status": op.state,
            "action": action,
            "ecosystem": ecosystem,
            "name": pkg.name if pkg else name,
            "version": pkg.version if pkg and pkg.state == "installed" else None,
            "location": pkg.location if pkg else None,
            "operation_id": op.id,
            "error": op.error,
        }

    return native_tool(
        manage_runtime_package,
        name="manage_runtime_package",
        domain="workspace",
        title="Manage runtime package",
        desc=manage_runtime_package.__doc__,
        args={
            "action": {
                "type": "string",
                "enum": ["install", "uninstall"],
                "description": "Whether to install or uninstall the package.",
            },
            "ecosystem": {
                "type": "string",
                "enum": ["python", "npm", "browser"],
                "description": "Target runtime ecosystem.",
            },
            "name": {
                "type": "string",
                "description": "Plain PEP 508 Python name, npm package name, or 'chromium'.",
            },
            "version": {
                "type": "string",
                "description": "Optional version specifier for install (e.g. '==1.16.0' or '^2.1.3').",
            },
            "confirm": {
                "type": "boolean",
                "description": "Set true to confirm removing a default or depended-on package.",
            },
        },
        presentation="runtime_package_change",
        outside=True,
    )
