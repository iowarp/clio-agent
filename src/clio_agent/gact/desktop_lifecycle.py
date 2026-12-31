"""Owner-facing lifecycle seams for the GACT server process.

Split out of ``gact/app.py`` (file-size ratchet, #775/#774) -- this module
owns the small handful of steps that only matter because an owning process
(the desktop supervisor, or ``clio_agent.serve`` for a server it spawned)
rather than a bare terminal is driving uvicorn's lifetime:

* :func:`serve_foreground` -- the non-reload branch of ``run_server``. It
  stamps ``app.state.uvicorn_server`` so the authenticated lifecycle routes
  can set ``should_exit`` for a cross-platform graceful stop (raising
  SIGINT from a request callback is unreliable on Windows).
* :func:`request_managed_shutdown` -- what the authenticated
  ``POST /v1/desktop/shutdown`` and ``POST /v1/server/shutdown`` routes
  (``gact/routes/lifecycle.py``) call once the caller's bearer token has
  been verified. It only SIGNALS shutdown
  (latches the runtime against late reacquisition, wakes blocked provider
  discovery, and schedules uvicorn's exit) -- it never releases the shared
  clio-core runtime itself. Releasing from the request/response cycle risked
  releasing it while an in-flight turn could still reacquire it.
* :func:`release_runtime_after_drain` -- the ONE deterministic place the shared
  clio-core runtime is released from the gact lifespan, right after the turn
  drain has settled and before any later executor join can block on a
  provider/tool worker. ``atexit`` (``arc/storage.py``) remains a crash/legacy
  backstop, not the primary cleanup path for a normally stopped server.
* :func:`reset_for_boot` / :func:`wake_for_shutdown` -- thin wrappers around
  the runtime shutdown latch and the LM Studio discovery shutdown flag so the
  app lifespan does not import ``arc.storage`` / ``providers.lmstudio_discovery``
  directly at these call sites.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from types import FrameType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import uvicorn
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

_SHUTDOWN_SIGNAL_DELAY_SECONDS = 0.05
_MANAGED_SHUTDOWN_POLL_SECONDS = 0.005

# uvicorn's Server.shutdown() waits (up to this budget) for in-flight HTTP
# connections to close BEFORE running the ASGI lifespan shutdown -- and the
# desktop WebView holds open SSE streams (/v1/events, /v1/sessions/{sid}/events)
# that never close on their own unless signalled. The desktop supervisor's
# GRACEFUL_SHUTDOWN_STALL is 3s (gact-tui/desktop/src-tauri/src/supervisor_shutdown.rs):
# spending 3s here burned the entire stall budget before lifespan shutdown even
# started, causing Desktop to TerminateProcess Python mid-lifespan and fall back
# to hard-killing clio-core on last-client quit. request_managed_shutdown() now
# closes active SSE feeds immediately so uvicorn finishes connection drain in
# milliseconds; keeping this cap at 1s ensures even a lingering non-SSE request
# leaves ~2s inside the 3s stall window for lifespan teardown, clio-core release,
# and clean process exit.
_DESKTOP_GRACEFUL_TIMEOUT_S = 1  # uvicorn types this as int | None


@dataclass(frozen=True)
class ShutdownRequestOutcome:
    """How :func:`request_managed_shutdown` expects this process to exit.

    Reported back over HTTP so the owner's own logs corroborate
    which path the server took, without it having to infer that from timing.
    """

    exit_path: Literal["should_exit", "sigint"]


def _request_server_exit(server: "uvicorn.Server | None") -> None:
    """Ask the owning uvicorn server to unwind, with a signal fallback.

    Takes the ALREADY-RESOLVED server (resolved once by the caller at signal
    time), not ``app.state``, so the callback can never re-read
    ``uvicorn_server`` as something different from what
    :func:`request_managed_shutdown` already decided and reported back over
    HTTP as ``exit_path``.
    """

    if server is not None:
        signal_exit = getattr(server, "signal_exit", None)
        if callable(signal_exit):
            signal_exit()
        else:
            server.should_exit = True
        return
    logger.warning(
        "managed shutdown could not set uvicorn should_exit "
        "(reason=uvicorn_server_unavailable); falling back to SIGINT"
    )
    signal.raise_signal(signal.SIGINT)


#: Who asked this server to shut down: the desktop supervisor, or
#: ``clio_agent.serve`` stopping a server it spawned.
ShutdownOwner = Literal["desktop", "serve"]


def request_managed_shutdown(app: "FastAPI", owner: ShutdownOwner) -> ShutdownRequestOutcome:
    """Signal an owner-requested shutdown; never release the shared runtime.

    Called by the authenticated ``POST /v1/desktop/shutdown`` (desktop) or
    ``POST /v1/server/shutdown`` (``clio_agent.serve``) route once the caller's
    bearer token is verified. Latch the
    runtime against late reacquisition (synchronous, so it closes the race
    immediately), wake any blocked LM Studio discovery retry so it cannot add
    its window to Desktop Quit, cancel pending pooled MCP handshakes, then
    ask uvicorn to exit after this response
    has had a chance to flush.

    This function does NOT call ``release_runtime_client``. Doing so from the
    request/response cycle was tried and reverted: an active turn could
    immediately reacquire (respawn) the runtime it had just released. The
    single release now happens later, in the app lifespan, once the turn
    drain has made that reacquisition impossible (see
    :func:`release_runtime_after_drain`).

    Args:
        app: The FastAPI app instance driving this owner-managed process.
        owner: Who requested the shutdown (kept on ``app.state`` for the
            lifespan's final exit and its log lines).

    Returns:
        The exit path this process is expected to take, for the route's
        response body.
    """
    from clio_agent.arc import storage  # noqa: PLC0415
    from clio_agent.gact import capabilities_snapshot  # noqa: PLC0415
    from clio_agent.gact.external_agents.coder_windows import (  # noqa: PLC0415
        request_probe_shutdown,
    )
    from clio_agent.providers.handshake import request_handshake_shutdown  # noqa: PLC0415
    from clio_agent.providers.lmstudio_discovery import (  # noqa: PLC0415
        request_discovery_shutdown,
    )

    app.state.managed_shutdown_owner = owner
    # Wake requests already parked inside LazyRoutesMiddleware so they return
    # the existing 503 server_shutting_down envelope immediately instead of
    # waiting for uvicorn's graceful-shutdown task cancellation (HTTP 500).
    deferred_routes = getattr(app.state, "deferred_routes", None)
    if deferred_routes is not None:
        deferred_routes.signal_shutdown()
    # This synchronous flag write closes late-reacquisition races immediately;
    # the potentially slower last-client daemon stop stays off the event loop
    # (it happens later, in release_runtime_after_drain).
    storage.prepare_runtime_shutdown()
    request_discovery_shutdown()
    cancelled_handshakes = request_handshake_shutdown()
    # Unblock /v1/capabilities waiters and stop future read-only refresh passes immediately.
    capabilities_snapshot.signal_stop(app)
    # Let cold MCP launches and read-only external-agent probes unwind alongside
    # the request and turn drain. The task owner still joins them before releasing Core.
    external = getattr(app.state, "external_tasks", None)
    if external is not None:
        external.stop_handshakes()
    external_agents = getattr(app.state, "external_agents", None)
    if external_agents is not None:
        external_agents.stop_availability_checks()
    cancelled_probes = request_probe_shutdown()
    # Cancel read-only boot/discovery/scheduler producers immediately so they do not
    # start fresh work or contend on imports during the request drain; lifespan
    # teardown still joins them before exiting.
    cancelled_discovery = 0
    for attr in (
        "scheduler_task",
        "post_ready_task",
        "provider_catalog_startup_task",
        "provider_catalog_reprobe_task",
        "health_boot_task",
        "browser_prepare_task",
        "managed_packages_prepare_task",
        "bundled_archives_task",
        "plugin_prebuild_deferred_task",
        "openapi_warm_task",
    ):
        bg_task = getattr(app.state, attr, None)
        if bg_task is not None and not bg_task.done() and bg_task.cancel():
            cancelled_discovery += 1

    # Close active SSE feeds immediately so uvicorn's pre-lifespan connection
    # wait finishes in milliseconds instead of burning the desktop supervisor's
    # 3s GRACEFUL_SHUTDOWN_STALL before lifespan teardown even starts.
    closed_streams = 0
    bus = getattr(app.state, "bus", None)
    close_bus = getattr(bus, "close", None)
    if callable(close_bus):
        closed_streams += int(close_bus() or 0)
    infra_runtime = getattr(app.state, "infrastructure_runtime", None)
    infra_events = getattr(infra_runtime, "events", None)
    close_infra = getattr(infra_events, "close_all", None)
    if callable(close_infra):
        closed_streams += int(close_infra() or 0)

    # Resolve the server ONCE, here, and hand that same object to the scheduled
    # callback -- rather than letting it re-read ``app.state.uvicorn_server``
    # later -- so the ``exit_path`` reported back over HTTP always matches
    # what the callback actually does.
    server = getattr(app.state, "uvicorn_server", None)
    exit_path: Literal["should_exit", "sigint"] = "should_exit" if server is not None else "sigint"
    logger.info(
        "managed.shutdown_requested owner=%s exit_path=%s closed_sse_streams=%d "
        "cancelled_handshakes=%d cancelled_probes=%d cancelled_discovery_tasks=%d",
        owner,
        exit_path,
        closed_streams,
        cancelled_handshakes,
        cancelled_probes,
        cancelled_discovery,
    )
    loop = asyncio.get_running_loop()
    if server is not None:
        # Uvicorn drains the request before entering lifespan shutdown. Let its
        # next tick see the signal rather than waiting through another tick.
        loop.call_soon(_request_server_exit, server)
    else:
        loop.call_later(_SHUTDOWN_SIGNAL_DELAY_SECONDS, _request_server_exit, server)
    return ShutdownRequestOutcome(exit_path=exit_path)


def _build_managed_uvicorn_server(config: "uvicorn.Config") -> "uvicorn.Server":
    """Build a ``uvicorn.Server`` that wakes and drains without blind 100 ms sleeps.

    Stock ``uvicorn.Server`` polls ``should_exit`` on a 100 ms sleep in
    ``main_loop()``, sleeps unconditionally for 100 ms in ``shutdown()`` even
    when no connections remain, and polls active connections/tasks in 100 ms
    ticks. On Windows timer granularity that adds ~170-225 ms of idle wait
    before ASGI lifespan shutdown even begins. This subclass preserves uvicorn's
    0.1 s tick cadence, graceful connection/task drain, and
    ``timeout_graceful_shutdown`` deadline while waking immediately when exit
    is signalled and polling active drains at 5 ms.
    """
    import uvicorn

    class _ManagedUvicornServer(uvicorn.Server):
        def __init__(self, cfg: uvicorn.Config) -> None:
            super().__init__(cfg)
            self._exit_event: asyncio.Event | None = None
            self._exit_loop: asyncio.AbstractEventLoop | None = None

        def signal_exit(self) -> None:
            self.should_exit = True
            self._wake_exit_waiter()

        def _wake_exit_waiter(self) -> None:
            event = self._exit_event
            loop = self._exit_loop
            if event is None or loop is None or loop.is_closed():
                return
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                event.set()
            else:
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    return

        def handle_exit(self, sig: int, frame: FrameType | None) -> None:
            super().handle_exit(sig, frame)
            if self.should_exit:
                self._wake_exit_waiter()

        async def main_loop(self) -> None:
            counter = 0
            should_exit = await self.on_tick(counter)
            self._exit_loop = asyncio.get_running_loop()
            self._exit_event = asyncio.Event()
            if self.should_exit:
                self._exit_event.set()
            while not should_exit:
                counter = (counter + 1) % 864000
                try:
                    await asyncio.wait_for(self._exit_event.wait(), timeout=0.1)
                except TimeoutError:
                    pass
                should_exit = await self.on_tick(counter)

        async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
            uvicorn_logger = logging.getLogger("uvicorn.error")
            uvicorn_logger.info("Shutting down")

            for srv in self.servers:
                srv.close()
            for sock in sockets or []:
                sock.close()

            for connection in list(self.server_state.connections):
                connection.shutdown()
            await asyncio.sleep(0)

            try:
                await asyncio.wait_for(
                    self._wait_tasks_to_complete(),
                    timeout=self.config.timeout_graceful_shutdown,
                )
            except TimeoutError:
                uvicorn_logger.error(
                    "Cancel %s running task(s), timeout graceful shutdown exceeded",
                    len(self.server_state.tasks),
                )
                for task in self.server_state.tasks:
                    task.cancel(msg="Task cancelled, timeout graceful shutdown exceeded")

            if not self.force_exit:
                await self.lifespan.shutdown()

        async def _wait_tasks_to_complete(self) -> None:
            uvicorn_logger = logging.getLogger("uvicorn.error")
            if self.server_state.connections and not self.force_exit:
                uvicorn_logger.info("Waiting for connections to close. (CTRL+C to force quit)")
                while self.server_state.connections and not self.force_exit:
                    await asyncio.sleep(_MANAGED_SHUTDOWN_POLL_SECONDS)

            if self.server_state.tasks and not self.force_exit:
                uvicorn_logger.info(
                    "Waiting for background tasks to complete. (CTRL+C to force quit)"
                )
                while self.server_state.tasks and not self.force_exit:
                    await asyncio.sleep(_MANAGED_SHUTDOWN_POLL_SECONDS)

            for srv in self.servers:
                await srv.wait_closed()

    return _ManagedUvicornServer(config)


def serve_foreground(app: "FastAPI", *, host: str, port: int) -> None:
    """Run ``app`` in the foreground via uvicorn until it is told to stop.

    Keeps the concrete server reachable by the authenticated desktop
    lifecycle route. Raising SIGINT from a request callback is unreliable on
    Windows: the HTTP response succeeds, but uvicorn can continue serving
    until the desktop's fallback kills Python and thereby skips shared-
    runtime cleanup. Setting ``should_exit`` is uvicorn's direct,
    cross-platform graceful-stop contract, so ``app.state.uvicorn_server``
    must be stamped before ``server.run()`` blocks.

    Also bounds the graceful-connection wait uvicorn's ``Server.shutdown()``
    runs BEFORE the ASGI lifespan shutdown to :data:`_DESKTOP_GRACEFUL_TIMEOUT_S`
    -- left at uvicorn's default of "wait forever", the desktop WebView's
    always-open SSE stream would keep that wait from ever ending, so the
    lifespan teardown (turn drain, ``release_runtime_after_drain``, atexit)
    would never run before the desktop supervisor force-kills the process.

    Args:
        app: The built GACT FastAPI app to serve.
        host: Bind host.
        port: Bind port.
    """
    import uvicorn

    from clio_agent.gact.auth import refuse_open_bind, serving_bearer_token  # noqa: PLC0415
    from clio_agent.runtime import windows_accept_guard  # noqa: PLC0415

    refuse_open_bind(host)
    app.state.bearer_token = app.state.bearer_token or serving_bearer_token()
    # A Windows client that aborts mid-accept must not close the listener
    # (python/cpython#93821).
    guard = windows_accept_guard.install()
    log = logger.warning if guard == "unsupported" else logger.info
    log("gact_accept_guard outcome=%s", guard)
    server = _build_managed_uvicorn_server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            timeout_graceful_shutdown=_DESKTOP_GRACEFUL_TIMEOUT_S,
        )
    )
    app.state.uvicorn_server = server
    app.state.served_port = port
    from clio_agent.gact.server_credentials import (  # noqa: PLC0415
        prune_stale_server_credentials,
        publish_server_credentials,
        remove_server_credentials,
    )

    # Records of hard-killed servers never ran their cleanup; each removal is
    # logged with its typed reason.
    prune_stale_server_credentials()
    # The Desktop attaches to an already-running server with this record's
    # token (#1478); without it the Desktop reports it cannot authenticate.
    try:
        publish_server_credentials(port, app.state.bearer_token)
    except OSError as exc:
        logger.warning("gact_credential_record_unpublished port=%s error=%r", port, exc)
    try:
        server.run()
    finally:
        remove_server_credentials(port)


def _app_owns_runtime_client(app: "FastAPI") -> bool:
    """Return whether this app's ARC is backed by the shared clio-core runtime."""

    arc = getattr(getattr(app, "state", None), "arc", None)
    store = getattr(arc, "_store", None)
    if store is None:
        return False
    from clio_agent.arc.storage import ClioCoreStore  # noqa: PLC0415

    return isinstance(store, ClioCoreStore)


@dataclass(frozen=True)
class RuntimeReleasePreparation:
    """Outcome of Core-still-up shutdown preparation before stopping clio-core."""

    owns_runtime: bool
    errors: tuple[BaseException, ...] = ()


async def prepare_runtime_release_after_drain(app: "FastAPI") -> RuntimeReleasePreparation:
    """Wait for boot attach and flush Core-dependent stores before stopping Core.

    Returns whether this app owns a CTE-backed runtime client that must be
    released via :func:`stop_owned_runtime_client`, together with any real
    flush/close errors (including an unflushed session store) so callers never
    silently declare a partial flush clean while still stopping an owned daemon.
    """
    errors: list[BaseException] = []
    # A stop that lands while the boot clio-core attach is still running (it runs on a
    # worker thread and cannot be cancelled) must not read "not owned": the attach may
    # already have registered this process as a client. Let it finish -- it waits only
    # while the daemon progresses, and the shutdown latch refuses any attach that has
    # not registered yet -- so a registered client is always released here.
    boot: asyncio.Task[object] | None = getattr(app.state, "arc_boot_task", None)
    if boot is not None and not boot.done():
        logger.info("runtime.release_after_drain waiting=boot_attach")
        await asyncio.wait({boot})
    from clio_agent.gact.recall_index import close_recall_index  # noqa: PLC0415

    # Recall digest maintenance stops while its store is up (dirty sessions keep markers).
    try:
        await asyncio.to_thread(close_recall_index, app)
    except asyncio.CancelledError:
        raise
    except BaseException as exc:
        logger.exception("runtime.release_after_drain reason=recall_index_close_failed")
        errors.append(exc)

    if not _app_owns_runtime_client(app):
        logger.info("runtime.release_after_drain outcome=not_owned")
        return RuntimeReleasePreparation(owns_runtime=False, errors=tuple(errors))

    # Session writes made on the loop land before clio-core is released (bounded).
    sessions = getattr(app.state, "sessions", None)
    if sessions is not None:
        try:
            flushed = await asyncio.to_thread(sessions.flush, 30.0)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            logger.exception("runtime.release_after_drain reason=session_records_flush_failed")
            errors.append(exc)
        else:
            if not flushed:
                logger.error("runtime.release_after_drain reason=session_records_unflushed")
                errors.append(
                    RuntimeError("Session records did not flush before clio-core release")
                )
    return RuntimeReleasePreparation(owns_runtime=True, errors=tuple(errors))


async def stop_owned_runtime_client(app: "FastAPI") -> Literal["released", "not_owned"]:
    """Stop this app's owned clio-core client after Core-dependent flushes finished."""
    if not _app_owns_runtime_client(app):
        logger.info("runtime.release_after_drain outcome=not_owned")
        return "not_owned"

    from clio_agent.arc import runtime_stop  # noqa: PLC0415
    from clio_agent.arc.storage import release_runtime_client  # noqa: PLC0415
    from clio_agent.gact import shutdown_budget  # noqa: PLC0415

    # The daemon stop fits inside the shutdown budget, so a slow daemon is stopped by
    # its owner instead of outliving a process the budget watchdog ended.
    ceiling_s = shutdown_budget.daemon_stop_ceiling(app)
    if ceiling_s is None:
        release_outcome = await asyncio.to_thread(release_runtime_client)
    else:
        release_outcome = await asyncio.to_thread(release_runtime_client, ceiling_s=ceiling_s)
    if (
        not isinstance(release_outcome, runtime_stop.ReleaseRuntimeOutcome)
        or not release_outcome.confirmed
    ):
        stop_outcome = (
            release_outcome.stop_outcome
            if isinstance(release_outcome, runtime_stop.ReleaseRuntimeOutcome)
            else None
        )
        owner = getattr(app.state, "managed_shutdown_owner", None)
        reason = (
            stop_outcome.reason
            if stop_outcome is not None and stop_outcome.reason is not None
            else runtime_stop.DAEMON_KILL_FAILED
        )
        error_detail = (
            stop_outcome.error
            if stop_outcome is not None and stop_outcome.error is not None
            else f"unexpected release_runtime_client return: {type(release_outcome).__name__}"
            if not isinstance(release_outcome, runtime_stop.ReleaseRuntimeOutcome)
            else None
        )
        logger.error(
            "runtime.release_after_drain outcome=stop_failed owner=%s path=%s pid=%s "
            "reason=%s error=%s",
            owner,
            stop_outcome.path if stop_outcome is not None else None,
            stop_outcome.daemon_pid if stop_outcome is not None else None,
            reason,
            error_detail,
        )
        detail = (
            f" (path={stop_outcome.path} pid={stop_outcome.daemon_pid} error={error_detail})"
            if stop_outcome is not None
            else f" ({error_detail})"
            if error_detail
            else ""
        )
        raise runtime_stop.DaemonStopError(
            f"Failed to confirm clio-core daemon exit during runtime release{detail}",
            stop_outcome=stop_outcome,
        )
    logger.info(
        "runtime.release_after_drain outcome=released release_status=%s owner=%s",
        release_outcome.status,
        getattr(app.state, "managed_shutdown_owner", None),
    )
    return "released"


async def release_runtime_after_drain(
    app: "FastAPI",
) -> Literal["released", "not_owned"]:
    """Release the shared clio-core runtime once the app turn drain has settled.

    Desktop Quit must release the shared runtime before any later executor join can
    block on a provider/tool worker. The turn drain the caller runs beforehand is the
    safety boundary: cooperative cancellation has been signalled and every asyncio
    turn task has settled or been hard-cancelled, so application work can no longer
    reacquire the runtime. Releasing from the HTTP route itself was too early (an
    active turn could immediately spawn clio-core again); releasing at the very end
    was too late (a stuck executor join let the desktop supervisor kill Python first,
    skipping this cleanup and leaking clio-core).

    A normal ``clio stop`` sends SIGTERM rather than calling the desktop-only
    shutdown route. Gating this release on an owner-requested shutdown left
    that ordinary path's clio-core daemon and client marker behind. The lifespan
    has the same safe boundary for both paths: requests have stopped and the turn
    drain immediately before this call has settled all work that could reacquire
    ARC.

    Ownership is app-specific, not merely process-global. Test processes and
    embedders can host multiple FastAPI apps while another owner has attached the
    process to clio-core. An app with no CTE-backed ARC must not deregister that
    unrelated client and stop its daemon. A real desktop or CLI agent publishes
    its CTE-backed ARC on ``app.state.arc``, so both production shutdown paths
    still release deterministically here.

    Args:
        app: The FastAPI app completing its lifespan shutdown.

    Returns:
        ``"released"`` after the idempotent runtime-client release has run, or
        ``"not_owned"`` when this app never acquired a CTE-backed ARC.
    """
    prep = await prepare_runtime_release_after_drain(app)
    outcome: Literal["released", "not_owned"] = "not_owned"
    stop_error: BaseException | None = None
    if prep.owns_runtime:
        try:
            outcome = await stop_owned_runtime_client(app)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            stop_error = exc
    errors = list(prep.errors)
    if stop_error is not None:
        errors.append(stop_error)
    if errors:
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup("Runtime release failed", errors)
    return outcome


async def join_draining_preflights_for_shutdown(app: "FastAPI") -> BaseException | None:
    """Join detached native preflight drains, returning any termination failure."""
    from clio_agent.arc import clio_core_native_preflight  # noqa: PLC0415

    try:
        await asyncio.to_thread(clio_core_native_preflight.join_draining_preflights)
    except clio_core_native_preflight.PreflightTerminationError as exc:
        logger.error(
            "managed.shutdown_drain_failed owner=%s reason=%s error=%s",
            getattr(app.state, "managed_shutdown_owner", None),
            exc.degradation_reason,
            exc,
        )
        return exc
    except BaseExceptionGroup as exc:
        logger.error(
            "managed.shutdown_drain_failed owner=%s reason=%s error=%s",
            getattr(app.state, "managed_shutdown_owner", None),
            clio_core_native_preflight.CLIO_CORE_NATIVE_PREFLIGHT_KILL_FAILED,
            exc,
        )
        return exc
    return None


async def finalize_desktop_shutdown(
    app: "FastAPI",
    agent: object,
    *,
    children_closed: bool = False,
    preflight_error: BaseException | None = None,
    cleanup_errors: Sequence[BaseException] = (),
) -> None:
    """Reap owned children, unregister the loop, and finish desktop exit."""

    from clio_agent.arc import loop_guard
    from clio_agent.lm.session_clients import close_session_model_clients
    from clio_agent.runtime.process_tree import shutdown_child_processes

    errors: list[BaseException] = []
    cancellations: list[asyncio.CancelledError] = []

    def _record(item: BaseException | None) -> None:
        if item is None:
            return
        if isinstance(item, asyncio.CancelledError):
            cancellations.append(item)
        else:
            errors.append(item)

    for err in cleanup_errors:
        _record(err)
    _record(preflight_error)

    if not children_closed:
        leg_results = await asyncio.gather(
            asyncio.to_thread(close_session_model_clients, app),
            asyncio.to_thread(shutdown_child_processes, agent),
            join_draining_preflights_for_shutdown(app),
            return_exceptions=True,
        )
        for leg_result in leg_results:
            if isinstance(leg_result, BaseException):
                _record(leg_result)

    loop_guard.unregister_server_loop(app.state.mcp_app_loop)
    result = terminate_process_after_cleanup(app, exit_code=1 if errors else 0)
    if result == "not_managed":
        if len(errors) == 1:
            raise errors[0]
        if len(errors) > 1:
            raise BaseExceptionGroup("Shutdown cleanup failed", errors)
        if cancellations:
            raise cancellations[0]


def terminate_process_after_cleanup(
    app: "FastAPI", *, exit_code: int = 0
) -> Literal["not_managed"]:
    """Exit an owner-stopped server after its explicit cleanup has completed.

    ``asyncio.run`` waits for default-executor workers during normal interpreter
    shutdown. A provider call already abandoned by the turn drain can therefore
    keep the hidden desktop process resident past the native supervisor's
    3-second ``GRACEFUL_SHUTDOWN_STALL`` escalation (or ``clio stop``'s 30-second
    force-kill), even though the runtime and child processes are gone.
    The desktop lifespan explicitly closes every owned resource before calling
    this seam, so bypass the redundant executor/atexit wait at that point only.

    The same holds for a server ``clio_agent.serve`` stops through its
    shutdown route: its owner waits for the process to exit. A server stopped
    any other way keeps normal interpreter shutdown semantics.
    """
    owner = getattr(app.state, "managed_shutdown_owner", None)
    if owner is None:
        return "not_managed"

    served_port = getattr(app.state, "served_port", None)
    if isinstance(served_port, int):
        from clio_agent.gact.server_credentials import remove_server_credentials  # noqa: PLC0415

        try:
            remove_server_credentials(served_port)
        except OSError as exc:
            logger.warning(
                "gact_credential_record_remove_failed port=%s error=%r", served_port, exc
            )
    if exit_code == 0:
        logger.info("managed.shutdown_complete owner=%s outcome=exit", owner)
    else:
        logger.error(
            "managed.shutdown_complete owner=%s outcome=exit_error exit_code=%s",
            owner,
            exit_code,
        )
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (AttributeError, OSError):
            pass
    os._exit(exit_code)


def reset_for_boot() -> None:
    """Clear any prior runtime-shutdown latch + LM Studio discovery shutdown flag.

    Runs at lifespan boot. Both flags are process-global rather than
    lifespan-scoped, so without this reset a second ``build_app``/lifespan
    boot inside the SAME interpreter (a desktop relaunch that reuses the
    process, or a test harness building a second app) could never reacquire
    the shared clio-core runtime again after the first Quit latched it.
    """
    from clio_agent.arc.storage import reset_runtime_shutdown  # noqa: PLC0415
    from clio_agent.gact.external_agents.coder_windows import (  # noqa: PLC0415
        reset_probe_shutdown,
    )
    from clio_agent.providers.handshake import reset_handshake_shutdown  # noqa: PLC0415
    from clio_agent.providers.lmstudio_discovery import reset_discovery_shutdown  # noqa: PLC0415

    reset_runtime_shutdown()
    reset_discovery_shutdown()
    reset_handshake_shutdown()
    reset_probe_shutdown()


def wake_for_shutdown() -> None:
    """Wake LM Studio provider discovery so it cannot stall shutdown on retries.

    Agent construction runs on an executor thread. Cancelling its asyncio task
    does not stop that thread, and Python waits for executor workers at process
    exit. Waking provider discovery before cancelling the task ensures a missing
    LM Studio instance cannot add its entire retry window to Desktop Quit.
    """
    from clio_agent.gact.external_agents.coder_windows import (  # noqa: PLC0415
        request_probe_shutdown,
    )
    from clio_agent.providers.handshake import request_handshake_shutdown  # noqa: PLC0415
    from clio_agent.providers.lmstudio_discovery import request_discovery_shutdown  # noqa: PLC0415

    request_discovery_shutdown()
    request_handshake_shutdown()
    request_probe_shutdown()
