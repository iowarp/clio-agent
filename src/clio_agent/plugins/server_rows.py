"""The resolution row of one MCP server a plugin declares.

:func:`server_row` is what ``resolve`` records under ``mcp_servers`` for each
server: its owning plugin, spec, disclosure (defer, description, callers,
permission, time limit, per-tool settings), its limits (:mod:`.server_limits`) and, when the
plugin declares any, the host
semantics slice that server gets (``host``, see :mod:`.host_semantics`) and whose secrets and
settings its configuration names (:mod:`.server_variables`).
"""

from __future__ import annotations

from typing import Any

from clio_agent.plugins.host_semantics import server_host
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, PluginRecord
from clio_agent.plugins.server_limits import declared_limits
from clio_agent.plugins.server_variables import owner_row
from clio_agent.plugins.servers import NPM_KEY


def server_row(record: PluginRecord, name: str, spec: Any) -> dict[str, Any]:
    """The ``mcp_servers`` row of ``record``'s server ``name``."""

    disclosed = (record.disclosure.get("servers") or {}).get(name) or {}
    row: dict[str, Any] = {
        "plugin": record.id,
        "root": record.root,
        "spec": spec,
        "defer": disclosed.get("defer", record.disclosure.get("defer")),
        "description": disclosed.get("description", ""),
        "callers": disclosed.get("callers"),
        "permission": disclosed.get("permission"),
        "tools": dict(disclosed.get("tools") or {}),
        **declared_limits(disclosed),
    }
    row |= owner_row(record, spec)
    if disclosed.get("timeout_s") is not None:
        row["timeout_s"] = disclosed["timeout_s"]
    if record.npm_requirements:
        row[NPM_KEY] = {
            "marketplace": record.marketplace,
            "plugin": record.id,
            "root": record.root,
            "requirements": list(record.npm_requirements),
        }
    if record.marketplace == SCRIPT_MARKETPLACE:
        row["from_script"] = True
    if host := server_host(record, name):
        row["host"] = host
    return row


__all__ = ["server_row"]
