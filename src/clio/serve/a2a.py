"""Serving an agent over A2A: an HTTP server in the script's process, with an agent card.

One context (``contextId``) is one conversation of the agent, kept for later messages that
name it, also after the script was started again. A message is a task, which works in the
background: a caller may wait for it, stream it, come back for it or cancel it. A question
the agent asks pauses its task (``input-required``) until the next message that names the
task, which is the answer.

This module is what a script writes. The server, :mod:`clio.serve.a2a_server`, is built on
the protocol's own SDK and loaded when an agent is served.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from clio_agent.client.secret import Secret

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.serve.a2a_server import Server

_SKILL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def is_loopback(host: str) -> bool:
    """Whether ``host``, a name or an address, is this machine itself."""

    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class A2ASkill:
    """Something the agent can do, as its card lists it for a caller that chooses an agent.

    Attributes:
        id: Its id, which a caller may require.
        description: What it does, for whoever decides to call the agent.
        name: Its name. Default: the id.
        tags: Words to find it by. Default: the id.
        examples: Messages it is for.
    """

    id: str
    description: str
    name: str = ""
    tags: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _SKILL_ID.fullmatch(self.id):
            raise ValueError(
                f"A2ASkill(id=...) is letters, digits, '.', '_' and '-'; got {self.id!r}"
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError(f"A2ASkill({self.id!r}) needs a description of what it does")
        for name in ("tags", "examples"):
            if isinstance(getattr(self, name), str):
                raise TypeError(f"A2ASkill({name}=...) takes a list of texts")


@dataclass(frozen=True, kw_only=True)
class A2A:
    """Serve an agent over A2A, at an address with an agent card.

    Attributes:
        port: The port to listen on; ``0`` takes a free one (``serving.url`` says which).
        host: The address to listen on. Default: this machine only.
        token: What every request must carry as its bearer token.
        open: Answer anyone who reaches the address, without a token.
        name: The card's name. Default: the agent's.
        description: What the card says of the agent. Default: the agent's docstring.
        skills: What the card says the agent can do. Default: one skill, the agent itself.
        public_url: The address callers use, when it is not this one (behind a proxy).

    Raises:
        ValueError: Others can reach the address, and there is neither a token nor
            ``open=True``.
    """

    port: int
    host: str = "127.0.0.1"
    token: Secret | str | None = field(default=None, repr=False)
    open: bool = False
    name: str = ""
    description: str = ""
    skills: Sequence[A2ASkill] = ()
    public_url: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise TypeError(f"A2A(port=...) takes a number; got {self.port!r}")
        if not 0 <= self.port <= 65535:
            raise ValueError(f"A2A(port=...) is from 0 to 65535; got {self.port}")
        if self.token is not None and not isinstance(self.token, Secret | str):
            raise TypeError('A2A(token=...) takes a Secret, such as Secret.env("AGENT_TOKEN")')
        if isinstance(self.token, str):  # refuses an empty one
            object.__setattr__(self, "token", Secret(self.token))
        if not isinstance(self.open, bool):
            raise TypeError(f"A2A(open=...) is True or False; got {self.open!r}")
        if self.token is not None and self.open:
            raise ValueError("A2A(open=True) answers anyone, so it takes no token=")
        if any(not isinstance(skill, A2ASkill) for skill in self.skills):
            raise TypeError("A2A(skills=...) takes a list of A2ASkill(id, description)")
        ids = [skill.id for skill in self.skills]
        if twice := sorted({skill for skill in ids if ids.count(skill) > 1}):
            raise ValueError(f"A2A(skills=...) has two skills with the id {twice[0]!r}")
        if self.public_url:
            parts = urlsplit(self.public_url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"A2A(public_url=...) is an http(s) URL; got {self.public_url!r}")
            if parts.query or parts.fragment or parts.username or parts.password:
                raise ValueError("A2A(public_url=...) has an address and a path, nothing more")
        reached = [
            where
            for where in (self.host, urlsplit(self.public_url).hostname or "")
            if where and not is_loopback(where)
        ]
        if reached and self.token is None and not self.open:
            raise ValueError(
                f"A2A would let anyone who can reach {reached[0]} run this agent. Give "
                'token=Secret.env("AGENT_TOKEN"), which a caller must send, or say open=True.'
            )

    def _server(self, agent: Agent, settings: dict[str, Any]) -> Server:
        from clio.serve.a2a_server import Server  # noqa: PLC0415 - it loads the protocol's SDK

        return Server(self, agent, settings)


__all__ = ["A2A", "A2ASkill"]
