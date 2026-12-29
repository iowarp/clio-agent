"""Serving an agent over ACP: the script is a program an editor starts and talks to.

This module is what a script imports; :mod:`clio.serve.acp_server` has the server and loads
the protocol's own SDK, ``agent-client-protocol``, when something is served.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.serve.acp_server import Server


@dataclass(frozen=True)
class ACP:
    """Serve an agent over ACP, on this process's stdin and stdout.

    A client such as an editor starts the script as a program. Its folder is the agent's
    workspace, and its person answers the agent.
    """

    def _server(self, agent: Agent, settings: dict[str, Any]) -> Server:
        from clio.serve.acp_server import Server  # noqa: PLC0415 - it loads the protocol's SDK

        return Server(agent, settings)


__all__ = ["ACP"]
