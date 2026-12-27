"""Connector secrets (CN8): kept in CLIO's token vault.

Stored via :class:`~clio_agent.tools.mcp_durable_oauth.VaultTokenStorage`.
A connector's secrets sit under its own entry, keyed by the connector.
They are read only when a server is started or connected (:func:`fill`), are
never returned to the UI (a row says only whether one is set), and are written
into the person's ``mcp.yaml`` only as ``${need.<key>}`` placeholders.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.connectors.entries import PLACEHOLDER
from clio_agent.tools.mcp_durable_oauth import VaultTokenStorage

#: The store entry's server key: not a URL, so it never collides with a sign-in.
_SERVER_KEY = "clio-connector-secrets"


def _store(connector_id: str) -> VaultTokenStorage:
    return VaultTokenStorage(_SERVER_KEY, connection_id=connector_id)


def values(connector_id: str) -> dict[str, str]:
    """The connector's stored secrets by need key."""

    return _store(connector_id).secret_values()


def has(connector_id: str, key: str) -> bool:
    return bool(values(connector_id).get(key))


def save(connector_id: str, changes: Mapping[str, str | None]) -> None:
    """Store or (``None``/empty) forget secrets."""

    _store(connector_id).set_secret_values(dict(changes))


def forget(connector_id: str) -> None:
    save(connector_id, dict.fromkeys(values(connector_id)))


def fill(
    connector_id: str, mapping: Mapping[str, Any], *, over: Mapping[str, str] | None = None
) -> dict[str, str]:
    """``mapping`` (headers or env) with each ``${need.<key>}`` replaced by its secret.

    A missing secret becomes empty: the connector's state says what it needs, and a
    call waits for it (CN5) rather than a server starting with a placeholder. ``over``
    are a conversation's own secrets: each comes before the saved one of its key.
    """

    stored = {**values(connector_id), **(over or {})}
    return {
        str(key): PLACEHOLDER.sub(lambda match: stored.get(match.group(1), ""), str(value))
        for key, value in mapping.items()
    }
