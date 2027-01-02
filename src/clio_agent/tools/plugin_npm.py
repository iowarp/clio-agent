"""The npm packages of a plugin whose MCP server is a Node.js program.

The server starts with the variables that have Node.js find them
(:meth:`~clio_agent.plugins.npm_packages.InstalledNpm.environment`), in its own sandbox, and needs
no network for them. They are installed before the server starts, never by it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.tools.mcp_prepare import PLUGIN_PACKAGES, PrepareError

if TYPE_CHECKING:
    from clio_agent.plugins.npm_packages import InstalledNpm

__all__ = ["npm_of_server"]


def npm_of_server(of: Mapping[str, Any], *, starting: bool) -> InstalledNpm | None:
    """The npm packages of the plugin ``of`` names (``servers.NPM_KEY``).

    Args:
        of: The plugin: ``marketplace``, ``plugin``, ``root`` and ``requirements``.
        starting: Its server starts now, so this waits for them.

    Returns:
        ``None`` where they are not there and the server does not start yet.

    Raises:
        PrepareError: They cannot be installed.
    """

    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415
    from clio_agent.plugins.npm_locks import installed_npm, npm_for  # noqa: PLC0415 - heavy
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.plugins.store import PluginStore  # noqa: PLC0415

    store = PluginStore(plugin_store_root())
    whose = (str(of["marketplace"]), str(of["plugin"]), Path(of["root"]), of["requirements"])
    try:
        return npm_for(store, *whose) if starting else installed_npm(store, *whose)
    except PluginPackagesError as exc:
        if not starting:
            return None  # its start says so
        raise PrepareError(PLUGIN_PACKAGES, str(exc)) from exc
