"""Where an A2A peer is, and the header it is sent.

The address and token of a peer the server knows are under ``peers`` in the user's
configuration, by :func:`clio_agent.plugins.person_peers.setting_name`, written by hand or by the app (:mod:`clio_agent.plugins.person_peers`). A
script's own peer has its address in its declaration and its token in the session's inputs
(:mod:`.script_peers`). Either way a token is sent only over HTTPS, or to this machine.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from clio.external import card_problem
from clio_agent.plugins import person_peers

_BEARER_ENV = "CLIO_PEER_"


@dataclass(frozen=True)
class Address:
    """An A2A peer's address, or why it cannot be used."""

    url: str = ""
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: Why its token cannot be sent; empty when there is none, or it can.
    problem: str = ""


def with_token(url: str, token: str, *, missing: str) -> Address:
    """``url`` with ``token`` as its bearer; ``missing`` says why there is none."""

    if card_problem(url, with_token=True) and not card_problem(url):
        return Address(url, problem="Peer authentication requires HTTPS outside loopback")
    token = token.strip()
    if not token or not token.isprintable() or not token.isascii():
        return Address(url, problem=missing)
    return Address(url, {"Authorization": f"Bearer {token}"})


def configured(setting: str) -> Address:
    """What the entry ``setting`` of ``peers`` in the user's configuration says."""

    entry = person_peers.entries().get(setting)
    if not isinstance(entry, Mapping):
        return Address()
    card = entry.get("card")
    url = card.strip() if isinstance(card, str) and not card_problem(card) else ""
    if "auth" not in entry:
        return Address(url)
    auth: Any = entry["auth"] if isinstance(entry["auth"], Mapping) else {}
    missing = "The configured peer credential is unavailable"
    if auth.get("bearer_vault") is True:
        return with_token(url, person_peers.token(setting), missing=missing)
    key = auth.get("bearer_env")
    if not isinstance(key, str) or not key.startswith(_BEARER_ENV) or not key.isidentifier():
        return Address(
            url,
            problem="Unsupported peer auth: configure auth.bearer_env with a CLIO_PEER_ variable",
        )
    return with_token(url, os.environ.get(key, ""), missing=missing)


def unset(setting: str) -> str:
    """What to do about a peer without an address."""

    return f"Set its address in Settings, or as peers.{setting}.card in the user config"


__all__ = ["Address", "configured", "unset", "with_token"]
