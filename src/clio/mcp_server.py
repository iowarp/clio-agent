"""``McpServer``: an MCP server a script gives its agent.

::

    docs = McpServer.http("docs", "https://mcp.example.org/mcp",
                          headers={"Authorization": Secret.env("DOCS_TOKEN")})
    stats = McpServer.stdio("stats", command="uv",
                            args=["run", "--project", PluginRoot / "stats_server", "stats-mcp"],
                            files=["stats_server/"], tools=["describe", "histogram"])

CLIO starts a ``stdio`` server itself, on the machine CLIO runs on, in the folder the agent
works in and inside its write fence. ``files`` go with it, to ``PluginRoot``; ``PluginData``
is a folder where it may keep something between runs. The agent sees each tool as
``<server>_<tool>``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from clio._paths import beside_caller
from clio_agent.client.names import named
from clio_agent.client.secret import Secret


class PluginPath:
    """A path on the machine CLIO runs on: ``PluginRoot / "stats_server"``."""

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    def __truediv__(self, name: str | os.PathLike[str]) -> PluginPath:
        return PluginPath(f"{self._text}/{PurePosixPath(os.fspath(name))}")

    def __str__(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return f"PluginPath({self._text!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PluginPath) and other._text == self._text

    def __hash__(self) -> int:
        return hash(self._text)


#: The folder that holds the files a server ships with.
PluginRoot = PluginPath("${PLUGIN_ROOT}")
#: A folder of the agent's own that stays between runs.
PluginData = PluginPath("${PLUGIN_DATA}")

Text = str | PluginPath
#: Names at the root of the plugin that carries the files.
_RESERVED = frozenset(
    {"plugin.json", "mcp.json", ".mcp.json", "tools.json", "skills", "hooks", "ai.iowarp.clio"}
    | {".claude-plugin"}
)


def _error(name: str, message: str) -> Exception:
    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

    return AgentDefinitionError(f"McpServer {name!r}: {message}")


class Transport(StrEnum):
    """How CLIO talks to a server that runs at a URL."""

    streamable_http = "streamable-http"
    #: The older protocol, for a server that only speaks it.
    sse = "sse"


@dataclass(frozen=True)
class McpServer:
    """One MCP server; make it with :meth:`stdio` or :meth:`http`."""

    name: str
    transport: Literal["stdio", "streamable-http", "sse"]
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    #: ``env`` of a stdio server, ``headers`` of an http one.
    values: Mapping[str, str | Secret] = field(default_factory=dict)
    files: tuple[Path, ...] = ()
    tools: tuple[str, ...] = ()
    optional: bool = False
    start_timeout: float | None = None
    timeout: float | None = None

    @classmethod
    def stdio(
        cls,
        name: str,
        command: Text,
        args: Sequence[Text | os.PathLike[str]] = (),
        *,
        env: Mapping[str, Text | Secret] | None = None,
        files: Sequence[str | os.PathLike[str]] = (),
        tools: Sequence[str] | None = None,
        optional: bool = False,
        start_timeout: float | None = None,
        timeout: float | None = None,
    ) -> McpServer:
        """A server CLIO starts as a program and talks to over its standard streams.

        Args:
            name: Its name: lowercase letters, digits and ``-``.
            command: The program: a name on the ``PATH`` of the machine CLIO runs on, or
                a file it ships, ``PluginRoot / "bin/server"``.
            args: Its arguments. ``PluginRoot`` and ``PluginData`` may be in them; a
                ``Secret`` may not.
            env: Its environment. A value may be a ``Secret``.
            files: Folders and files to ship with it, found under ``PluginRoot`` by their
                own names. A relative path starts at the script's folder.
            tools: Offer the agent only these tools of the server. Default: all.
            optional: ``True``: when it does not start, the agent is told that it is
                missing and works without it. Otherwise the run fails before the model
                is asked anything.
            start_timeout: The most seconds a run waits for it to start.
            timeout: The most seconds one call of its tools may take.

        Raises:
            AgentDefinitionError: What is wrong with the definition.
        """

        for value in args:
            if isinstance(value, Secret) or _hides_secret(value):
                raise _error(
                    name,
                    "a Secret cannot be an argument, which other programs can read. Pass it "
                    "in env, and have the server read it there.",
                )
        program = str(command)
        if isinstance(command, PluginPath):
            program = program.replace(f"{PluginRoot}/", "./", 1)
        shipped = tuple(beside_caller(path) for path in files)
        seen: set[str] = set()
        for given, path in zip(files, shipped, strict=True):
            if not path.exists():
                raise _error(name, f"files names {os.fspath(given)!r}, and {path} does not exist")
            if path.name.casefold() in _RESERVED or path.name.casefold() in seen:
                raise _error(
                    name, f"files cannot ship {path.name!r} under that name: rename the folder"
                )
            seen.add(path.name.casefold())
        return cls(
            name,
            "stdio",
            command=program,
            args=tuple(str(value) for value in args),
            values=_values(name, "env", env),
            files=shipped,
            **_common(name, tools, optional, start_timeout, timeout),
        )._checked()

    @classmethod
    def http(
        cls,
        name: str,
        url: str,
        *,
        headers: Mapping[str, str | Secret] | None = None,
        transport: Transport = Transport.streamable_http,
        tools: Sequence[str] | None = None,
        optional: bool = False,
        start_timeout: float | None = None,
        timeout: float | None = None,
    ) -> McpServer:
        """A server that already runs somewhere, by its URL.

        Args:
            name: Its name: lowercase letters, digits and ``-``.
            url: Its address, ``https`` unless it is on the machine CLIO runs on.
            headers: Sent with every request. A value may be a ``Secret``, which then is
                the whole value: ``Secret("Bearer " + token)``.
            transport: ``Transport.sse`` for a server that only speaks the older protocol.
            tools: See :meth:`stdio`, as for the arguments after it.
            optional: See :meth:`stdio`.
            start_timeout: See :meth:`stdio`.
            timeout: See :meth:`stdio`.

        Raises:
            AgentDefinitionError: What is wrong with the definition.
        """

        return cls(
            name,
            named("transport", transport, Transport).value,  # type: ignore[arg-type]
            url=url,
            values=_values(name, "headers", headers),
            **_common(name, tools, optional, start_timeout, timeout),
        )._checked()

    def _checked(self) -> McpServer:
        from clio_agent.plugins.manifest import validate_server  # noqa: PLC0415 - light, lazy

        # The server's own rules; the shipped files are not there yet, so any root will do.
        if problem := validate_server(Path("plugin"), self.name, self.entry(self.name)):
            raise _error(self.name, problem.partition(": ")[2])
        return self

    @property
    def secrets(self) -> dict[str, Secret]:
        """The secrets among its values, by the name of the header or variable."""

        return {key: value for key, value in self.values.items() if isinstance(value, Secret)}

    def entry(self, agent_id: str) -> dict[str, Any]:
        """Its ``mcp.json`` entry; a secret is a reference to the server's environment."""

        values = {
            key: f"${{{secret_variable(agent_id, self.name, key, value)}}}"
            if isinstance(value, Secret)
            else value
            for key, value in self.values.items()
        }
        if self.transport == "stdio":
            entry: dict[str, Any] = {"type": "stdio", "command": self.command}
            entry |= {"args": list(self.args)} if self.args else {}
            return entry | ({"env": values} if values else {})
        entry = {"type": self.transport, "url": self.url}
        return entry | ({"headers": values} if values else {})

    def limits(self) -> dict[str, Any]:
        """What the plugin's manifest says about it (``plugins/server_limits.py``)."""

        row: dict[str, Any] = {} if self.optional else {"required": True}
        if self.tools:
            row["offered_tools"] = list(self.tools)
        if self.start_timeout is not None:
            row["start_timeout_s"] = self.start_timeout
        if self.timeout is not None:
            row["timeout_s"] = self.timeout
        return row


