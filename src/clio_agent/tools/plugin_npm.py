"""The npm packages of a plugin for a program of it that CLIO starts from a row of a resolution: an
MCP server, or a command of ``hooks.json``.

The program starts with the variables that have Node.js find them
(:mod:`clio_agent.plugins.npm_programs`), in its own sandbox, and needs no network for them.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.tools.mcp_prepare import PLUGIN_PACKAGES, PrepareError

if TYPE_CHECKING:
    from clio_agent.plugins.npm_programs import NpmForPrograms

__all__ = ["npm_of_program", "npm_of_server"]


def npm_of_program(of: Mapping[str, Any], command: str) -> NpmForPrograms:
    """What a program of the plugin ``of`` names (``PluginRecord.npm_owner``) is given. One that
    is started as ``node`` is waited for.

    Raises:
        PluginPackagesError: They cannot be installed.
        OSError: CLIO's own folder cannot be written.
    """

    from clio_agent.plugins.npm_programs import ready_for  # noqa: PLC0415 - heavy
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.plugins.store import PluginStore  # noqa: PLC0415

    store = PluginStore(plugin_store_root())
    whose = (str(of["marketplace"]), str(of["plugin"]), Path(of["root"]), of["requirements"])
    return ready_for(command, store, *whose)


def npm_of_server(of: Mapping[str, Any], command: str, *, starting: bool) -> NpmForPrograms | None:
    """The same for an MCP server; ``None`` while it does not start yet.

    Raises:
        PrepareError: They cannot be installed.
    """

    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415

    if not starting:
        return None
    try:
        return npm_of_program(of, command)
    except (PluginPackagesError, OSError) as exc:
        raise PrepareError(PLUGIN_PACKAGES, str(exc)) from exc
