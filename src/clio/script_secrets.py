"""What must be on the server before a script's agent is sent there.

:func:`before_sending` installs the marketplaces the class names, and sees that the secrets
its MCP servers and peers take can reach the server. They travel with each session
(:mod:`clio.run_inputs`), never in the agent's record (:mod:`clio.script_content`); an agent
that is a workflow's step has no session of its own, and is refused when the server's
environment lacks one.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, NamedTuple

from clio.definition import mcp
from clio.marketplace.sources import install_named
from clio.mcp_server import secret_variable
from clio.peer import tokens, variables
from clio.script_content import plugin_classes
from clio.secret import Secret
from clio_agent.client.connection import ServerSetupError

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient
    from clio_agent.client.connection import Connection


class SecretNotDelivered(ServerSetupError):
    """The CLIO server cannot be given a secret that one of the agent's servers needs."""


# --------------------------------------------------------------------------- #
# before the agent is sent
# --------------------------------------------------------------------------- #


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
    """Each secret that the MCP servers and the own peers of ``cls``, and of the plugin
    classes it lists, take."""

    owners: list[tuple[str, type]] = [(str(cls.id), cls)]
    owners += [(plugin.id, plugin) for plugin in plugin_classes(cls).values()]
    for owner_id, owner in owners:
        for server in mcp._servers(owner):
            for key, secret in server.secrets.items():
                variable = secret_variable(owner_id, server.name, key, secret)
                yield SecretUse("MCP server", server.name, key, variable, secret)
    for peer, variable, secret in tokens(cls):
        yield SecretUse("peer", peer.__name__, "auth", variable, secret)
    for peer, name in variables(cls):
        yield SecretUse("peer", peer.__name__, name, name, Secret.env(name))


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
    "SecretNotDelivered",
    "SecretUse",
    "before_sending",
    "secret_uses",
    "secrets_with_session",
    "server_env",
    "server_secrets",
]
