"""``mcp``: MCP servers of its own (:class:`clio.mcp_server.McpServer`).

A subclass has its parent's servers too; one with the name of a parent's replaces it.
"""

from __future__ import annotations

import json
from typing import Any

from clio._rules import MCP_SCHEMA
from clio.definition import BOTH, Sink, declared, refuse
from clio.definition._lists import a_list, at, counted, folder, wrong
from clio.mcp_server import McpServer, secret_variable

ATTRIBUTES = {"mcp": "MCP servers of its own (`McpServer`)"}
APPLIES_TO = BOTH
HOLDS = (McpServer,)


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is an ``McpServer``, and no two share a name."""

    where = f"{owner.__name__}.{name}"
    seen: set[str] = set()
    for entry in a_list(owner, name, value, "McpServer"):
        if not isinstance(entry, McpServer):
            advice = "not an MCP server: use McpServer.stdio(...) or McpServer.http(...)"
            raise wrong(owner, name, entry, advice)
        if entry.name in seen:
            raise refuse(owner, f"{where} has two servers named {entry.name!r}")
        seen.add(entry.name)


def content(owner: type, sink: Sink) -> None:
    """``mcp.json``, what the manifest says of each server, and the files they ship."""

    servers = _servers(owner)
    if not servers:
        return
    shipped: dict[str, Any] = {}
    for server in servers:
        for path in server.files:
            if shipped.setdefault(path.name, path) != path:
                raise refuse(
                    owner,
                    f"{owner.__name__}'s MCP servers ship two different {path.name!r}: "
                    f"{shipped[path.name]} and {path}. Rename one.",
                )
        if limits := server.limits():
            sink.servers[server.name] = limits
    for name, path in shipped.items():
        sink.add_tree(path, name)
    entries = {server.name: server.entry(sink.agent_id) for server in servers}
    sink.add("mcp.json", json.dumps({"$schema": MCP_SCHEMA, "mcpServers": entries}, indent=2))


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each server's entry of ``mcp.json``, with a secret by its name alone."""

    plugin = str(owner.id)  # type: ignore[attr-defined]
    parts = []
    for server in _servers(owner):
        secrets = [
            secret_variable(plugin, server.name, key, secret)
            for key, secret in server.secrets.items()
        ]
        part: dict[str, Any] = {
            "kind": "mcp_server",
            "name": server.name,
            "entry": server.entry(plugin),
            "settings": server.limits(),
            "secrets": list(dict.fromkeys(secrets)),
            **at(owner, server._place),
        }
        if server.files:
            root = folder(owner)
            part["files"] = [
                path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
                for path in server.files
            ]
        parts.append(part)
    return {"parts": parts}


def describe(owner: type) -> str:
    """For the banner."""

    return counted(_servers(owner), "MCP server")


def _servers(owner: type) -> list[McpServer]:
    found: dict[str, McpServer] = {}
    for _klass, entries in declared(owner, "mcp"):
        found |= {entry.name: entry for entry in entries}
    return list(found.values())
