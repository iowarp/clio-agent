"""Server boot work that must never block the event loop (owner module).

Two pieces of startup work used to make a freshly started server unable to answer
``/v1/health`` (ares, 2026-09-25: uvicorn bound 17800, zero health requests served,
``clio start`` gave up after ~90 s):

* **ARC construction** (:func:`process_arc`) --
  clio-core connect-or-spawn plus a native client attach that can wait tens of
  seconds -- ran inline on the loop inside the deferred agent-construction task.
* **The first doctor collection** is cold (~2-5 s), longer than the launcher's 1 s
  health probe (:mod:`clio_agent.gact.routes.health_boot`).

:func:`start` kicks both off at startup in the real server (``app.state.server_boot``,
set by ``run_server``; in-process test apps never attach to clio-core by side
effect). :func:`process_arc_off_loop` is the single door to the ARC for async
callers: construction runs on a worker thread exactly once per app (single-flight
on the loop), and the deferred agent build or a first ``PUT /v1/providers/lm``
await the same in-flight construction instead of racing a second one. The server
process owns the clio-core attach whether or not an LM provider is configured, so
a headless host still reports ``clio_core_attach: attached``. Progress and failure
are published by the store factory as that typed row
(:mod:`clio_agent.arc.clio_core_attach`).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent import paths

if TYPE_CHECKING:
    from fastapi import FastAPI


async def reap_orphans(app: FastAPI) -> None:
    """Reap proven orphans of an earlier server and publish the census to health.

    The MCP spawn-cache prune that used to follow is maintenance, not startup (B4): it
    runs at the end of install or upgrade and in ``clio-agent doctor --gc``
    (:func:`clio_agent.tools.mcp_cache.prune_owned_mcp_cache`).
    """
    from clio_agent.gact.routes.system import _prime_orphan_scan_cache  # noqa: PLC0415

    await _prime_orphan_scan_cache(app)


async def prepare_protection(app: FastAPI, *, windows: bool) -> None:
    """Select the fence before agent startup and start the owned orphan census.

    Windows detection and the process census are independent native operations.
    Overlap them without letting agent startup precede fence selection. Core's
    existing protected-execution preparation barrier remains unchanged. Other
    platforms keep their existing order.
    """
    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.runtime.sandbox import install_sandbox  # noqa: PLC0415

    if not windows:
        app.state.sandbox = install_sandbox()
        app.state.orphan_reap_task = asyncio.create_task(
            boot_timing.timed(app, "orphans", reap_orphans(app))
        )
        return

    app.state.orphan_reap_task = asyncio.create_task(
        boot_timing.timed(app, "orphans", reap_orphans(app))
    )
    try:
        app.state.sandbox = await boot_timing.timed(
            app, "sandbox", asyncio.to_thread(install_sandbox)
        )
    except (Exception, asyncio.CancelledError):
        await stop_producers(app.state.orphan_reap_task)
        raise


def wire_egress_policy(app: FastAPI) -> None:
    """Wire the chokepoint's egress recorder and deny-mode gate to THIS app, then replay grants.

    Runs once the fence is selected, before any agent exists. Every path that later builds an
    agent (boot, a provider bind, a per-session host) and every child it fences is then
    recorded and gated; wiring this only on the boot-built agent left deny mode silently
    open whenever the agent came from a bind.
    """
    from clio_agent.gact.artifacts.ingest_edges import install_egress_recorder  # noqa: PLC0415
    from clio_agent.gact.runtime.grants import (  # noqa: PLC0415
        install_egress_gate,
        replay_persisted_root_grants,
    )

    app.state.egress_hooks = (install_egress_gate(app), install_egress_recorder(app))
    replay_persisted_root_grants(app)


def unwire_egress_policy(app: FastAPI) -> None:
    """Clear this app's egress gate/recorder at shutdown (a newer app's hooks are kept)."""
    from clio_agent.runtime.net_chokepoint import clear_egress_hooks  # noqa: PLC0415

    gate, recorder = getattr(app.state, "egress_hooks", (None, None))
    clear_egress_hooks(gate, recorder)


_MARKETPLACE_RETRY_BACKOFF_S: tuple[float, ...] = (2.0, 5.0)


def _can_adopt_marketplace_locally(plugins: Any) -> bool:
    """Whether ``plugins.ready()`` finishes purely from local disk (no remote git fetch)."""

    from clio_agent.plugins import prebuilt  # noqa: PLC0415
    from clio_agent.plugins.service import (  # noqa: PLC0415
        DEFAULT_MARKETPLACE,
        DEFAULT_MARKETPLACE_COMMIT,
        DEFAULT_MARKETPLACE_URL,
        default_marketplace_source,
    )

    store = getattr(plugins, "store", None)
    if store is None:
        return False
    source = default_marketplace_source()
    if Path(source).is_dir():
        return True
    try:
        installed = store.marketplaces().get(DEFAULT_MARKETPLACE)
    except OSError:
        installed = None
    if installed and installed.get("commit"):
        return True
    if source == DEFAULT_MARKETPLACE_URL and prebuilt.has_matching_prebuilt(
        market=DEFAULT_MARKETPLACE,
        url=DEFAULT_MARKETPLACE_URL,
        commit=DEFAULT_MARKETPLACE_COMMIT,
    ):
        return True
    return False


def start_plugin_sync(app: FastAPI) -> asyncio.Task:
    """Install or refresh the shipped default marketplace in the background.

    Does not hold ``/v1/health`` readiness: ``PluginService`` serves installed and
    built-in plugins immediately while this task syncs marketplace plugins off the event
    loop, with bounded automatic retries on transient failure and visible status on
    ``/v1/health``. When the bundled runtime ships the matching local ``bundle.zip`` (or
    the marketplace is already installed), it adopts immediately at boot instead of
    idling behind the first-chat gate. Remote fetches wait for that gate unless
    a bootstrap session needs the marketplace to admit its first message.
    """
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    plugins = app.state.plugin_service
    if hasattr(plugins, "mark_background_sync_started"):
        plugins.mark_background_sync_started()
    local_fast = _can_adopt_marketplace_locally(plugins)
    app.state.plugin_sync_local_prebuilt = local_fast
    requested = None if local_fast else asyncio.Event()
    app.state.plugin_sync_requested = requested
    ready_event = asyncio.Event()
    app.state.plugin_ready_event = ready_event

    async def _run_with_retries() -> None:
        try:
            await asyncio.to_thread(plugins.ready)
            for attempt, delay in enumerate(_MARKETPLACE_RETRY_BACKOFF_S, start=2):
                if getattr(plugins, "ready_error", None) is None:
                    break
                logger.warning(
                    "default marketplace sync failed; retrying in %.1fs (attempt %d/%d): %s",
                    delay,
                    attempt,
                    len(_MARKETPLACE_RETRY_BACKOFF_S) + 1,
                    plugins.ready_error.get("message", ""),
                )
                await asyncio.sleep(delay)
                await asyncio.to_thread(plugins.retry_ready)
            if getattr(plugins, "ready_error", None) is None:
                from clio_agent.gact import plugin_prebuild  # noqa: PLC0415

                # Release /v1/plugin-pages and start prebuilt page servers before
                # upgrade_bootstrap_sessions, which may touch session state.
                ready_event.set()
                bus = getattr(app.state, "bus", None)
                if bus is not None:
                    from clio_agent.gact.events import (  # noqa: PLC0415
                        GLOBAL_EVENT_STREAM,
                        Event,
                    )

                    bus.publish(
                        Event(
                            type="plugins.updated",
                            session_id=GLOBAL_EVENT_STREAM,
                            payload={"reason": "marketplace_ready"},
                        )
                    )
                plugin_prebuild.schedule_prebuilt_at_boot(app)

                from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
                    upgrade_bootstrap_sessions,
                )

                try:
                    await asyncio.to_thread(upgrade_bootstrap_sessions, app)
                except Exception:  # noqa: BLE001 - never swallow background upgrade errors
                    logger.exception("bootstrap_session_upgrade_failed reason=unexpected_error")
        finally:
            ready_event.set()

    async def _deferred_marketplace() -> None:
        try:
            if requested is not None:
                from clio_agent.gact import first_chat_gate  # noqa: PLC0415

                # A host can be ready while the gate still awaits other providers.
                # Cancel only our own waiters, never the shared startup tasks.
                async with asyncio.TaskGroup() as group:
                    background = group.create_task(first_chat_gate.wait_for_background_slot(app))
                    demand = group.create_task(requested.wait())
                    done, pending = await asyncio.wait(
                        (background, demand), return_when=asyncio.FIRST_COMPLETED
                    )
                    for waiter in pending:
                        waiter.cancel()
                    if background in done:
                        background.result()
            await boot_timing.timed(
                app,
                "marketplace",
                _run_with_retries(),
                lambda _: (plugins.ready_error or {}).get("reason", "ok"),
            )
        finally:
            ready_event.set()

    task = asyncio.create_task(_deferred_marketplace(), name="clio-marketplace-sync")
    app.state.plugin_sync_task = task
    return task


def start_browser_prepare(app: FastAPI) -> asyncio.Task:
    """Fetch the managed Chromium when this server starts without it, as a timed step.

    The step's outcome is ``ok`` or its typed reason (``GET /v1/health``'s boot block shows
    it running while the download runs). It is not part of readiness, and the download's
    own daemon thread never holds a stop (``gact/browser/install.py``).
    """
    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.gact.browser import install  # noqa: PLC0415

    def judge(outcome: dict[str, Any]) -> str:
        return "ok" if outcome["status"] == "ready" else str(outcome["reason"])

    task = asyncio.create_task(
        boot_timing.timed(
            app, "browser_runtime", asyncio.wrap_future(install.prepare_at_start()), judge
        ),
        name="clio-browser-prepare",
    )
    app.state.browser_prepare_task = task
    return task


def start_browser_staging_cleanup(app: FastAPI) -> asyncio.Task:
    """Remove the unfinished browser downloads that killed servers left in this home.

    Every server does it, one a script started too, and does not wait for the first chat:
    a script's server may be gone before that.
    """
    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.gact.browser import staging  # noqa: PLC0415

    async def _run() -> None:
        try:
            await boot_timing.timed(
                app, "browser_staging_cleanup", asyncio.to_thread(staging.remove_abandoned)
            )
        except OSError:
            logger.exception("browser_staging_cleanup_failed; the next start tries again")

    task = asyncio.create_task(_run(), name="clio-browser-staging-cleanup")
    app.state.browser_staging_task = task
    return task


def start_managed_packages_prepare(app: FastAPI) -> asyncio.Task | None:
    """Kick off detached managed-package preparation (Office, document stack) on first launch.

    Only runs in the real server (``app.state.server_boot``), never in in-process test apps.
    A server a script started leaves them to the first document tool call.
    If the installer already spawned the background worker or the receipt is current, this
    resolves immediately without spawning a duplicate process.
    """
    if not getattr(app.state, "server_boot", False):
        return None
    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.runtime import managed_packages_bg  # noqa: PLC0415
    from clio_agent.runtime.legacy_cache_cleanup import (  # noqa: PLC0415
        start_legacy_cache_cleanup,
    )

    start_legacy_cache_cleanup()

    def judge(outcome: dict[str, Any]) -> str:
        return "ok" if outcome["status"] == "ready" else str(outcome.get("reason", "unknown"))

    task = asyncio.create_task(
        boot_timing.timed(
            app,
            "managed_packages",
            asyncio.wrap_future(managed_packages_bg.prepare_at_start()),
            judge,
        ),
        name="clio-managed-packages-prepare",
    )
    app.state.managed_packages_prepare_task = task
    return task


_OPENAI_PRELOAD_LOCK = threading.Lock()
_OPENAI_PRELOADED = False


def ensure_openai_preloaded() -> None:
    """Materialize the ``openai`` SDK once under a single-flight lock.

    Prevents DSPy's lazy loader from racing LiteLLM / provider worker threads and
    exposing a partial ``openai`` namespace (missing ``openai.Omit``), without
    blocking ``import clio_agent.gact.app`` on first launch before uvicorn binds.
    """
    global _OPENAI_PRELOADED  # noqa: PLW0603
    if _OPENAI_PRELOADED:
        return
    with _OPENAI_PRELOAD_LOCK:
        if _OPENAI_PRELOADED:
            return
        from clio_agent.runtime.blas_threads import single_thread_pool  # noqa: PLC0415

        with single_thread_pool():  # numpy loads OpenBLAS; see blas_threads
            import numpy  # noqa: F401, PLC0415
        import openai  # noqa: F401, PLC0415

        from clio_agent._dspy_lazy_proxies import load_proxies  # noqa: PLC0415

        load_proxies()
        _OPENAI_PRELOADED = True


_LITELLM_PRELOAD_LOCK = threading.Lock()
_LITELLM_PRELOADED = False


def get_preloaded_litellm() -> Any | None:
    """Return ``litellm`` only after initialization finishes (never a partial module)."""
    mod = sys.modules.get("litellm")
    if mod is None:
        return None
    if _LITELLM_PRELOADED:
        return mod
    if _LITELLM_PRELOAD_LOCK.locked():
        return None
    spec = getattr(mod, "__spec__", None)
    if getattr(spec, "_initializing", False):
        return None
    if not callable(getattr(mod, "get_supported_openai_params", None)):
        return None
    return mod


def ensure_litellm_preloaded() -> None:
    """Import ``litellm`` once behind a lock, only when a LiteLLM provider needs it.

    Native SDK providers (``copilot``, ``claude_code``, ``codex``) never use
    ``litellm``, so deferring its ~2-8s import out of ``_construct_agent_async``
    keeps it off the boot readiness gate and lets ``install_lazy_cl100k`` run first.
    """
    global _LITELLM_PRELOADED  # noqa: PLW0603
    if _LITELLM_PRELOADED:
        return
    with _LITELLM_PRELOAD_LOCK:
        if _LITELLM_PRELOADED:
            return
        from clio_agent import conf  # noqa: PLC0415

        defer_tiktoken = conf.resolve(
            "lm.defer_tiktoken", env="CLIO_LM_DEFER_TIKTOKEN", default=True, cast=conf.as_bool
        )
        if defer_tiktoken:
            from clio_agent.lm.lazy_tiktoken import install_lazy_cl100k  # noqa: PLC0415

            install_lazy_cl100k()
        else:
            from clio_agent.lm.tiktoken_vendored import (  # noqa: PLC0415
                repair_vendored_rank_files,
            )

            repair_vendored_rank_files()
        ensure_openai_preloaded()
        import litellm  # noqa: F401, PLC0415

        if defer_tiktoken:
            from clio_agent.lm.lazy_tiktoken import disable_litellm_cost_recount  # noqa: PLC0415

            disable_litellm_cost_recount()
        _LITELLM_PRELOADED = True


_MCP_SDK_PRELOAD_LOCK = threading.Lock()
_MCP_SDK_PRELOADED = False


def ensure_mcp_sdk_preloaded(*, should_stop: Callable[[], bool] | None = None) -> bool:
    """Import ``mcp``, ``mcp.client`` submodules, and ``fastmcp`` once under a lock.

    ``mcp`` 2.x eagerly imports ``mcp.client`` and its submodules from package
    ``__init__`` files (including ``mcp.client.auth``). When two boot worker
    threads concurrently enter different ``mcp.client.*`` or ``fastmcp`` entry
    points, Python's per-module ``_ModuleLock`` raises ``_DeadlockError``.
    Serializing the first import under a normal lock completes the package
    graph once before any concurrent worker touches it.

    When ``should_stop`` is supplied (background boot preload) and returns
    ``True`` before all modules finish loading, stops at the next import
    boundary and leaves the preload flag unset so a later live caller still
    completes the remaining imports.
    """
    global _MCP_SDK_PRELOADED  # noqa: PLW0603
    if _MCP_SDK_PRELOADED:
        return True
    if should_stop is not None and should_stop():
        return False
    with _MCP_SDK_PRELOAD_LOCK:
        if _MCP_SDK_PRELOADED:
            return True
        if should_stop is not None and should_stop():
            return False
        for attempt in range(1, _MCP_SDK_IMPORT_ATTEMPTS + 1):
            try:
                if not _import_mcp_sdk(should_stop=should_stop):
                    return False
                break
            except _IMPORT_DEADLOCK as exc:
                # A thread outside this lock imported an ``mcp`` submodule first and holds
                # its module lock while it waits for the package this import is running.
                # Python breaks that cycle by failing this side; the other import then
                # completes, and importing again finds the modules it loaded.
                if should_stop is not None and should_stop():
                    return False
                if attempt == _MCP_SDK_IMPORT_ATTEMPTS:
                    raise
                logger.warning(
                    "MCP SDK import met a concurrent import reason=mcp_sdk_import_deadlock "
                    "attempt=%d; importing again: %s",
                    attempt,
                    exc,
                )
                time.sleep(0.05 * attempt)

        _MCP_SDK_PRELOADED = True
        return True


_MCP_SDK_IMPORT_ATTEMPTS = 5
#: CPython's import-lock cycle error (``importlib._bootstrap._DeadlockError``).
_IMPORT_DEADLOCK: type[BaseException] = getattr(
    sys.modules["importlib._bootstrap"], "_DeadlockError", RuntimeError
)
# Import ``mcp`` top-down before ``fastmcp`` so dependency locks complete in one
# order and early shutdown can abort before entering ``fastmcp``'s larger graph.
_MCP_SDK_MODULES: tuple[str, ...] = (
    "mcp",
    "mcp.client",
    "mcp.client._probe",
    "mcp.client.auth",
    "mcp.client.auth.oauth2",
    "mcp.client.session",
    "mcp.client.stdio",
    "fastmcp",
    "fastmcp.client.client",
)


def _import_mcp_sdk(*, should_stop: Callable[[], bool] | None = None) -> bool:
    import importlib  # noqa: PLC0415

    for module_name in _MCP_SDK_MODULES:
        if should_stop is not None and should_stop():
            return False
        importlib.import_module(module_name)
    return True


_DSPY_PRELOAD_LOCK = threading.Lock()
_DSPY_PRELOADED = False


def ensure_dspy_preloaded(*, should_stop: Callable[[], bool] | None = None) -> Any:
    """Import ``dspy`` and ``dspy.lm15`` once under a single-flight lock.

    ``dspy/__init__.py`` eagerly executes ``from dspy import lm15 as lm15``
    while holding Python's ``_ModuleLock('dspy')``. When another boot worker
    concurrently imports a submodule directly (such as
    ``from dspy.lm15 import ...`` in ``providers.codex.sse_wire`` during
    startup provider discovery), Python acquires ``_ModuleLock('dspy.lm15')``
    before importing the parent ``dspy`` package, inverting lock order and
    raising ``_DeadlockError: deadlock detected by _ModuleLock('dspy.lm15')``.
    Serializing the first import under a normal lock completes the package
    graph top-down once before any concurrent worker touches it.

    When ``should_stop`` is supplied (boot construction) and returns ``True``,
    aborts before the next import boundary and returns ``None`` so early
    shutdown does not pull ``dspy`` into memory or stall executor teardown.
    """
    global _DSPY_PRELOADED  # noqa: PLW0603
    if should_stop is not None and should_stop():
        return None
    if _DSPY_PRELOADED:
        import dspy  # noqa: PLC0415

        return dspy
    with _DSPY_PRELOAD_LOCK:
        if should_stop is not None and should_stop():
            return None
        if not _DSPY_PRELOADED:
            import dspy  # noqa: PLC0415

            if should_stop is not None and should_stop():
                return None
            import dspy.lm15  # noqa: F401, PLC0415

            _DSPY_PRELOADED = True
            return dspy
    import dspy  # noqa: PLC0415

    return dspy


def ensure_agent_sdk_preloaded(*, should_stop: Callable[[], bool] | None = None) -> Any:
    """Serialize the heavy SDK imports required to construct ``ClioAgent``.

    Always loads ``mcp``/``fastmcp`` before ``dspy`` so every agent-build entry
    point (boot construction, auto-default provider selection, session host,
    tool host, and ``PUT /v1/providers/lm``) uses one defined order and never
    races package ``_ModuleLock`` graphs.
    """
    if not ensure_mcp_sdk_preloaded(should_stop=should_stop):
        return None
    return ensure_dspy_preloaded(should_stop=should_stop)


async def await_task_runtime_ready(app: FastAPI) -> bool:
    """Wait for ``app.state.task_runtime_start``; return ``False`` if startup failed."""
    starting = getattr(app.state, "task_runtime_start", None)
    if starting is None:
        return True
    try:
        await asyncio.shield(starting)
    except asyncio.CancelledError:
        raise
    except BaseException:  # noqa: BLE001 - startup_failure is already recorded on readiness
        logger.warning("agent startup stopped before post-ready hooks because task runtime failed")
        return False
    return True


def start_mcp_sdk_preload(app: FastAPI) -> asyncio.Future[None] | None:
    """Overlap only shared SDK imports with real Windows server startup."""
    if sys.platform != "win32" or not getattr(app.state, "server_boot", False):
        return None
    from clio_agent.arc import runtime_stop as arc_runtime_stop  # noqa: PLC0415
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    def _preload() -> None:
        if arc_runtime_stop.is_runtime_shutdown_requested():
            return
        with boot_timing.step(app, "task_sdk_preload"):
            ensure_mcp_sdk_preloaded(should_stop=arc_runtime_stop.is_runtime_shutdown_requested)

    return asyncio.get_running_loop().run_in_executor(None, _preload)


def _discard_abandoned_result(fut: asyncio.Future[Any]) -> None:
    if not fut.cancelled():
        fut.exception()


async def _await_or_stop(future_or_task: asyncio.Future[Any], runtime_stop: asyncio.Event) -> bool:
    """Wait for ``future_or_task`` unless ``runtime_stop`` fires first.

    Returns ``True`` when shutdown fired (the caller must abort startup without
    launching task runtime resources), ``False`` when ``future_or_task`` finished.
    """
    from contextlib import suppress  # noqa: PLC0415

    if runtime_stop.is_set():
        if not future_or_task.done():
            future_or_task.add_done_callback(_discard_abandoned_result)
            future_or_task.cancel()
        else:
            _discard_abandoned_result(future_or_task)
        return True
    stop_waiter = asyncio.create_task(runtime_stop.wait())
    try:
        await asyncio.wait({future_or_task, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        if not stop_waiter.done():
            stop_waiter.cancel()
            with suppress(asyncio.CancelledError):
                await stop_waiter
    if runtime_stop.is_set():
        if not future_or_task.done():
            future_or_task.add_done_callback(_discard_abandoned_result)
            future_or_task.cancel()
        else:
            _discard_abandoned_result(future_or_task)
        return True
    return False


def start_task_runtime(
    app: FastAPI,
    readiness: asyncio.Future[None],
    runtime_stop: asyncio.Event,
    sdk_preload: asyncio.Future[None] | None = None,
) -> asyncio.Task[tuple[BaseException, ...]]:
    """Import and run ``task_runtime.run_lifespan`` asynchronously after ``serving``.

    Importing ``task_runtime`` inside the task rather than synchronously before
    ``lifespan`` yields lets uvicorn bind and serve ``/v1/health`` immediately.
    Any failure before ``run_lifespan`` settles ``readiness`` so waiters never
    hang forever and ``/v1/health`` + API refusals report the failure in plain
    words. If ``runtime_stop`` is set before startup completes, abort immediately
    without starting task-runtime services.
    """
    app.state.task_runtime_readiness = readiness

    async def _run() -> tuple[BaseException, ...]:
        import importlib  # noqa: PLC0415

        from clio_agent.arc import runtime_stop as arc_runtime_stop  # noqa: PLC0415
        from clio_agent.gact import boot_timing  # noqa: PLC0415

        def _shutting_down() -> bool:
            return runtime_stop.is_set() or arc_runtime_stop.is_runtime_shutdown_requested()

        def _load_task_runtime() -> Any:
            if _shutting_down():
                return None
            if sdk_preload is None and not ensure_mcp_sdk_preloaded(should_stop=_shutting_down):
                return None
            if _shutting_down():
                return None
            return importlib.import_module("clio_agent.gact.task_runtime")

        try:
            if _shutting_down():
                if not readiness.done():
                    readiness.cancel()
                return ()
            if sdk_preload is not None:
                if await _await_or_stop(sdk_preload, runtime_stop):
                    if not readiness.done():
                        readiness.cancel()
                    return ()
                sdk_preload.result()
            if _shutting_down():
                if not readiness.done():
                    readiness.cancel()
                return ()
            import_task = asyncio.create_task(
                boot_timing.timed(
                    app,
                    "task_runtime_import",
                    asyncio.to_thread(_load_task_runtime),
                ),
                name="clio-task-runtime-import",
            )
            if await _await_or_stop(import_task, runtime_stop):
                if not readiness.done():
                    readiness.cancel()
                return ()
            task_runtime = import_task.result()
            if task_runtime is None or _shutting_down():
                if not readiness.done():
                    readiness.cancel()
                return ()
            return await task_runtime.run_lifespan(app, readiness, runtime_stop)
        except asyncio.CancelledError:
            if not readiness.done():
                readiness.cancel()
            raise
        except BaseException as error:  # noqa: BLE001 - settle readiness so startup never hangs
            logger.exception("Task runtime unavailable reason=task_runtime_import_failed")
            if not readiness.done():
                readiness.set_exception(error)
                readiness.exception()
            return (error,)
        finally:
            if not readiness.done():
                unsettled = RuntimeError("Task runtime exited before reporting readiness")
                readiness.set_exception(unsettled)
                readiness.exception()

    return asyncio.create_task(_run(), name="clio-task-resources")


def start_after_ready(app: FastAPI, readiness: asyncio.Future[None]) -> asyncio.Task[None]:
    """Start background prep only after ``task_runtime_ready`` completes.

    Provider support restores start at once: a recorded provider's chat needs them.
    Chromium, Office/document-stack preparation and bundled archives also wait for
    the first chat (``first_chat_gate``), so they never compete with first-launch boot.
    """

    async def _run() -> None:
        try:
            await asyncio.shield(readiness)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return
        start_browser_staging_cleanup(app)
        from clio_agent.gact import first_chat_gate, provider_support_boot  # noqa: PLC0415

        # Restoring the support a recorded provider lost (an update replaced the
        # runtime) is what the person's first chat needs, so it is not queued
        # behind the first chat with the optional work.
        provider_support_boot.run_claimed(app)
        await first_chat_gate.wait_for_background_slot(app)
        from clio_agent.runtime import bundled_archives  # noqa: PLC0415

        app.state.bundled_archives_task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(bundled_archives.extract_all_bundled_archives),
            name="clio-bundled-archives",
        )
        start_browser_prepare(app)
        start_managed_packages_prepare(app)

    task = asyncio.create_task(_run(), name="clio-post-ready-prepare")
    app.state.post_ready_prepare_task = task
    return task


def _prepare_copilot_runtime_early() -> None:
    """Extract or stage the Copilot runtime in parallel with boot, before first chat.

    On a bundled Windows install, ``copilot-runtime.tar`` lives beside the
    runtime and extracts in <0.5 s; doing it here (rather than waiting for
    ``start_after_ready``) ensures ``select_first_ready_provider_if_unconfigured``
    sees Copilot Ready on a clean home. On an unbundled/dev clean home where the
    user is already signed in via ``gh``, stage the runtime binary now so the
    first message never 503s with ``copilot_no_runtime``.
    """
    try:
        from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415

        ensure_bundled_archive("copilot-runtime")
    except Exception:  # noqa: BLE001 - best-effort; catalog still probes honestly
        logger.debug("early copilot-runtime archive extract skipped", exc_info=True)
    try:
        from clio_agent.providers.copilot.auth import (
            signed_in as copilot_signed_in,  # noqa: PLC0415
        )
        from clio_agent.providers.copilot.runtime import staged_runtime_path  # noqa: PLC0415

        # Inspecting the staged runtime imports the entire Copilot SDK, including
        # generated RPC models. A signed-out home has nothing to stage.
        if copilot_signed_in() and staged_runtime_path() is None:
            from clio_agent.providers.dependencies import ensure_provider_support  # noqa: PLC0415

            ensure_provider_support("copilot")
    except Exception:  # noqa: BLE001 - best-effort; catalog still probes honestly
        logger.debug("early copilot-runtime support stage skipped", exc_info=True)


def start_provider_catalog(app: FastAPI) -> asyncio.Task | None:
    """Refresh provider discovery off the request path when enabled for this server."""
    if not getattr(app.state, "refresh_provider_catalog_on_startup", False):
        return None
    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.gact.providers.auto_default import (  # noqa: PLC0415
        select_first_ready_provider_if_unconfigured,
    )
    from clio_agent.providers.model_discovery.refresh import (  # noqa: PLC0415
        refresh_subscription_catalogs_at_startup,
    )

    async def _try_auto_default(_rec: dict[str, Any] | None = None) -> None:
        try:
            await boot_timing.timed(
                app, "auto_default_lm", select_first_ready_provider_if_unconfigured(app)
            )
        except Exception:  # noqa: BLE001 - never swallow background startup failures silently
            logger.exception("auto_default_lm_startup_error reason=unexpected_error")

    async def _run() -> None:
        await boot_timing.timed(
            app, "copilot_runtime_early", asyncio.to_thread(_prepare_copilot_runtime_early)
        )
        await boot_timing.timed(
            app,
            "provider_catalog_startup",
            refresh_subscription_catalogs_at_startup(on_provider_ready=_try_auto_default),
        )
        await _try_auto_default()

    task = asyncio.create_task(_run())
    app.state.provider_catalog_startup_task = task
    return task


logger = logging.getLogger(__name__)


async def stop_producers(*tasks: asyncio.Task[Any] | None) -> None:
    """Stop application input producers before task-owner settlement or failed-start exit."""
    pending = [task for task in tasks if task is not None and not task.done()]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


def report_launch_settings() -> None:
    """Log the settings whoever started this server gave it, and which a lock overrode.

    Raises:
        LaunchSettingsUnreadable: They were given and cannot be read: the server must not
            run without them.
    """
    from clio_agent.gact.attached_clients import launch_settings_view  # noqa: PLC0415
    from clio_agent.launch_settings import LAUNCH_SETTING_LOCKED  # noqa: PLC0415

    view = launch_settings_view()
    if view["set"]:
        logger.info("started with launch settings %s", ", ".join(view["set"]))
    if view["locked"]:
        logger.warning(
            "launch settings not applied reason=%s keys=%s: the operator's policy sets them",
            LAUNCH_SETTING_LOCKED,
            ",".join(view["locked"]),
        )


def mark_real_server(app: "FastAPI") -> None:
    """Mark the app ``run_server`` serves: it attaches clio-core and runs the boot doctor
    (``server_boot``), and it owns its process (``owns_process``), so only it may be
    ended by the shutdown budget. Tests that set ``server_boot`` share their process.
    It also seeds the shipped network rules CLIO has not seeded before (default_network_rules).
    """
    app.state.server_boot = True
    app.state.owns_process = True
    from clio_agent.runtime.log_sources import ensure_server_file_log  # noqa: PLC0415

    ensure_server_file_log()
    report_launch_settings()
    from clio_agent.gact.runtime.default_network_rules import (  # noqa: PLC0415
        seed_default_network_rules,
    )
    from clio_agent.gact.runtime.default_read_rules import seed_default_read_rules  # noqa: PLC0415

    seed_default_network_rules(app)  # the served product's shipped rules; test apps get none
    seed_default_read_rules(app)
    from clio_agent.gact.mcp_user_configuration import (  # noqa: PLC0415
        move_user_mcp_secrets_out,
    )

    move_user_mcp_secrets_out()  # secrets live under the read rule's blocked store


async def close_request_owners(app: "FastAPI") -> asyncio.Task[None] | None:
    """Close the owners that only serve requests, once the loop serves none any more.

    Pending MCP browser sign-ins are released before the document store closes. This
    is the first shutdown step, so it also arms the shutdown budget (shutdown_budget).
    Returns the background join task for the read-only capabilities refresher so
    lifespan teardown can overlap it with producer/Core shutdown instead of
    serializing its join ahead of them.
    """
    from clio_agent.gact import shutdown_budget  # noqa: PLC0415

    shutdown_budget.begin(app)
    from clio_agent.gact import capabilities_snapshot  # noqa: PLC0415

    # Signal stop immediately and join concurrently with producer/Core teardown so a
    # cold A2UI catalog scan cannot serialize ahead of cancelling boot producers.
    capabilities_snapshot.signal_stop(app)
    capabilities_stop_task: asyncio.Task[None] | None = None
    if getattr(app.state, "capability_inputs", None) is not None:
        capabilities_stop_task = asyncio.create_task(
            asyncio.to_thread(capabilities_snapshot.stop, app),
            name="clio-capabilities-stop",
        )
    from clio_agent.gact import shared_result  # noqa: PLC0415

    shared_result.close_all(app)  # polled-route collections (health, MCP inventory)
    from clio_agent.gact import host_semantics_boot  # noqa: PLC0415

    await host_semantics_boot.stop(app)  # HS4 grant sync, before the stores it reads close
    # Created lazily by the first session-creation request; avoid cold-importing Tier-1
    # session routes on the event loop (or contending with chat_core_mount_task's import lock)
    # during cold Quit when no executor exists.
    if getattr(app.state, "session_creation_executor", None) is not None:
        from clio_agent.gact.routes.session_creation import (  # noqa: PLC0415
            close_creation_executor,
        )

        close_creation_executor(app)
    boot_doctor = getattr(app.state, "health_boot_task", None)
    if boot_doctor is not None:
        boot_doctor.cancel()  # its probe thread ends on its own 1 s timeouts
    sign_ins = getattr(app.state, "mcp_sign_ins", None)
    if sign_ins is not None:
        await sign_ins.close()
    # Created lazily by the first document request (get_document_store); none to close otherwise.
    document_store = getattr(app.state, "document_store", None)
    if document_store is not None:
        await asyncio.to_thread(document_store.close)
    return capabilities_stop_task


_PROCESS_ARC_LOCK = threading.Lock()


def process_arc(app: "FastAPI") -> Any:
    """Return the ONE ARCMemory for this clio-agent, constructing it once on first use.

    ARC is a per-clio-agent keystone: exactly one per process (one ARC per clio-agent,
    N clio-agents per node, one clio-core per node). The gact server OWNS that single
    ARC's lifecycle so that every agent build/bind reuses the SAME instance.

    Stored on ``app.state.arc`` via ``_set_app_arc`` so a single, fail-loud path reaches
    it; rebuilt only if the app has none yet (first build). ``None`` in History mode
    (:mod:`clio_agent.arc.history_mode`): the platform cannot run clio-core.
    """
    with _PROCESS_ARC_LOCK:
        arc = getattr(getattr(app, "state", None), "arc", None)
        if arc is None:
            return _construct_process_arc(app)
        from clio_agent.gact.transcript_file import on_process_arc_bound

        on_process_arc_bound(app)
        return arc


def arc_for_first_event(app: Any, event_type: str, sid: str) -> Any:
    """The process ARC for an event emitted before any exists.

    Off the event loop it is obtained through the one construction door
    (``server_boot.process_arc``, single-flight with the boot attach). On the loop clio-core
    cannot be attached: a typed failure naming the event, never a bypass of ARC.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return process_arc(app)
    raise RuntimeError(
        f"ARC-as-source: semantic event {event_type!r} (session={sid!r}) was emitted on the "
        "event loop before clio-core is attached; emit it off the loop"
    )


