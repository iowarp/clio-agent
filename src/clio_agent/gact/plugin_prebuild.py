"""Build a page plugin's MCP server environments ahead of its first open, so it is fast.

A plugin's stdio server is otherwise provisioned (``uv sync``, a ``uvx`` warm-up, a
``clio-kit --prepare``) the first time a page or a turn starts it, which makes the first
open of a plugin's page wait for the whole build. This module runs the same provisioning
step (:func:`clio_agent.tools.mcp_prepare.provision`) in the background, with
``UV_COMPILE_BYTECODE=1`` so the server's first import does not compile either, for every
trusted installed plugin that declares a navigation page and has not been built in this
process. It runs after an install, an update or a trust decision
(:func:`clio_agent.gact.plugin_authoring.installed_changed`) and once when the agent is
ready or the app first lists its pages, whichever comes first (:func:`schedule_once`),
which covers the default marketplace and a version that changed while CLIO was closed.
Starting at agent readiness means a page opened right after a restart finds its server
already starting. The provisioning marker lets an unchanged
environment be skipped at once, and lets the first start find it cached.

Only page plugins are built: a page is opened by the person with nothing in front of the
build, and a marketplace holds many plugins whose servers a turn may never start, so
those still build on first use. Nothing here can fail an install: every error is logged
and the server's first start builds as it would have. An untrusted plugin is not built
(building runs its build backend), and ``tools.mcp.install_prebuild`` turns the step off.

A built environment still leaves the server's start to the first open: a Python server
imports its libraries (seconds), and the first run of freshly installed files is slower
still while the system scans them. So once a page plugin builds cleanly its page is
prestarted (:func:`prestart`): its context is created, its servers are started as a new
session's are, and its fleet is held for ``tools.mcp.page_prestart_s`` (30 min; ``0``
turns prestarting off), so a first open in that time finds the server running.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from clio_agent.errors import ClioError

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
#: ``(marketplace, plugin, root, version)`` of every plugin a build was started for here.
_STARTED: set[tuple[str, str, str, str]] = set()
#: Whether :func:`schedule_once` has run in this process.
_LISTED = False


def enabled() -> bool:
    """``tools.mcp.install_prebuild`` (true): build environments when a plugin is installed."""

    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "tools.mcp.install_prebuild",
        env="CLIO_MCP_INSTALL_PREBUILD",
        default=True,
        cast=conf.as_bool,
    )


def _plugin_specs(app: Any, record: Any) -> dict[str, Any]:
    """``{server name: MCPServerSpec}`` of ``record``'s own stdio servers, expanded."""

    from clio_agent.gact.agents.resolution import supplied_server_values  # noqa: PLC0415
    from clio_agent.plugins.server_rows import server_row  # noqa: PLC0415
    from clio_agent.plugins.servers import server_declarations  # noqa: PLC0415
    from clio_agent.tools.mcp_config import specs_from_mapping  # noqa: PLC0415

    rows = {
        name: server_row(record, name, spec)
        for name, spec in record.mcp_servers.items()
        if isinstance(spec, Mapping) and spec.get("type") != "clio-connection"
    }
    if not rows:
        return {}
    supplied = supplied_server_values(app, rows, workspace_root=None)
    grouped = server_declarations(rows, supplied)
    return {
        name: spec
        for group in grouped.values()
        for name, spec in specs_from_mapping(group, source=f"plugin:{record.id}").items()
        if spec.usable and spec.transport == "stdio"
    }


def prebuild(app: Any, record: Any) -> dict[str, str]:
    """Provision ``record``'s stdio servers now; return ``{server: outcome or error}``."""

    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    outcomes: dict[str, str] = {}
    try:
        specs = _plugin_specs(app, record)
    except Exception as exc:  # noqa: BLE001 - forwards: the skipped outcome returned
        logger.warning("plugin prebuild skipped plugin=%s error=%r", record.id, exc)
        return {"*": f"skipped: {exc}"}
    for name, spec in specs.items():
        compiled = replace(spec, env={"UV_COMPILE_BYTECODE": "1", **dict(spec.env)})
        try:
            outcomes[name] = mcp_prepare.provision(name, compiled)
        except Exception as exc:  # noqa: BLE001 - forwards: the failed outcome returned
            outcomes[name] = f"failed: {exc}"
            logger.warning(
                "plugin prebuild failed plugin=%s server=%s error=%r", record.id, name, exc
            )
    if outcomes:
        logger.info("plugin prebuild plugin=%s outcomes=%s", record.id, outcomes)
    return outcomes


