"""Secrets a script gave one conversation: held in memory, never stored.

A script names a key for its own run: a plugin's token, a variable one of its MCP
servers reads, the key of its model. ``POST /v1/sessions`` brings them in ``inputs``
(:mod:`clio_agent.gact.session_inputs`), and they are kept here for the root session's
tree until it is deleted or the server stops. No session record, definition, log line or
event has them: what is recorded is that they were given, by name.

Readers:

* a server's declaration carries the tree's :attr:`Held.token` under :data:`RUN_KEY`, a
  random name that says nothing about the values. :mod:`clio_agent.tools.mcp_config` looks
  the values up when it builds the server's launch (:func:`environment`, :func:`connector`);
* :mod:`clio_agent.providers.credentials` asks for the model key of the conversation in
  context, which comes before any saved one.

This module imports nothing from the rest of the server, so any layer may read it.
"""

from __future__ import annotations

import os
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

#: The key of a gateway declaration that names whose secrets its server starts with.
RUN_KEY = "run_secrets"


@dataclass(frozen=True)
class Held:
    """What one session tree was given."""

    #: A random name for this set of values; a changed set has another one.
    token: str
    #: Connector id -> need key -> secret.
    connectors: Mapping[str, Mapping[str, str]] = field(default_factory=dict, repr=False)
    #: Variable -> value, for ``${VAR}`` in a plugin server's configuration.
    environment: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: Provider id -> key.
    model_keys: Mapping[str, str] = field(default_factory=dict, repr=False)

    @property
    def for_servers(self) -> bool:
        """Whether a server of the conversation may start with one of them."""

        return bool(self.connectors or self.environment)


_LOCK = threading.Lock()
_HELD: dict[str, Held] = {}


def hold(
    root: str,
    *,
    connectors: Mapping[str, Mapping[str, str]] | None = None,
    environment: Mapping[str, str] | None = None,
    model_keys: Mapping[str, str] | None = None,
) -> None:
    """Keep these for the tree of session ``root``, over what it already has.

    The token stays while the servers' values stay, so giving the same ones again does
    not restart a server.
    """

    with _LOCK:
        now = _HELD.get(root) or Held(secrets.token_hex(8))
        merged = {key: dict(value) for key, value in now.connectors.items()}
        for connector_id, values in (connectors or {}).items():
            merged[connector_id] = {**merged.get(connector_id, {}), **values}
        variables = {**now.environment, **(environment or {})}
        changed = merged != now.connectors or variables != now.environment
        held = replace(
            now,
            token=secrets.token_hex(8) if changed else now.token,
            connectors={key: value for key, value in merged.items() if value},
            environment=variables,
            model_keys={**now.model_keys, **(model_keys or {})},
        )
        if held.for_servers or held.model_keys:
            _HELD[root] = held


def held(root: str) -> Held | None:
    """What the tree of session ``root`` was given, or ``None``."""

    with _LOCK:
        return _HELD.get(root)


def forget(root: str) -> None:
    """Drop what session ``root`` was given."""

    with _LOCK:
        _HELD.pop(root, None)


def _named(token: str) -> Held | None:
    if not token:
        return None
    with _LOCK:
        return next((row for row in _HELD.values() if row.token == token), None)


def environment(token: str) -> dict[str, str] | None:
    """The process environment with the variables of ``token``'s set over it.

    ``None`` when it has none: the plain environment applies.
    """

    row = _named(token)
    return {**os.environ, **row.environment} if row is not None and row.environment else None


def connector(token: str, connector_id: str) -> dict[str, str]:
    """The secrets of ``connector_id`` in ``token``'s set, by need key."""

    row = _named(token)
    return dict(row.connectors.get(connector_id, {})) if row is not None else {}


__all__ = ["RUN_KEY", "Held", "connector", "environment", "forget", "held", "hold"]
