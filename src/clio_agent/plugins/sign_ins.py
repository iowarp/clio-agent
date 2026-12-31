"""Whether the sign-ins and secrets a plugin needs are there: the state the app and a script
act on.

A plugin's code uses a sign-in through ``host.web`` and never has it. A secret of one of its
MCP servers is given to that server. Both are the person's to give, by name, once per plugin."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum

from clio_schemas.vault import Upkeep
from pydantic import BaseModel, ConfigDict

from clio_agent.plugins.card import sign_in_lines
from clio_agent.plugins.declaration import (
    Connection,
    McpServerPart,
    PeerPart,
    PeerProtocol,
    PluginDeclaration,
    SignInPart,
)
from clio_agent.plugins.plugin_secrets import plugin_secret
from clio_agent.plugins.server_variables import takes


class SignInState(StrEnum):
    """What a sign-in of a plugin lacks."""

    ready = "ready"
    #: The person has not saved the connection.
    needs_sign_in = "needs_sign_in"
    #: The saved connection ended, or its service refused it.
    needs_sign_in_again = "needs_sign_in_again"
    #: The person has not given the plugin's own secret.
    needs_secret = "needs_secret"


class SignInRow(BaseModel):
    """One sign-in of an installed plugin, or secret of its MCP servers, without its value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    title: str = ""
    description: str = ""
    #: The person's saved connection; ``None``: a secret of the plugin's own.
    connection: Connection | None = None
    connection_title: str = ""
    #: Where it is sent; empty for one that only a program on this computer is given.
    hosts: tuple[str, ...]
    #: The plugin's MCP servers, and the programs it hands work to, that are given it.
    #: Empty: only CLIO uses it.
    servers: tuple[str, ...] = ()
    #: The plugin works without it.
    optional: bool = False
    #: The plugin's views read from the hosts with it too.
    views: bool = False
    state: SignInState


def sign_in_rows(marketplace: str, declaration: PluginDeclaration) -> tuple[SignInRow, ...]:
    """The sign-ins of a plugin and the secrets of its servers, with their states. It reads the
    vault and asks no service.

    A secret of a server that is called like a sign-in of the plugin's own is the same secret.
    """

    servers = _held_secrets(declaration)
    lines = {line.name: line for line in sign_in_lines(declaration)}
    rows = []
    for part in declaration.of(SignInPart):
        holders = servers.pop(part.name, ()) if part.connection is None else ()
        rows.append(
            SignInRow(
                name=part.name,
                title=part.title,
                description=part.description,
                connection=part.connection,
                connection_title=lines[part.name].connection_title,
                hosts=tuple(dict.fromkeys((*part.hosts, *_hosts(holders)))),
                servers=tuple(holder.name for holder in holders),
                views=lines[part.name].views,
                state=_state(marketplace, declaration.id, part),
            )
        )
    for name, holders in servers.items():
        rows.append(
            SignInRow(
                name=name,
                hosts=_hosts(holders),
                servers=tuple(holder.name for holder in holders),
                optional=not any(_required(holder, name) for holder in holders),
                state=_given(marketplace, declaration.id, name),
            )
        )
    return tuple(rows)


def asked_later(marketplace: str, declaration: PluginDeclaration) -> str:
    """What the model reads of the sign-ins the plugin's code needs and the person has not given:
    CLIO asks for them itself (:mod:`clio_agent.plugin_host.key_question`). Empty: none lacks."""

    own = {part.name for part in declaration.of(SignInPart)}
    lacks = [
        row.title or f"{row.connection_title} sign-in"
        for row in sign_in_rows(marketplace, declaration)
        if row.name in own and row.state is not SignInState.ready
    ]
    if not lacks:
        return ""
    return (
        f"The person has not given its {', '.join(lacks)} yet. CLIO asks them for it by itself when "
        "the plugin first needs it: do not ask for it in the conversation, and send them to no page."
    )


#: What of a plugin is given a secret's value: a server, or a program that is a peer. An A2A
#: peer's address and token are the person's to set for that peer.
type _Holder = McpServerPart | PeerPart


def _held_secrets(declaration: PluginDeclaration) -> dict[str, tuple[_Holder, ...]]:
    programs = [part for part in declaration.of(PeerPart) if part.protocol is PeerProtocol.acp]
    found: dict[str, tuple[_Holder, ...]] = {}
    holders: tuple[_Holder, ...] = (*declaration.of(McpServerPart), *programs)
    for holder in holders:
        for name in holder.secrets:
            found[name] = (*found.get(name, ()), holder)
    return found


def secret_names(declaration: PluginDeclaration) -> frozenset[str]:
    """The secrets the person gives for the plugin's servers and programs."""

    return frozenset(_held_secrets(declaration))


def _required(holder: _Holder, name: str) -> bool:
    return isinstance(holder, PeerPart) or takes(holder.entry, name)


def _hosts(holders: Iterable[_Holder]) -> tuple[str, ...]:
    servers = [holder for holder in holders if isinstance(holder, McpServerPart)]
    return tuple(dict.fromkeys(server.host for server in servers if server.host))


def _given(marketplace: str, plugin: str, name: str) -> SignInState:
    given = plugin_secret(marketplace, plugin, name)
    return SignInState.ready if given else SignInState.needs_secret


def _state(marketplace: str, plugin: str, part: SignInPart) -> SignInState:
    from clio_agent.vault import get_vault  # noqa: PLC0415

    if part.connection is None:
        return _given(marketplace, plugin, part.name)
    saved = get_vault().list(provider=part.connection, include_external=True)
    if not saved:
        return SignInState.needs_sign_in
    now = datetime.now(UTC)
    for info in saved:
        ended = info.expires_at is not None and _moment(info.expires_at) <= now
        if info.upkeep == Upkeep.ITSELF or not (ended or info.rejected_at):
            return SignInState.ready
    return SignInState.needs_sign_in_again


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


__all__ = ["SignInRow", "SignInState", "asked_later", "secret_names", "sign_in_rows"]
