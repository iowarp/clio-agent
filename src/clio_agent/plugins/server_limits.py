"""What a plugin says about how its own MCP server is used: the tools it offers, whether
the agent can do without it, and how long to wait for it.

Declared per server in the ``ai.iowarp.clio`` extension (``servers.<name>``)::

    "servers": {"stats": {"offered_tools": ["describe"], "required": true,
                          "start_timeout_s": 120, "call_timeout_s": 30}}

``offered_tools``
    Only these tools of the server reach an agent (its own tool names).
``required``
    A server that does not start fails the turn before the model is asked anything
    (:mod:`clio_agent.gact.required_servers`). Without it the agent is told that the
    server is missing and goes on (:mod:`clio_agent.tools.mount_failures`).
``start_timeout_s``
    The most seconds a turn waits for a required server.
``call_timeout_s``
    The most seconds one call of its tools may take.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Coroutine, Mapping
from typing import Any

from clio_agent.runtime import trace

SERVER_LIMIT_FIELDS = ("offered_tools", "required", "start_timeout_s", "call_timeout_s")
#: The ones the gateway applies, which travel in the server's declaration.
_GATEWAY_FIELDS = ("offered_tools", "call_timeout_s")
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
    for key in ("start_timeout_s", "call_timeout_s"):
        value = row.get(key, 1)
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            return f"{key} must be a number of seconds above 0"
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
    timeout = declaration.get("call_timeout_s")
    if not offered and timeout is None:
        return spec
    return dataclasses.replace(
        spec,
        offered_tools=tuple(str(name) for name in offered),
        call_timeout_s=float(timeout) if timeout is not None else None,
    )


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


#: Calls given up on, until they settle: the loop keeps only weak references to tasks.
_ABANDONED: set[asyncio.Task[Any]] = set()


def _settled(task: asyncio.Task[Any]) -> None:
    _ABANDONED.discard(task)
    if not task.cancelled():
        task.exception()  # read, so that a late failure is not reported as unhandled


async def call_within[Reply](spec: Any, name: str, call: Coroutine[Any, Any, Reply]) -> Reply:
    """The reply of ``call``, one call of the tool ``name``, within the plugin's
    ``call_timeout_s`` for its server.

    A call that runs out of time is cancelled and left to settle by itself: a server that
    does not react to the cancellation would otherwise hold its caller past the limit.

    Raises:
        TimeoutError: It ran out. The server may still be working on the call.
    """

    limit = getattr(spec, "call_timeout_s", None)
    if limit is None:
        return await call
    task = asyncio.create_task(call)
    try:
        done, _pending = await asyncio.wait({task}, timeout=limit)
    except asyncio.CancelledError:
        task.cancel()
        await task  # a stopped turn's call ends the way the call itself decides
        raise
    if done:
        return task.result()
    _ABANDONED.add(task)
    task.add_done_callback(_settled)
    task.cancel()
    raise TimeoutError(
        f"{name} did not answer within {limit:g} s, the timeout its plugin sets for a call. "
        "The call may still take effect on the server."
    )


__all__ = [
    "call_within",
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
