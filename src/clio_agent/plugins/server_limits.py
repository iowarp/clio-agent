"""What a plugin says about how its own MCP server is used: the tools it offers, whether
the agent can do without it, and how long to wait for it.

Declared per server in the ``ai.iowarp.clio`` extension (``servers.<name>``)::

    "servers": {"stats": {"offered_tools": ["describe"], "required": true,
                          "start_timeout_s": 120}}

``offered_tools``
    Only these tools of the server reach an agent (its own tool names).
``required``
    A server that does not start fails the turn before the model is asked anything
    (:mod:`clio_agent.gact.required_servers`). Without it the agent is told that the
    server is missing and goes on (:mod:`clio_agent.tools.mount_failures`).
``start_timeout_s``
    The most seconds a turn waits for a required server.

How long one call of its tools may take is ``timeout_s`` in the same entry
(:mod:`clio_agent.tools.declared_timeouts`).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from clio_agent.runtime import trace

SERVER_LIMIT_FIELDS = ("offered_tools", "required", "start_timeout_s")
#: The ones the gateway applies, which travel in the server's declaration.
_GATEWAY_FIELDS = ("offered_tools",)
#: A declared tool filter names a tool its server does not have.
SERVER_TOOL_NOT_LISTED = "plugin_server_tool_not_listed"


def limits_problem(row: Mapping[str, Any]) -> str:
    """Why the limits in a ``servers.<name>`` entry cannot be used, or ``""``."""

    offered = row.get("offered_tools", ["-"])
    if (
        not isinstance(offered, list)
        or not offered
        or not all(isinstance(name, str) and name for name in offered)
    ):
        return "offered_tools must list the server's own tool names"
    if not isinstance(row.get("required", False), bool):
        return "required must be true or false"
    value = row.get("start_timeout_s", 1)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return "start_timeout_s must be a number of seconds above 0"
    return ""


def declared_limits(row: Mapping[str, Any]) -> dict[str, Any]:
    """The limits an entry sets, and no key it leaves out."""

    return {key: row[key] for key in SERVER_LIMIT_FIELDS if key in row}


def gateway_limits(row: Mapping[str, Any]) -> dict[str, Any]:
    """The limits of a resolved server row that its gateway declaration carries."""

    return {key: row[key] for key in _GATEWAY_FIELDS if key in row}


def with_limits(spec: Any, declaration: Any) -> Any:
    """``spec`` (an ``MCPServerSpec``) with the limits its declaration carries."""

    if not isinstance(declaration, Mapping):
        return spec
    offered = declaration.get("offered_tools") or ()
    if not offered:
        return spec
    return dataclasses.replace(spec, offered_tools=tuple(str(name) for name in offered))


def narrow(namespace: str, spec: Any, tools: list[Any]) -> list[Any]:
    """The listed ``tools`` (bare names) of a server that its plugin offers."""

    offered = tuple(getattr(spec, "offered_tools", ()) or ())
    if not offered:
        return tools
    names = {str(getattr(tool, "name", "")) for tool in tools}
    for missing in sorted(set(offered) - names):
        trace.event("TOOLS", "%s namespace=%s tool=%s", SERVER_TOOL_NOT_LISTED, namespace, missing)
    return [tool for tool in tools if str(getattr(tool, "name", "")) in offered]


def narrow_prefixed(namespace: str, spec: Any, tools: Mapping[str, Any]) -> dict[str, Any]:
    """:func:`narrow` for definitions keyed ``<namespace>_<tool>``."""

    return {name: tool for name, tool in tools.items() if offers(namespace, spec, name)}


def offers(namespace: str, spec: Any, name: str) -> bool:
    """Whether the plugin offers its server's tool ``name`` (``<namespace>_<tool>``)."""

    offered = tuple(getattr(spec, "offered_tools", ()) or ())
    return not offered or name.removeprefix(f"{namespace}_") in offered


__all__ = [
    "SERVER_LIMIT_FIELDS",
    "SERVER_TOOL_NOT_LISTED",
    "declared_limits",
    "gateway_limits",
    "limits_problem",
    "narrow",
    "narrow_prefixed",
    "offers",
    "with_limits",
]