def _construct_process_arc(app: "FastAPI") -> Any:
    from clio_agent.arc import history_mode  # noqa: PLC0415

    mode = history_mode.resolve()
    if mode.is_history:  # the platform has no clio-core: the loud History mode, decided once
        _record_context_mode(app, mode)
        return None
    from clio_agent.arc.memory import ARCMemory  # noqa: PLC0415
    from clio_agent.gact.store_format_boot import checked_boot_store  # noqa: PLC0415

    data_dir = str(paths.arc_data_dir())
    # A store written by CLIO 0.9.5.1 or older is refused here, typed, before any read.
    store = checked_boot_store(app, data_dir)
    arc = ARCMemory(data_dir=data_dir, cache_capacity=1000, store=store)
    from clio_agent.gact.runtime.globals import _set_app_arc  # noqa: PLC0415 - import cycle

    _set_app_arc(app, arc)
    _record_context_mode(app, mode)
    from clio_agent.gact.transcript_file import on_process_arc_bound  # noqa: PLC0415

    on_process_arc_bound(app)  # transcript.file off: reconcile + metrics seed from the atoms
    return arc


def _record_context_mode(app: "FastAPI", mode: Any) -> None:
    """Record which context mode this boot runs in (a trace-only boot event)."""
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415
    from clio_agent.gact.trace_attribution import SYSTEM_TRACE_ID  # noqa: PLC0415

    summary = (
        f"CLIO runs in History mode ({mode.reason}): context in memory only, nothing durable."
        if mode.is_history
        else "CLIO runs on clio-core."
    )
    _emit_semantic_event(
        app,
        SYSTEM_TRACE_ID,
        "context.mode",
        status="completed",
        summary=summary,
        actor={"mechanism": "harness"},
        payload=mode.as_dict(),
    )