def prestart_s() -> float:
    """``tools.mcp.page_prestart_s`` (1800): how long a prestarted page keeps its servers."""

    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "tools.mcp.page_prestart_s",
        env="CLIO_MCP_PAGE_PRESTART_S",
        default=1800.0,
        cast=conf.as_float,
    )


def _stopping(app: Any) -> bool:
    """Return True once download teardown or managed shutdown has been latched."""

    from clio_agent.runtime import own_downloads  # noqa: PLC0415

    return own_downloads.is_stopping() or (
        getattr(getattr(app, "state", None), "managed_shutdown_owner", None) is not None
    )


def prestart(app: Any, record: Any) -> str | None:
    """Start ``record``'s page servers now and hold them; return the page's context id.

    ``None`` when prestarting is off, the app has no running loop yet, or the plugin
    declares no page. The page's context is the one its first open would create.
    """

    if _stopping(app):
        return None
    seconds = prestart_s()
    loop = getattr(getattr(app, "state", None), "mcp_app_loop", None)
    if seconds <= 0 or not isinstance(loop, asyncio.AbstractEventLoop) or not _has_page(record):
        return None
    from clio_agent.gact import (  # noqa: PLC0415
        plugin_page_fleet,
        server_boot,
        session_warmup,
        tool_host,
    )
    from clio_agent.gact.plugin_pages import plugin_pages  # noqa: PLC0415

    page = str(record.host["navigation"]["id"])
    server = str(record.host["navigation"].get("server") or "")
    if server and plugin_page_fleet.has_live_server_fleet(app, server):
        logger.info(
            "plugin_page_prestart_skipped_live_fleet plugin=%s page=%s server=%s",
            record.id,
            page,
            server,
        )
        return None

    async def _prepare_context_and_host() -> str | None:
        if _stopping(app):
            return None
        await server_boot.await_task_runtime_ready(app)
        if _stopping(app):
            return None
        ctx = await plugin_pages(app).context(
            str(record.id), page, create=True, warmup_trigger="page_prestart"
        )
        if _stopping(app):
            return None
        # Ensure the model-less tool host exists so prestart spawns the page's MCP
        # server immediately in the background instead of deferring behind LM discovery.
        await tool_host.ensure_tool_host(app)
        return ctx

    context = asyncio.run_coroutine_threadsafe(_prepare_context_and_host(), loop).result(
        timeout=120
    )
    if context is None or _stopping(app):
        return None
    # A context made now already started with page_prestart; one that existed starts now.
    session_warmup.start_session_warmup(app, context, trigger="page_prestart")
    session_warmup.hold_session_fleet(app, context, seconds=seconds)
    logger.info("plugin page prestarted plugin=%s page=%s context=%s", record.id, page, context)
    return context


def _built(outcomes: Mapping[str, str]) -> bool:
    return not any(str(outcome).startswith(("failed", "skipped")) for outcome in outcomes.values())


def _has_page(record: Any) -> bool:
    """Whether ``record`` declares a navigation page in its ``ai.iowarp.clio`` extension."""

    host = getattr(record, "host", None) or {}
    return isinstance(host, Mapping) and bool(host.get("navigation"))


def _pending(app: Any, *, prebuilt_only: bool = False) -> list[Any]:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.tools.prebuilt_plugin_envs import has_prebuilt_or_cached_env  # noqa: PLC0415

    store = plugin_service(app).store
    pending = []
    with _LOCK:
        for record in store.installed_records():
            key = (
                str(record.marketplace),
                str(record.id),
                str(record.root),
                str(getattr(record, "version", "")),
            )
            if key in _STARTED or not record.mcp_servers or not _has_page(record):
                continue
            if not store.trusted(record):
                continue
            if prebuilt_only:
                try:
                    specs = _plugin_specs(app, record)
                except Exception:  # noqa: BLE001 - fall back to normal deferred schedule
                    continue
                if not specs or not all(
                    has_prebuilt_or_cached_env(spec) for spec in specs.values()
                ):
                    continue
            _STARTED.add(key)
            pending.append(record)
    return pending


