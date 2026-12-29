"""The script plugin: what an agent class brings itself, packed to travel with it.

``instructions``, ``skills``, ``mcp``, ``subagents`` and its own ``peers`` are one plugin, named after the
agent and sent in its record (``content``; the server's side is
:mod:`clio_agent.plugins.script_content`). Each attribute's module in
:mod:`clio.definition` puts its part into a :class:`ScriptPlugin` through its ``content``
hook, and :func:`record` turns the result into the record's field. A class that brings
nothing sends no plugin.

:func:`before_sending` does what must happen on the server first: it installs the
marketplaces the class names. The secrets its MCP servers and peers take travel with each session
(:mod:`clio.run_inputs`); an agent that is a workflow's step has no session of its own, and
is refused when the server's environment lacks one.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from clio_agent.client.connection import ServerSetupError
from clio_agent.client.secret import Secret

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.mcp_server import McpServer
    from clio_agent.client.client import ClioClient
    from clio_agent.client.connection import Connection


class SecretNotDelivered(ServerSetupError):
    """The CLIO server cannot be given a secret that one of the agent's servers needs."""


class ScriptPlugin:
    """The files of one agent's script plugin, being put together."""

    def __init__(self, agent_id: str, owner: str) -> None:
        self.agent_id = agent_id
        #: The agent class, named in errors.
        self.owner = owner
        self.files: dict[str, str | dict[str, Any]] = {}
        #: What the manifest says about each MCP server.
        self.servers: dict[str, dict[str, Any]] = {}
        self._bytes = 0

    def add(self, path: str, data: str | bytes, *, executable: bool = False) -> None:
        """Add one file at ``path``.

        Raises:
            AgentDefinitionError: The path cannot be used, or the plugin gets too big.
        """

        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
        from clio_agent.plugins.upload_files import (  # noqa: PLC0415 - light, lazy
            MAX_BYTES,
            MAX_FILES,
            relative_path,
        )

        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._bytes += len(raw)
        if len(self.files) >= MAX_FILES or self._bytes > MAX_BYTES:
            raise AgentDefinitionError(
                f"What {self.owner} brings itself is more than {MAX_FILES} files or "
                f"{MAX_BYTES // 1024 // 1024} MiB (at {path}). Leave out what the agent does "
                "not need, or put it in a marketplace folder and use Marketplace.path."
            )
        try:
            name = relative_path(path)
        except ValueError as exc:
            raise AgentDefinitionError(
                f"{self.owner} cannot send {path!r}: not every system can store a file of that "
                "name. Rename it."
            ) from exc
        self.files[name] = _encoded(raw, executable)

    def add_tree(self, source: Path, to: str) -> None:
        """Add a file, or a folder with everything in it but caches and environments."""

        from clio_agent.plugins.package_files import package_files  # noqa: PLC0415 - light

        for path in [source] if source.is_file() else package_files(source):
            inside = path.relative_to(source).as_posix() if path != source else ""
            runs = os.name != "nt" and os.access(path, os.X_OK)
            self.add(f"{to}/{inside}".rstrip("/"), _read(path), executable=runs)


def _read(path: Path) -> bytes:
    from clio_agent.plugins.upload_files import MAX_BYTES  # noqa: PLC0415 - light

    with path.open("rb") as file:
        return file.read(MAX_BYTES + 1)  # enough to know that it is too big


def _encoded(raw: bytes, executable: bool) -> str | dict[str, Any]:
    if not executable:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    row: dict[str, Any] = {"base64": base64.b64encode(raw).decode("ascii")}
    return {**row, "executable": True} if executable else row


def record(cls: type) -> dict[str, Any]:
    """The ``content`` of ``cls``'s record: ``{"files": {...}}``; empty for nothing."""

    from clio import definition  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.manifest import NAMESPACE, PLUGIN_SCHEMA  # noqa: PLC0415 - lazy

    agent: Any = cls
    plugin = ScriptPlugin(str(agent.id), cls.__name__)
    for module in definition.modules():
        if hasattr(module, "content"):
            module.content(cls, plugin)
    if not plugin.files:
        return {}
    manifest: dict[str, Any] = {
        "$schema": PLUGIN_SCHEMA,
        "name": plugin.agent_id,
        "version": str(agent.version or "0.0.0"),
        "description": f"What the script that defines {agent.name or agent.id} brings itself.",
    }
    if plugin.servers:
        manifest["extensions"] = {NAMESPACE: {"servers": plugin.servers}}
    plugin.add("plugin.json", json.dumps(manifest, indent=2))
    return {"files": plugin.files}