async def _construct(app: "FastAPI") -> Any:
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    return await boot_timing.timed(app, "clio_core_and_store", asyncio.to_thread(process_arc, app))


async def process_arc_off_loop(app: "FastAPI") -> Any:
    """Return the per-process ARC, constructing it on a worker thread at most once.

    Bind routes can run in an executor's temporary event loop. Dispatch those calls
    onto the app's lifespan loop before touching shared boot tasks. The first caller
    starts the construction task; concurrent callers await
    the same task. ``asyncio.shield`` keeps a cancelled caller (a dropped request)
    from cancelling the shared construction. A failed construction is not cached,
    so the next caller retries.

    Args:
        app: The GACT FastAPI app.

    Returns:
        The ``ARCMemory`` stored on ``app.state.arc``; ``None`` in the loud History mode
        (:mod:`clio_agent.arc.history_mode`), decided once and cached like an ARC.
    """
    owner: asyncio.AbstractEventLoop | None = getattr(app.state, "mcp_app_loop", None)
    if owner is not None and owner is not asyncio.get_running_loop():
        if not owner.is_running():
            raise RuntimeError("The CLIO application event loop is not running")
        pending = asyncio.run_coroutine_threadsafe(process_arc_off_loop(app), owner)
        return await asyncio.wrap_future(pending)

    from clio_agent.gact.sandbox_setup import prepare_sandbox_before_tools  # noqa: PLC0415

    sandbox_wait = asyncio.create_task(prepare_sandbox_before_tools(app))
    task: asyncio.Task[Any] | None = getattr(app.state, "arc_boot_task", None)
    if task is not None and not task.done():
        arc_result, _ = await asyncio.gather(asyncio.shield(task), sandbox_wait)
        return arc_result
    arc = getattr(app.state, "arc", None)
    ready = getattr(app.state, "transcript_boot_ready", None)
    if arc is not None and (ready is None or ready.is_set()):
        await sandbox_wait
        return arc
    if task is None or (task.done() and (task.cancelled() or task.exception() is not None)):
        task = asyncio.get_running_loop().create_task(_construct(app))
        app.state.arc_boot_task = task
    arc_result, _ = await asyncio.gather(asyncio.shield(task), sandbox_wait)
    return arc_result


