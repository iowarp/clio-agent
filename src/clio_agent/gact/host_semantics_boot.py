"""Wire host semantics (HS1 to HS5) into the GACT app.

:func:`install` adds the plugin tab routes (HS3) when their group mounts. :func:`start`
and :func:`stop` run with the server's lifespan, install server-owned A2UI surfaces (HS1),
keep plugin account grant files current (HS4) and move open sessions onto an updated
plugin (HS3). Nothing here names a particular
plugin or server; see ``docs/design/host-semantics-contract.md``.
"""

from __future__ import annotations

import asyncio
from typing import Any


def install(app: Any) -> None:
    """Install the plugin tab, page and resource routes."""

    from clio_agent.gact.routes.activity import register_activity_routes  # noqa: PLC0415
    from clio_agent.gact.routes.compute import register_compute_routes  # noqa: PLC0415
    from clio_agent.gact.routes.host_theme import register_host_theme_routes  # noqa: PLC0415
    from clio_agent.gact.routes.plugin_pages import register_plugin_page_routes  # noqa: PLC0415
    from clio_agent.gact.routes.plugin_tabs import register_plugin_tab_routes  # noqa: PLC0415
    from clio_agent.gact.routes.relays import register_relay_routes  # noqa: PLC0415
    from clio_agent.gact.routes.server_resources import (  # noqa: PLC0415
        register_server_resource_routes,
    )
    from clio_agent.gact.routes.shown_files import register_shown_file_routes  # noqa: PLC0415

    register_activity_routes(app)
    register_compute_routes(app)
    register_host_theme_routes(app)
    register_plugin_tab_routes(app)
    register_shown_file_routes(app)
    register_plugin_page_routes(app)
    register_relay_routes(app)
    register_server_resource_routes(app)


def start(app: Any) -> asyncio.Task[None]:
    """Start server surfaces (HS1), the grant-file sync (HS4) and plugin update follow (HS3)."""

    from clio_agent.auth.engine import get_auth_engine  # noqa: PLC0415
    from clio_agent.gact import plugin_update_follow  # noqa: PLC0415
    from clio_agent.gact.server_surfaces import install_server_surfaces  # noqa: PLC0415
    from clio_agent.runtime.clear_secrets import retire_old_places  # noqa: PLC0415

    retire_old_places()
    install_server_surfaces(app)
    plugin_update_follow.start(app)
    engine = get_auth_engine(app)
    return engine.grant_observer.start()


def _owned_executors(app: Any) -> list[tuple[Any, asyncio.AbstractEventLoop | None]]:
    """Return ``(async_executor, loop)`` pairs owned by ``app`` without touching peers."""

    agent = getattr(getattr(app, "state", None), "agent", None)
    if agent is None:
        return []
    raw: list[Any] = []
    default_exec = getattr(agent, "tool_executor", None)
    if default_exec is not None:
        raw.append(default_exec)
    ws_map = getattr(agent, "_workspace_tool_executors", None)
    if isinstance(ws_map, dict):
        ws_lock = getattr(agent, "_workspace_lock", None)
        if ws_lock is not None:
            with ws_lock:
                raw.extend(ws_map.values())
        else:
            raw.extend(ws_map.values())
    seen: set[int] = set()
    owned: list[tuple[Any, asyncio.AbstractEventLoop | None]] = []
    for entry in raw:
        async_exec = getattr(entry, "_async_executor", entry)
        if async_exec is None or id(async_exec) in seen:
            continue
        seen.add(id(async_exec))
        loop = getattr(entry, "_loop", None)
        owned.append((async_exec, loop if isinstance(loop, asyncio.AbstractEventLoop) else None))
    return owned


async def _quiesce_owned_executors(app: Any) -> None:
    """Stop background MCP watches on executors owned by ``app`` before teardown."""

    running = asyncio.get_running_loop()
    for async_exec, exec_loop in _owned_executors(app):
        if getattr(async_exec, "_closed", False):
            continue
        quiesce = getattr(async_exec, "quiesce_watches", None)
        if not callable(quiesce):
            continue
        if exec_loop is None or exec_loop is running:
            await quiesce()
        elif exec_loop.is_running():
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(quiesce(), exec_loop))


async def stop(app: Any) -> None:
    """Stop host-semantics watchers, grant sync, and plugin update follow on shutdown."""

    resources = getattr(app.state, "server_resources", None)
    if resources is not None:
        resources.shutdown()
    tabs = getattr(app.state, "plugin_tabs", None)
    if tabs is not None:
        tabs.shutdown()
    await _quiesce_owned_executors(app)
    tasks = [
        task
        for task in (
            getattr(app.state, "account_grants_task", None),
            getattr(app.state, "plugin_update_follow_task", None),
        )
        if task is not None and not task.done()
    ]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


__all__ = ["install", "start", "stop"]
