"""A person's own MCP servers (user and workspace ``mcp.yaml``) in a root session's agent.

The session's fleet declares them beside its plugin servers
(:func:`clio_agent.tools.mcp_config.load_mcp_servers`). A root agent takes each whole,
as it takes a plugin's server: its tools reach the agent, it is summonable, and a tool
it adds later reaches it too (:mod:`clio_agent.gact.agents.live_tool_refresh`).
``always_load`` decides only how its tools are offered: listed (by size, like a plugin
server that declares nothing), or else behind ``search_tools`` until the agent or the
person asks for them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)


def person_server_rows(declared_specs: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The executor's declared person servers, as the rows a plugin server has."""

    rows: dict[str, dict[str, Any]] = {}
    for namespace, spec in declared_specs.items():
        source = str(getattr(spec, "source", "") or "")
        if source.startswith("plugin:"):
            continue
        rows[namespace] = {
            "plugin": "",
            "description": "",
            "defer": None if bool(getattr(spec, "always_load", False)) else True,
            "source": source,
        }
    return rows


def executor_person_servers(tool_executor: Any) -> dict[str, dict[str, Any]]:
    """:func:`person_server_rows` of ``tool_executor``'s declared fleet."""

    return person_server_rows(getattr(tool_executor, "_clio_namespace_specs", None) or {})


def attach_person_servers(
    tool_executor: Any,
    gateway_tools: dict[str, Any],
    mount_failures: dict[str, str],
    requested_tools: list[str],
) -> set[str]:
    """Attach the person's servers to the root agent without blocking the turn.

    Known definitions are adopted immediately; provisioning, server launch, and any
    missing live ``tools/list`` run in the background. Returns all declared person
    server namespaces so mid-turn tool refresh picks up background listings as they
    arrive.
    """

    from clio_agent.gact.mcp_background_prepare import schedule_for_turn  # noqa: PLC0415

    del mount_failures
    declared_specs = getattr(tool_executor, "_clio_namespace_specs", None) or {}
    namespaces = set(person_server_rows(declared_specs))
    to_schedule = {namespace: declared_specs[namespace] for namespace in sorted(namespaces)}
    schedule_for_turn(tool_executor, to_schedule)

    prefixes = tuple(f"{namespace}_" for namespace in sorted(namespaces))
    if not prefixes:
        return namespaces
    attached = {
        name: tool
        for tool in tool_executor.to_dspy_tools()
        for name in [str(getattr(tool, "name", "") or "")]
        if name.startswith(prefixes)
    }
    gateway_tools.update(attached)
    requested_tools.extend(name for name in attached if name not in requested_tools)
    return namespaces
