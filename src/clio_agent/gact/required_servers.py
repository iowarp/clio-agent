"""An agent's required MCP servers start before its model is asked anything.

A plugin's server that does not start is normally left out, and the agent is told so
(:mod:`clio_agent.tools.mount_failures`). A plugin may instead declare its server
``required`` (:mod:`clio_agent.plugins.server_limits`), as a script's own servers are
unless the script says otherwise: a run without it would work from less than its author
gave it. Such a server is started and listed while the turn is built, and one that fails
ends the turn with the typed reason :data:`REQUIRED_SERVER_FAILED`. A server already
connected costs nothing here.
"""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Mapping
from typing import Any

from clio_agent.errors import ClioError

REQUIRED_SERVER_FAILED = "required_mcp_server_failed"
#: Why one server of the turn's required ones is missing.
NOT_DECLARED = "mcp_server_not_declared"
START_TIMEOUT = "mcp_server_start_timeout"
TOOL_NOT_LISTED = "mcp_server_tool_not_listed"


class RequiredServerFailed(ClioError):
    """A server the agent cannot do without did not start, or lacks a tool it must have."""

    def __init__(self, failures: Mapping[str, tuple[str, str]]) -> None:
        named = " ".join(f"{name}: {detail}" for name, (_reason, detail) in failures.items())
        servers = "server" if len(failures) == 1 else "servers"
        super().__init__(
            f"The agent needs the MCP {servers} {', '.join(failures)}, which could not be used, "
            f"so the turn was not started. {named} Fix the server, or declare it optional to "
            "run without it.",
            error_type=REQUIRED_SERVER_FAILED,
            details={
                "servers": {
                    name: {"reason": reason, "message": detail}
                    for name, (reason, detail) in failures.items()
                }
            },
        )


def start_required_servers(tool_executor: Any, rows: Mapping[str, Mapping[str, Any]]) -> None:
    """Start and list the required servers among a resolution's ``rows``, together.

    Raises:
        RequiredServerFailed: One of them did not start in time, or does not have a tool
            the plugin offers from it.
        CancellationError: The turn was stopped while a server was starting.
    """

    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.gact import mcp_background_prepare as preparing  # noqa: PLC0415
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415
    from clio_agent.tools.mcp_stderr import fence_failure  # noqa: PLC0415
    from clio_agent.tools.shared_direct_connections import ConnectionClosing  # noqa: PLC0415

    required = {name: row for name, row in rows.items() if row.get("required")}
    if not required:
        return
    declared: Mapping[str, Any] = getattr(tool_executor, "_clio_namespace_specs", None) or {}
    connected = preparing._connected_namespaces(tool_executor)  # noqa: SLF001
    failures: dict[str, tuple[str, str]] = {}
    waiting: dict[str, concurrent.futures.Future[Mapping[str, Any]]] = {}
    for name in sorted(required):
        if name not in declared:
            failures[name] = _why_not_declared(name)
        elif name not in connected or not preparing.has_definitions(tool_executor, name):
            waiting[name] = preparing.prepare_in_background(
                tool_executor, name, declared[name], background=False
            )
    started = time.monotonic()
    while True:
        if cancellation_requested():
            raise CancellationError("Stopped while starting the agent's MCP servers")
        if not waiting:
            break
        concurrent.futures.wait(
            waiting.values(), timeout=0.1, return_when=concurrent.futures.FIRST_COMPLETED
        )
        for name, future in list(waiting.items()):
            limit = required[name].get("start_timeout_s")
            if future.done():
                del waiting[name]
                exc = future.exception()
                if isinstance(exc, (CancellationError, ConnectionClosing)):
                    raise exc
                if exc is not None:
                    why = fence_failure(name) or str(exc)
                    failures[name] = (preparing.failure_reason(name, exc), _sentence(why))
            elif limit is not None and time.monotonic() - started > float(limit):
                del waiting[name]
                failures[name] = (START_TIMEOUT, f"It did not start within {float(limit):g} s.")
    for name in required.keys() - failures.keys():
        if missing := _missing_tools(tool_executor, name, required[name]):
            failures[name] = (
                TOOL_NOT_LISTED,
                f"It has no tool {', '.join(missing)}, which the agent's definition offers.",
            )
    if failures:
        raise RequiredServerFailed(dict(sorted(failures.items())))


def _missing_tools(tool_executor: Any, name: str, row: Mapping[str, Any]) -> list[str]:
    offered = row.get("offered_tools") or ()
    if not offered:
        return []
    listed = {str(getattr(tool, "name", "")) for tool in tool_executor.to_dspy_tools()}
    return [tool for tool in offered if f"{name}_{tool}" not in listed]


def _why_not_declared(name: str) -> tuple[str, str]:
    """Why the workspace's gateway left ``name`` out, as a reason and a sentence: a secret
    nobody gave its plugin, its refusal, or what its declaration lacks (an unset ``${VAR}``)."""

    from clio_agent.plugins.servers import server_set_declarations  # noqa: PLC0415
    from clio_agent.tools import mount_failures, start_failure  # noqa: PLC0415
    from clio_agent.tools.execution import (  # noqa: PLC0415
        get_active_tool_server_set,
        get_active_tool_workspace_root,
    )
    from clio_agent.tools.mcp_config import spec_from_declaration  # noqa: PLC0415

    problems: tuple[str, ...] = ()
    for servers in server_set_declarations(get_active_tool_server_set()).values():
        if name in servers:
            spec = spec_from_declaration(name, servers[name])
            if spec.needs_secret:
                return start_failure.NEEDS_SECRET_CODE, _sentence(spec.validation_errors[0])
            problems = problems or spec.validation_errors
    if refusal := mount_failures.failures(get_active_tool_workspace_root()).get(name):
        return NOT_DECLARED, _sentence(refusal)
    if problems:
        return NOT_DECLARED, _sentence("; ".join(problems))
    return NOT_DECLARED, "Another server of that name is in its place."


def _sentence(text: str) -> str:
    text = " ".join(text.split()) or "It gave no reason"
    return text if text.endswith((".", "!", "?", ")")) else f"{text}."


__all__ = ["REQUIRED_SERVER_FAILED", "RequiredServerFailed", "start_required_servers"]
