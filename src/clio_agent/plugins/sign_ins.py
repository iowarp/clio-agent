"""Whether what a plugin's sign-ins need is there: the state the app and a script act on."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from clio_schemas.vault import Upkeep
from pydantic import BaseModel, ConfigDict

from clio_agent.plugins.card import sign_in_lines
from clio_agent.plugins.declaration import Connection, PluginDeclaration, SignInPart
from clio_agent.plugins.plugin_secrets import plugin_secret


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
    """One sign-in of an installed plugin, without its value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    title: str = ""
    description: str = ""
    #: The person's saved connection; ``None``: a secret of the plugin's own.
    connection: Connection | None = None
    connection_title: str = ""
    hosts: tuple[str, ...]
    #: The plugin's views read from the hosts with it too.
    views: bool = False
    state: SignInState


def sign_in_rows(marketplace: str, declaration: PluginDeclaration) -> tuple[SignInRow, ...]:
    """The sign-ins of a plugin with their states. It reads the vault and asks no service."""

    lines = {line.name: line for line in sign_in_lines(declaration)}
    return tuple(
        SignInRow(
            name=part.name,
            title=part.title,
            description=part.description,
            connection=part.connection,
            connection_title=lines[part.name].connection_title,
            hosts=part.hosts,
            views=lines[part.name].views,
            state=_state(marketplace, declaration.id, part),
        )
        for part in declaration.of(SignInPart)
    )


def _state(marketplace: str, plugin: str, part: SignInPart) -> SignInState:
    from clio_agent.vault import get_vault  # noqa: PLC0415

    if part.connection is None:
        given = plugin_secret(marketplace, plugin, part.name)
        return SignInState.ready if given else SignInState.needs_secret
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


__all__ = ["SignInRow", "SignInState", "sign_in_rows"]
