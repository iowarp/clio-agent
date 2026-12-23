"""``client.mcp``: the MCP servers a person saved, their logs, and a direct tool call.

A *saved* server (:meth:`Mcp.put`) is there for the person's conversations and is kept. A
*connected* one (:meth:`Mcp.connect`) is there for :meth:`Mcp.call`, a tool call with no
agent, until it is disconnected or CLIO stops.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.secret import Secret


class McpServerInfo(Row):
    """An MCP server, as CLIO sees it."""

    #: What :meth:`Mcp.call` takes, for a connected server.
    id: str = ""
    name: str = ""
    #: ``ready``, ``degraded``, ``error``, ...; empty in a list, which starts none.
    status: str = ""
    transport: str = ""
    tools: list[Any] = Field(default_factory=list)
    #: How it is started or reached, its secrets hidden.
    spec: dict[str, Any] = Field(default_factory=dict)
    error: str = ""


class McpCallResult(Row):
    """What a tool returned."""

    tool: str = ""
    content: list[dict[str, Any]] = Field(default_factory=list)
    is_error: bool = False

    @property
    def text(self) -> str:
        """Its text."""

        return "\n".join(str(block.get("text") or "") for block in self.content)


class McpLogRun(Row):
    """One start of a server, and the log it left."""

    run_id: str
    bytes: int = 0
    started_at: str | None = None
    current: bool = False


class Mcp(Namespace):
    """The MCP servers of the server."""

    def list(self) -> list[McpServerInfo]:
        """The saved servers. None of them is started for it."""

        body = self._get("/v1/mcp/configuration")
        return [McpServerInfo.model_validate(row) for row in body.get("servers") or []]

    def get(self, name: str) -> McpServerInfo:
        """A saved server, tried now: its status and its tools."""

        response = self._client._request("GET", _saved(name), timeout=LONG_REQUEST_S)
        return McpServerInfo.model_validate(response.json())

    def put(
        self,
        name: str,
        *,
        command: str | None = None,
        args: Sequence[str] = (),
        env: Mapping[str, str | Secret] | None = None,
        url: str | None = None,
        headers: Mapping[str, str | Secret] | None = None,
        always_load: bool = False,
    ) -> McpServerInfo:
        """Save a server, or replace the one with this name, and try it.

        Give ``command`` (with ``args`` and ``env``) for a program on the server's
        machine, or ``url`` (with ``headers``) for one that already runs. It is saved
        even when it does not answer: ``.status`` and ``.error`` say so.
        """

        body = _transport(command, args, env, url, headers)
        body["always_load"] = always_load
        return McpServerInfo.model_validate(
            self._send("PUT", _saved(name), body, timeout=LONG_REQUEST_S)
        )

    def delete(self, name: str) -> bool:
        """Remove a saved server; returns whether there was one."""

        return bool(self._send("DELETE", _saved(name)).get("removed"))

    # -- logs ------------------------------------------------------------ #

    def logs(self, name: str, *, session_id: str | None = None) -> builtins.list[McpLogRun]:
        """The last starts of a server that runs as a program, the newest first.

        A plugin's server is found through a conversation that has it: ``session_id``.
        """

        body = self._get(f"/v1/mcp/servers/{segment(name)}/logs", session_id=session_id)
        return [McpLogRun.model_validate(row) for row in body.get("runs") or []]

    def log(self, name: str, *, run_id: str | None = None, session_id: str | None = None) -> str:
        """What a server wrote to its error output, in this start or the latest one.
        Secrets are blanked out by CLIO."""

        response = self._client._request(
            "GET",
            f"/v1/mcp/servers/{segment(name)}/log",
            params=given(run_id=run_id, session_id=session_id) or None,
            timeout=LONG_REQUEST_S,
        )
        return response.text

    # -- direct calls ---------------------------------------------------- #

    def connect(
        self,
        name: str,
        *,
        command: str | None = None,
        args: Sequence[str] = (),
        env: Mapping[str, str | Secret] | None = None,
        url: str | None = None,
    ) -> McpServerInfo:
        """Start or reach a server for direct calls. ``.tools`` are its tools' names.

        Raises:
            ServiceUnavailableError: It did not answer (``upstream_unavailable``).
        """

        body = {"name": name, **_transport(command, args, env, url, None)}
        return McpServerInfo.model_validate(
            self._send("POST", "/v1/mcp/servers", body, timeout=LONG_REQUEST_S)
        )

    def call(
        self,
        server: str | McpServerInfo,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = LONG_REQUEST_S,
    ) -> McpCallResult:
        """Call one tool of a connected server.

        The person's permission rules apply. A tool that is not marked read-only asks the
        person first, and the call waits for the answer: add an ``allow`` rule for it
        (``client.policies.add(tool="<server name>.<tool>", ...)``), or give the
        ``session_id`` of an unattended conversation. The call is recorded in the
        conversation.

        Raises:
            PermissionDeniedError: A rule refuses the tool.
            InternalServerError: The call failed (``upstream_error``).
        """

        identity = server if isinstance(server, str) else server.id
        body = given(tool=tool, args=dict(arguments or {}), session_id=session_id)
        path = f"/v1/mcp/servers/{segment(identity)}/call"
        return McpCallResult.model_validate(self._send("POST", path, body, timeout=timeout))

    def disconnect(self, server: str | McpServerInfo) -> None:
        """Forget a connected server."""

        identity = server if isinstance(server, str) else server.id
        self._send("DELETE", f"/v1/mcp/servers/{segment(identity)}")


def _saved(name: str) -> str:
    return f"/v1/mcp/configuration/{segment(name)}"


def _transport(
    command: str | None,
    args: Sequence[str],
    env: Mapping[str, str | Secret] | None,
    url: str | None,
    headers: Mapping[str, str | Secret] | None,
) -> dict[str, Any]:
    if (command is None) == (url is None):
        raise TypeError("an MCP server needs command= or url=, one of them")
    if command is not None:
        return {"transport": "stdio", "command": command, "args": list(args), "env": env or {}}
    return {"transport": "http", "url": url, "headers": headers or {}}


__all__ = ["Mcp", "McpCallResult", "McpLogRun", "McpServerInfo"]