def secret_variable(agent_id: str, server: str, key: str, secret: Secret) -> str:
    """The variable of CLIO's environment that holds a server's secret.

    ``Secret.env(NAME)`` keeps its name: a server the script starts has the script's
    environment. A value given in the script gets a name CLIO hides from the commands and
    code an agent runs (``CLIO_SECRET_``).
    """

    if secret.variable:
        return secret.variable
    text = f"CLIO_SECRET_SCRIPT_{agent_id}_{server}_{key}"
    return "".join(char if char.isalnum() else "_" for char in text).upper()


#: How a ``Secret`` prints.
_SHOWN_SECRET = re.compile(r"Secret(\.(env|vault|file))?\(")


def _hides_secret(value: object) -> bool:
    """Whether a text was made by formatting a ``Secret``, which gives its name, not it."""

    return isinstance(value, str) and _SHOWN_SECRET.search(value) is not None


def _values(name: str, where: str, given: Mapping[str, Any] | None) -> Mapping[str, str | Secret]:
    values: dict[str, str | Secret] = {}
    for key, value in (given or {}).items():
        if _hides_secret(value):
            raise _error(
                name,
                f"{where}[{key!r}] has a Secret inside other text, where only its name "
                'appears. Make the whole value the secret: Secret("Bearer " + token).',
            )
        if not isinstance(key, str) or not isinstance(value, str | PluginPath | Secret):
            raise _error(name, f"{where}[{key!r}] must be text or a Secret; got {value!r}")
        values[key] = value if isinstance(value, Secret) else str(value)
    return values


def _common(
    name: str,
    tools: Sequence[str] | None,
    optional: bool,
    start_timeout: float | None,
    timeout: float | None,
) -> dict[str, Any]:
    if tools is not None and (
        isinstance(tools, str) or not tools or not all(isinstance(t, str) and t for t in tools)
    ):
        raise _error(name, "tools must list the server's own tool names, or be left out")
    for label, seconds in (("start_timeout", start_timeout), ("timeout", timeout)):
        number = isinstance(seconds, int | float) and not isinstance(seconds, bool)
        if seconds is not None and not (number and seconds > 0):
            raise _error(name, f"{label} must be a number of seconds above 0; got {seconds!r}")
    if optional and start_timeout is not None:
        raise _error(
            name, "start_timeout limits the wait for a server the run needs; it is optional here"
        )
    return {
        "tools": tuple(tools or ()),
        "optional": optional,
        "start_timeout": start_timeout,
        "timeout": timeout,
    }


__all__ = ["McpServer", "PluginData", "PluginPath", "PluginRoot", "secret_variable"]
