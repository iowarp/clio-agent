"""Wire host semantics (HS1 to HS5) into the GACT app.

:func:`install` runs when plugin routes mount: server-owned A2UI surfaces (HS1) and the plugin
tab routes (HS3). :func:`start` and :func:`stop` run with the server's lifespan, keep
plugin account grant files current (HS4) and move open sessions onto an updated
plugin (HS3). Nothing here names a particular
plugin or server; see ``docs/design/host-semantics-contract.md``.
"""

from __future__ import annotations

import asyncio
from typing import Any


def install_code(app: Any) -> None:
    """Install Code routes idempotently whether the lifespan or a deferred route arrives first."""
    if not getattr(app.state, "code_routes_installed", False):
        from clio_agent.gact import code_boot  # noqa: PLC0415

        code_boot.install(app)
        app.state.code_routes_installed = True


def install(app: Any) -> None:
    """Install the server-surface observer and the plugin tab, page and resource routes."""

    from clio_agent.gact.routes.activity import register_activity_routes  # noqa: PLC0415
    from clio_agent.gact.routes.compute import register_compute_routes  # noqa: PLC0415
    from clio_agent.gact.routes.plugin_pages import register_plugin_page_routes  # noqa: PLC0415
    from clio_agent.gact.routes.plugin_tabs import register_plugin_tab_routes  # noqa: PLC0415
    from clio_agent.gact.routes.relays import register_relay_routes  # noqa: PLC0415
    from clio_agent.gact.routes.server_resources import (  # noqa: PLC0415
        register_server_resource_routes,
    )
    from clio_agent.gact.server_surfaces import install_server_surfaces  # noqa: PLC0415

    install_server_surfaces(app)
    register_activity_routes(app)
    register_compute_routes(app)
    register_plugin_tab_routes(app)
    register_plugin_page_routes(app)
    register_relay_routes(app)
    register_server_resource_routes(app)
    install_code(app)


def start(app: Any) -> asyncio.Task[None]:
    """Start the grant file sync (HS4), the plugin update follow (HS3) and Code's restart pass."""

    from clio_agent.gact import account_grant_files, code_boot, plugin_update_follow  # noqa: PLC0415

    install_code(app)
    code_boot.start(app)
    plugin_update_follow.start(app)
    return account_grant_files.start(app)


async def stop(app: Any) -> None:
    """Stop the grant file sync and the plugin update follow, and wait for them to end."""

    from clio_agent.gact import code_boot  # noqa: PLC0415

    await code_boot.stop(app)
    resources = getattr(app.state, "server_resources", None)
    if resources is not None:
        resources.shutdown()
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


__all__ = ["install", "install_code", "start", "stop"]
