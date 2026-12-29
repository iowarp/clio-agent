"""CLIO's end of a connection to an ACP program, through the protocol's own SDK.

``agent-client-protocol`` frames, matches, cancels and validates every message. What is
added here is what CLIO says when there is no answer: the program's exit and its last
words, a time limit, and the program's own error, as :class:`ExternalAgentError`.

Import this module only once a program is to be started: see :func:`.acp.load`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable, Mapping
from typing import Any

from acp import PROTOCOL_VERSION, RequestError, connect_to_agent, schema
from acp.interfaces import Agent, Client
from pydantic import BaseModel, TypeAdapter, ValidationError

from clio_agent.gact.external_agents.peer_process import PeerProcess
from clio_agent.gact.external_agents.types import ExternalAgentError, as_mapping

_SERVERS: dict[str, TypeAdapter[Any]] = {
    "acp": TypeAdapter(schema.AcpMcpServer),
    "http": TypeAdapter(schema.HttpMcpServer),
    "sse": TypeAdapter(schema.SseMcpServer),
    "stdio": TypeAdapter(schema.McpServerStdio),
}


def wire(model: BaseModel | None) -> dict[str, Any]:
    """A message as it is on the wire, which is the form CLIO keeps and shows."""
    if model is None:
        return {}
    return model.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_unset=True)


def deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """``base`` with ``overlay`` over it, mapping by mapping."""
    out = dict(base)
    for key, val in overlay.items():
        if isinstance(val, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = deep_merge(dict(out[key]), val)
        else:
            out[key] = val
    return out


def client_capabilities(
    declared: Mapping[str, Any], *, questions: bool
) -> schema.ClientCapabilities:
    """What CLIO offers a program: its settings page, notices and, with a person, questions."""
    offered: dict[str, Any] = {"session": {"notices": {}, "configOptions": {"boolean": {}}}}
    if questions:
        offered["elicitation"] = {"form": {}, "url": {}}
    return schema.ClientCapabilities.model_validate(deep_merge(offered, declared))


class AcpConnection:
    """One program, and the SDK's connection to it.

    Attributes:
        agent: The program, as the SDK's interface of an agent.
    """

    def __init__(self, process: PeerProcess, client: Client) -> None:
        self.process = process
        # Elicitation and MCP over ACP are in the SDK's unstable part of the protocol.
        connection = connect_to_agent(
            client, process.process.stdin, process.process.stdout, use_unstable_protocol=True
        )
        self.agent: Agent = connection
        process.detach = connection.close

    @property
    def alive(self) -> bool:
        return self.process.alive

    async def ask[T](self, method: str, answer: Awaitable[T], timeout: float) -> T:
        """Wait for the program's ``answer`` to ``method``, or say why there is none.

        One that is not in time is told so with ``$/cancel_request``, by the SDK.

        Raises:
            ExternalAgentError: There is none, or the protocol does not know its form.
        """
        try:
            result = await asyncio.wait_for(answer, timeout)
        except TimeoutError as exc:
            raise ExternalAgentError(
                f"{self.process.label} timed out on {method} after {timeout}s",
                reason="rpc_timeout",
                method=method,
                stderr=self.process.stderr_tail(),
            ) from exc
        except RequestError as exc:
            self.process.answered = True
            raise ExternalAgentError(
                str(exc) or "ACP error",
                reason="rpc_error",
                code=exc.code,
                data=exc.data,
                method=method,
            ) from exc
        except ValidationError as exc:
            self.process.answered = True
            wrong = "; ".join(
                f"{'.'.join(map(str, row['loc']))}: {row['msg']}" for row in exc.errors()[:3]
            )
            raise ExternalAgentError(
                f"The answer to {method} is not one of the Agent Client Protocol: {wrong}",
                reason="acp_answer_invalid",
                method=method,
            ) from exc
        except OSError as exc:  # the SDK's ConnectionError, or a pipe that broke
            raise await self.process.exit_error(f"went away during {method}") from exc
        self.process.answered = True
        return result

    async def cancel(self, session_id: str) -> None:
        """Tell the program to stop its work on the session's prompt."""
        try:
            await self.agent.cancel(session_id)
        except OSError as exc:
            raise await self.process.exit_error("went away before session/cancel") from exc

    async def aclose(self, *, fast: bool = False) -> None:
        await self.process.aclose(fast=fast)


async def introduce(process: PeerProcess, *, timeout: float) -> schema.Implementation | None:
    """Ask a program who it is, with nothing offered and no session opened."""

    class Nobody(Client):
        """A client that offers nothing."""

    connection = AcpConnection(process, Nobody())  # type: ignore[abstract]
    hello = await connection.ask(
        "initialize", connection.agent.initialize(PROTOCOL_VERSION), timeout
    )
    return hello.agent_info


