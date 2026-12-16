"""Install and stop the GACT Code surface (ACP supervisor, terminals and Code API routes)."""

from __future__ import annotations

import asyncio
import logging
import threading

from fastapi import FastAPI

logger = logging.getLogger(__name__)


def install(app: FastAPI) -> None:
    """Attach the ACP supervisor, task and terminal owners, and ``/v1/code`` routes."""
    from clio_agent.gact.acp import AcpSupervisor  # noqa: PLC0415
    from clio_agent.gact.acp.interactive import CodeInteractiveOwner  # noqa: PLC0415
    from clio_agent.gact.acp.tasks import AcpTaskOwner  # noqa: PLC0415
    from clio_agent.gact.code_terminal import CodeTerminalOwner  # noqa: PLC0415
    from clio_agent.gact.routes.code_files import register_code_file_routes  # noqa: PLC0415
    from clio_agent.gact.routes.code_git import register_code_git_routes  # noqa: PLC0415
    from clio_agent.gact.routes.code_previews import register_code_preview_routes  # noqa: PLC0415
    from clio_agent.gact.routes.code_runs import register_code_run_routes  # noqa: PLC0415
    from clio_agent.gact.routes.code_sessions import register_code_session_routes  # noqa: PLC0415
    from clio_agent.gact.routes.code_terminal import register_code_terminal_routes  # noqa: PLC0415
    from clio_agent.providers.components import client_binary as _client_binary  # noqa: F401, PLC0415

    if getattr(app.state, "resource_store", None) is None:
        from clio_agent import paths  # noqa: PLC0415
        from clio_agent.gact import composer_runtime  # noqa: PLC0415

        deferred = getattr(app.state, "lazy_routes", None)
        session_store_path = (
            getattr(deferred, "_session_store_path", None)
            or paths.server_state_dir() / "sessions.json"
        )
        composer_runtime.initialize_composer_state(app, session_store_path)
    if getattr(app.state, "acp_supervisor", None) is None:
        app.state.acp_supervisor = AcpSupervisor(app)
    if getattr(app.state, "acp_tasks", None) is None:
        app.state.acp_tasks = AcpTaskOwner(app)
        try:
            app.state.acp_tasks.bind_loop(asyncio.get_running_loop())
        except RuntimeError:
            pass
    if getattr(app.state, "code_terminals", None) is None:
        app.state.code_terminals = CodeTerminalOwner()
    if getattr(app.state, "code_interactive", None) is None:
        app.state.code_interactive = CodeInteractiveOwner(app)
    register_code_session_routes(app)
    register_code_run_routes(app)
    register_code_git_routes(app)
    register_code_file_routes(app)
    register_code_terminal_routes(app)
    register_code_preview_routes(app)


def start(app: FastAPI) -> None:
    """Bind the ACP task owner to the server loop and reconcile dead-process asks."""
    acp_tasks = getattr(app.state, "acp_tasks", None)
    if acp_tasks is not None:
        acp_tasks.bind_loop(asyncio.get_running_loop())
    ready = getattr(app.state, "transcript_boot_ready", None)
    if getattr(app.state, "server_boot", False):
        from clio_agent.gact import server_boot  # noqa: PLC0415
        from clio_agent.gact.routes.code_sessions import warm_code_read_caches  # noqa: PLC0415

        loop = asyncio.get_running_loop()
        if ready is not None:
            app.state.code_restart_task = loop.create_task(_reconcile_when_ready(app, ready))

        async def _warm_after_listen() -> None:
            await server_boot.wait_until_listening(app)
            try:
                await warm_code_read_caches(app)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "code read cache warmup failed reason=code_cache_warmup_failed error=%r",
                    exc,
                )

        app.state.code_warmup_task = loop.create_task(_warm_after_listen())


async def _reconcile_when_ready(app: FastAPI, ready: threading.Event) -> None:
    from clio_agent.gact.acp.interactive import reconcile_stale_leases  # noqa: PLC0415
    from clio_agent.gact.acp.locks import run_lock  # noqa: PLC0415
    from clio_agent.gact.acp.permission_relay import reconcile_interrupted_asks  # noqa: PLC0415
    from clio_agent.gact.acp.turn_ledger import CHECKPOINT_ERRORS  # noqa: PLC0415
    from clio_agent.gact.code_git.threads import PENDING, recover  # noqa: PLC0415
    from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415
    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    while not ready.is_set():
        await asyncio.sleep(0.5)
    for session in await join_off_loop(
        app.state.sessions.select, PageQuery(kinds=frozenset({"code"}))
    ):
        if session.metadata.get(PENDING):
            try:
                with run_lock(app.state.acp_supervisor.lock_dir, session.id):
                    await join_off_loop(recover, app, app.state.sessions.get(session.id))
            except CHECKPOINT_ERRORS as exc:
                logger.error("code_rewind_recovery session=%s reason=%s", session.id, exc)
    try:
        cleared_leases = await asyncio.to_thread(reconcile_stale_leases, app)
    except OSError as exc:
        logger.error("Code restart reason=code_interactive_reconcile_failed error=%r", exc)
        cleared_leases = 0
    if cleared_leases:
        logger.warning("Code restart cleared %d stale interactive terminal leases", cleared_leases)
    try:
        resolved = await asyncio.to_thread(reconcile_interrupted_asks, app)
    except OSError as exc:
        # The open asks stay recorded, so the next start retries them.
        logger.error("Code restart reason=code_ask_reconcile_failed error=%r", exc)
        return
    if resolved:
        logger.warning("Code restart resolved %d interrupted permission asks", resolved)


async def stop(app: FastAPI) -> None:
    """Shut down the app's terminals, ACP tasks and ACP supervisor if installed."""
    from clio_agent.gact.routes.code_sessions import stop_code_read_caches  # noqa: PLC0415

    for attr in ("code_restart_task", "code_warmup_task"):
        task = getattr(app.state, attr, None)
        if task is not None and not task.done():
            task.cancel()
    stop_code_read_caches(app)
    interactive = getattr(app.state, "code_interactive", None)
    if interactive is not None:
        await interactive.shutdown()
    terminals = getattr(app.state, "code_terminals", None)
    if terminals is not None:
        await terminals.shutdown()
    acp_tasks = getattr(app.state, "acp_tasks", None)
    if acp_tasks is not None:
        await acp_tasks.shutdown()
    acp = getattr(app.state, "acp_supervisor", None)
    if acp is not None:
        await acp.shutdown()


__all__ = ["install", "start", "stop"]