def schedule_prebuilt_at_boot(app: Any) -> threading.Thread | None:
    """Adopt & prestart trusted page plugins whose env is already prebuilt or cached.

    Runs immediately after local marketplace adoption at boot (no ``uv sync`` CPU or
    network work, so it never competes with first chat), leaving any unbuilt page plugin
    behind :func:`schedule_once` / ``first_chat_gate``. A script's server starts none.
    """

    from clio_agent.launch_settings import started_by_script  # noqa: PLC0415

    if _stopping(app) or started_by_script():
        return None
    try:
        if not enabled():
            return None
    except (ClioError, OSError, RuntimeError, ValueError) as exc:
        logger.warning("plugin prebuilt boot schedule skipped error=%r", exc)
        return None

    def run() -> None:
        if _stopping(app):
            return
        try:
            records = _pending(app, prebuilt_only=True)
        except (ClioError, OSError, RuntimeError, ValueError) as exc:
            logger.warning("plugin prebuilt boot not started error=%r", exc)
            return
        for record in records:
            if _stopping(app):
                return
            if not _built(prebuild(app, record)):
                continue
            if _stopping(app):
                return
            try:
                prestart(app, record)
            except (ClioError, OSError, RuntimeError, ValueError) as exc:
                logger.warning("plugin page prestart failed plugin=%s error=%r", record.id, exc)

    thread = threading.Thread(target=run, name="clio-plugin-prebuild-boot", daemon=True)
    thread.start()
    return thread


def schedule_once(app: Any) -> threading.Thread | None:
    """:func:`schedule` the first time it is called in this process; never raises.

    On a real server boot (``app.state.server_boot``), defers behind
    :mod:`clio_agent.gact.first_chat_gate` so plugin ``uv sync`` prebuilds and
    page prestarts never compete with or block the first chat reply.
    """

    global _LISTED  # noqa: PLW0603 - one process-wide flag
    if _stopping(app):
        return None
    with _LOCK:
        if _LISTED:
            return None
        _LISTED = True
    if (
        getattr(app.state, "server_boot", False)
        and getattr(app.state, "first_chat_gate_released", None) is None
    ):
        loop = getattr(app.state, "mcp_app_loop", None)
        if loop is not None and loop.is_running():

            async def _deferred() -> None:
                from clio_agent.gact import first_chat_gate  # noqa: PLC0415

                await first_chat_gate.wait_for_background_slot(app)
                if _stopping(app):
                    return
                schedule(app)

            def _spawn() -> None:
                app.state.plugin_prebuild_deferred_task = loop.create_task(
                    _deferred(), name="clio-plugin-prebuild-deferred"
                )

            loop.call_soon_threadsafe(_spawn)
            return None
    return schedule(app)


def schedule(app: Any) -> threading.Thread | None:
    """Start building every trusted installed page plugin not built yet; never raises."""

    if _stopping(app):
        return None
    try:
        if not enabled():
            return None
    except (ClioError, OSError, RuntimeError, ValueError) as exc:  # never fails an install
        logger.warning("plugin prebuild not scheduled error=%r", exc)
        return None

    def run() -> None:
        if _stopping(app):
            return
        try:
            records = _pending(app)
        except (ClioError, OSError, RuntimeError, ValueError) as exc:  # never fails an install
            logger.warning("plugin prebuild not started error=%r", exc)
            return
        for record in records:
            if _stopping(app):
                return
            if not _built(prebuild(app, record)):
                continue
            if _stopping(app):
                return
            try:
                prestart(app, record)
            except (ClioError, OSError, RuntimeError, ValueError) as exc:  # first open starts it
                logger.warning("plugin page prestart failed plugin=%s error=%r", record.id, exc)

    thread = threading.Thread(target=run, name="clio-plugin-prebuild", daemon=True)
    thread.start()
    return thread


def forget() -> None:
    """Forget which plugins were built (tests)."""

    global _LISTED  # noqa: PLW0603 - one process-wide flag
    with _LOCK:
        _STARTED.clear()
        _LISTED = False
