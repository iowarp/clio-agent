"""``mcp``: MCP servers the script defines (:class:`clio.mcp_server.McpServer`).

A subclass has its parent's servers too; one with the name of a parent's replaces it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from clio.definition import declared
from clio.mcp_server import McpServer

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"mcp": "MCP servers the script defines"}


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is an ``McpServer``, and no two share a name."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

    where = f"{cls.__name__}.{name}"
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(f"{where} must be a list of McpServer; got {value!r}")
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, McpServer):
            raise AgentDefinitionError(
                f"{where} holds {entry!r}; use McpServer.stdio(...) or McpServer.http(...)"
            )
        if entry.name in seen:
            raise AgentDefinitionError(f"{where} has two servers named {entry.name!r}")
        seen.add(entry.name)


def content(cls: type, plugin: ScriptPlugin) -> None:
    """``mcp.json``, what the manifest says of each server, and the files they ship."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.manifest import MCP_SCHEMA  # noqa: PLC0415 - light, lazy

    servers = _servers(cls)
    if not servers:
        return
    shipped: dict[str, Any] = {}
    for server in servers:
        for path in server.files:
            if shipped.setdefault(path.name, path) != path:
                raise AgentDefinitionError(
                    f"{cls.__name__}'s MCP servers ship two different {path.name!r}: "
                    f"{shipped[path.name]} and {path}. Rename one."
                )
        if limits := server.limits():
            plugin.servers[server.name] = limits
    for name, path in shipped.items():
        plugin.add_tree(path, name)
    entries = {server.name: server.entry(plugin.agent_id) for server in servers}
    plugin.add("mcp.json", json.dumps({"$schema": MCP_SCHEMA, "mcpServers": entries}, indent=2))


def describe(cls: type) -> str:
    """For the banner."""

    count = len(_servers(cls))
    return f"{count} MCP server{'s' if count != 1 else ''}" if count else ""


def _servers(cls: type) -> list[McpServer]:
    found: dict[str, McpServer] = {}
    for _klass, entries in declared(cls, "mcp"):
        found |= {entry.name: entry for entry in entries}
    return list(found.values())