# --------------------------------------------------------------------------- #
# before the agent is sent
# --------------------------------------------------------------------------- #


def _servers(cls: type) -> Iterator[McpServer]:
    from clio.definition import mcp  # noqa: PLC0415 - import cycle

    yield from mcp._servers(cls)


def server_secrets(cls: type[Agent]) -> Iterator[tuple[str, Secret]]:
    """The variable and the secret of each reference in the ``mcp.json`` that ``cls`` sends,
    and of each token its own peers take."""

    for use in secret_uses(cls):
        yield use.variable, use.secret


_WITH_SESSION: ContextVar[bool] = ContextVar("clio_secrets_with_session", default=False)


@contextmanager
def secrets_with_session() -> Iterator[None]:
    """What sends an agent here also sends its secrets with the session it makes
    (:mod:`clio.run_inputs`), so any server can be given them."""

    token = _WITH_SESSION.set(True)
    try:
        yield
    finally:
        _WITH_SESSION.reset(token)


class SecretUse(NamedTuple):
    """A secret something the script brings takes."""

    #: ``MCP server`` or ``peer``.
    kind: str
    #: Which one.
    name: str
    #: The header or variable it is, or ``auth``.
    key: str
    #: The variable of CLIO's that holds it.
    variable: str
    secret: Secret


def secret_uses(cls: type[Agent]) -> Iterator[SecretUse]:
    """Each secret that the MCP servers and the own peers of ``cls`` take."""

    from clio.mcp_server import secret_variable  # noqa: PLC0415 - import cycle
    from clio.peer import tokens  # noqa: PLC0415 - import cycle

    for server in _servers(cls):
        for key, secret in server.secrets.items():
            variable = secret_variable(str(cls.id), server.name, key, secret)
            yield SecretUse("MCP server", server.name, key, variable, secret)
    for peer, variable, secret in tokens(cls):
        yield SecretUse("peer", peer.__name__, "auth", variable, secret)


def server_env(cls: type[Agent]) -> dict[str, str]:
    """What a CLIO server started for ``cls`` needs in its environment. A secret that cannot
    be read is left out: :mod:`clio.setup_check` names it before the run."""

    return {name: secret.reveal() for name, secret in server_secrets(cls) if secret.available}


def before_sending(client: ClioClient, cls: type[Agent]) -> None:
    """Prepare the server for ``cls``, whose record is sent next.

    Raises:
        ServerSetupError: A marketplace the class names cannot be installed there, or a
            secret of a workflow's step cannot reach the server
            (:class:`SecretNotDelivered`).
    """

    from clio.marketplace.sources import install_named  # noqa: PLC0415 - import cycle

    install_named(client, cls)
    if _WITH_SESSION.get():
        return
    connection = client.connection
    for use in secret_uses(cls):
        if not _holds(connection, use.variable, use.secret.reveal()):
            raise SecretNotDelivered(_undelivered(cls, use, client))


def _holds(connection: Connection | None, name: str, value: str) -> bool:
    """Whether the server's environment has ``value`` as ``name``, as far as this script
    put it there: given when it started the server, or inherited from the script."""

    if connection is None or not connection.started:
        return False
    given = connection.server_env.get(name)
    return (given if given is not None else os.environ.get(name)) == value


def _undelivered(cls: type, use: SecretUse, client: ClioClient) -> str:
    started = client.connection is not None and client.connection.started
    why = (
        "this script started its CLIO server without it"
        if started
        else f"this script did not start the CLIO server at {client.options.base_url}"
    )
    return (
        f"{cls.__name__}'s {use.kind} {use.name!r} takes a Secret as {use.key!r}, and {why}, so "
        f"a workflow's step cannot be given it. Run {cls.__name__} itself, or give the "
        "workflow a server of its own: Local(isolated=True)."
    )


__all__ = [
    "ScriptPlugin",
    "SecretNotDelivered",
    "SecretUse",
    "before_sending",
    "record",
    "secret_uses",
    "secrets_with_session",
    "server_env",
    "server_secrets",
]