def usable_servers(
    agent_id: str,
    servers: Iterable[Mapping[str, Any]],
    capabilities: schema.AgentCapabilities,
    *,
    route: str,
    over_acp: bool,
) -> list[Any]:
    """The MCP servers of a session, refused when the program cannot connect to one.

    Args:
        agent_id: The program, for the refusal.
        servers: The servers as the launch plan names them.
        capabilities: What the program said it can do.
        route: Where it runs.
        over_acp: Whether CLIO answers for a server on this connection itself.
    """
    can = capabilities.mcp_capabilities or schema.McpCapabilities()
    out = []
    for server in servers:
        kind = str(server.get("type") or "stdio").strip().lower()
        name = str(server.get("name") or "")
        problem = None
        if kind == "acp" and over_acp:
            if not can.acp:
                problem = (
                    "The installed coding engine does not support MCP over ACP.",
                    "acp_mcp_carrier_unsupported",
                )
        elif kind in ("http", "sse"):
            if not getattr(can, kind):
                problem = (
                    f"ACP agent {agent_id!r} does not advertise {kind.upper()} MCP support "
                    f"required for server {name!r}",
                    f"acp_mcp_{kind}_unsupported",
                )
        elif kind == "stdio":
            if route == "wsl2":
                problem = (
                    f"Host stdio MCP server {name!r} cannot be passed into WSL2; "
                    "use CLIO's loopback HTTP MCP bridge instead",
                    "acp_mcp_stdio_unsupported_on_wsl",
                )
        else:
            problem = (
                f"Unsupported ACP MCP server transport {kind!r} for {name!r}",
                "acp_mcp_transport_unsupported",
            )
        if problem:
            raise ExternalAgentError(
                problem[0], reason=problem[1], agent_id=agent_id, server=name, transport=kind
            )
        try:
            out.append(_SERVERS[kind].validate_python(dict(server)))
        except ValidationError as exc:
            raise ExternalAgentError(
                f"MCP server {name!r} is not described as ACP has it: {exc}",
                reason="acp_mcp_server_invalid",
                agent_id=agent_id,
                server=name,
            ) from exc
    return out


def check_protocol(agent_id: str, answer: schema.InitializeResponse) -> None:
    """Refuse a program that answered ``initialize`` with a version CLIO does not speak."""
    if answer.protocol_version != PROTOCOL_VERSION:
        raise ExternalAgentError(
            f"ACP agent {agent_id!r} speaks protocol version {answer.protocol_version!r}; "
            f"CLIO speaks version {PROTOCOL_VERSION}",
            reason="acp_protocol_version_unsupported",
            agent_id=agent_id,
            protocol_version=answer.protocol_version,
        )


def check_identity(agent: schema.Implementation | None, name: str, version: str) -> None:
    """Refuse a program that is not the one a launcher started, or an older one of it.

    A coding guest is provisioned once, so the coder in it can be older than this CLIO, whose
    sign-in and tools it would then ask for in a form that no longer exists.
    """
    if agent is None or agent.name != name:
        raise ExternalAgentError(
            f"Expected {name} to answer the ACP handshake", reason="acp_identity_mismatch"
        )
    if version and agent.version != version:
        raise ExternalAgentError(
            f"This is {name} {agent.version}, and this CLIO works with {version}. Update it "
            "where it runs. For a WSL2 guest, provision a new one with clio-coder-fx "
            "--wsl-import and keep the old one until its work is landed.",
            reason="acp_agent_outdated",
            version=agent.version,
            expected_version=version,
        )


def signed_out(
    agent_id: str, error: ExternalAgentError, answer: schema.InitializeResponse
) -> ExternalAgentError:
    """``error``, or what to do about it when the program wants a sign-in first."""
    if error.details.get("code") != RequestError.auth_required().code:
        return error
    methods = [str(row.name or row.id) for row in answer.auth_methods or ()]
    listed = f" It offers: {', '.join(methods)}." if methods else ""
    return ExternalAgentError(
        f"ACP agent {agent_id!r} needs you to sign in first. Sign in with the program itself, "
        f"then try again.{listed}",
        reason="acp_authentication_required",
        agent_id=agent_id,
        auth_methods=methods,
        cause=str(error),
    )


async def require_mode(
    connection: AcpConnection, session_id: str, state: Any, mode: str, timeout: float
) -> list[Any] | None:
    """Apply the launcher's permission ceiling on both new and resumed sessions.

    Returns:
        The session's options as they are afterwards.
    """
    options = state.config_options
    controls = [row for row in options or () if "mode" in (row.id, row.category)]
    if len(controls) == 1:
        control = controls[0]
        rows = getattr(control, "options", None) or ()
        choices = [choice for row in rows for choice in getattr(row, "options", None) or [row]]
        if any(choice.value == mode for choice in choices):
            reply = await connection.ask(
                "session/set_config_option",
                connection.agent.set_config_option(control.id, session_id, mode),
                timeout,
            )
            options = reply.config_options if reply else []
            if any(row.id == control.id and row.current_value == mode for row in options):
                return options
    elif not controls and state.modes:
        if any(row.id == mode for row in state.modes.available_modes):
            await connection.ask(
                "session/set_mode", connection.agent.set_session_mode(session_id, mode), timeout
            )
            return options
    raise ExternalAgentError(
        "The peer did not confirm the required permission mode", reason="acp_ask_mode_unconfirmed"
    )


def public_options(options: Iterable[Any] | None, metadata: Mapping[str, Any]) -> Any:
    """The settings a person may edit: never the mode a launcher owns."""
    rows = (
        None
        if options is None
        else [wire(row) if isinstance(row, BaseModel) else row for row in options]
    )
    if rows is None or not metadata.get("ask_mode"):
        return rows
    return [
        row
        for row in rows
        if "mode" not in (as_mapping(row).get("id"), as_mapping(row).get("category"))
    ]