def start_openapi_warm(app: "FastAPI") -> None:
    """Build the OpenAPI schema on a thread so no ``/openapi.json`` read builds it on the loop.

    FastAPI builds the schema for its first reader inside the async route and keeps
    it. For this route table that takes seconds of loop time, during which every other
    request waits (a 5.6 s stall for all 32 flooders under a mixed flood). A read that
    arrives before this finishes builds it as before.
    """

    async def _warm() -> None:
        from clio_agent.gact import boot_timing  # noqa: PLC0415

        # Yield the GIL during the first-chat window; a reader before this still builds on demand.
        await asyncio.sleep(15.0)
        try:
            await boot_timing.timed(app, "openapi_schema", asyncio.to_thread(app.openapi))
        except Exception as exc:  # noqa: BLE001 - the first reader builds it instead
            logger.warning("openapi schema warm failed reason=openapi_warm_failed error=%r", exc)

    app.state.openapi_warm_task = asyncio.get_running_loop().create_task(_warm())


def start(app: "FastAPI") -> None:
    """Start the boot ARC construction, first doctor pass and support restore (real server).

    A construction failure is logged with its reason here and is also visible on the
    ``clio_core_attach`` row; the next :func:`process_arc_off_loop` caller retries.
    The plugin account grant sync (HS4) starts for every app.
    """
    from clio_agent.gact import host_semantics_boot  # noqa: PLC0415

    host_semantics_boot.start(app)
    if not getattr(app.state, "server_boot", False):
        return
    from clio_agent.arc import history_mode  # noqa: PLC0415

    if history_mode.resolve().is_history:
        # No clio-core: the session records stay in memory (History mode is not durable).
        logger.error("session records reason=session_records_history_mode: not durable")
    else:
        app.state.sessions.expect_store()  # reads wait for the clio-core attach below
    from clio_agent.gact import provider_support_boot  # noqa: PLC0415

    # Claim synchronously so the first provider catalog read shows support_restoring;
    # the actual install runs in start_after_ready after task_runtime_ready.
    provider_support_boot.claim_at_boot(app)
    from clio_agent.gact.routes import health_boot  # noqa: PLC0415 - routes import this module
    from clio_agent.gact.routes.system import collect_boot_health_report  # noqa: PLC0415

    health_boot.start_boot_collection(app, collect_boot_health_report)
    from clio_agent.gact import session_scratch_sweep  # noqa: PLC0415

    session_scratch_sweep.start(app)  # stale per-session scratch folders (TD56)
    if getattr(app.state, "arc", None) is not None:
        return

    async def _boot() -> None:
        try:
            await process_arc_off_loop(app)
        except Exception as exc:  # noqa: BLE001 - reported with a typed reason, retried on next use
            logger.error("arc boot construction failed reason=arc_boot_failed error=%r", exc)

    app.state.arc_boot_runner = asyncio.get_running_loop().create_task(_boot())
