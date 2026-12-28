"""The rest of the server, from a script: one typed namespace per area.

:class:`ServerAPI` gives a client its namespaces::

    with clio.connect(on=Local()) as client:
        for account in client.models.list():
            print(account.provider, [m.id for m in account.models])
        client.policies.add(tool="shell_bash", action="deny", workspace="*")

They are written by hand over the routes a script has a use for. ``client.request`` reaches
any other route. Each namespace is a module here; its rows are models that keep a field a
newer server adds.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from typing import TYPE_CHECKING, Any, cast

import httpx

from clio_agent.client.api._base import CannotChange
from clio_agent.client.api._request import request
from clio_agent.client.api.artifacts import Artifacts
from clio_agent.client.api.auth import Auth
from clio_agent.client.api.compute import Compute
from clio_agent.client.api.connectors import Connectors
from clio_agent.client.api.interactions import Interactions
from clio_agent.client.api.mcp import Mcp
from clio_agent.client.api.memory import Memory
from clio_agent.client.api.models import Models
from clio_agent.client.api.peers import Peers
from clio_agent.client.api.plugins import Agents, Marketplaces, Plugins
from clio_agent.client.api.policies import Policies
from clio_agent.client.api.schedules import Schedules, schedule
from clio_agent.client.api.sources import Sources
from clio_agent.client.api.tasks import (
    TaskRefused,
    Tasks,
    cancel_task,
    pause_task,
    resume_task,
)
from clio_agent.client.api.telemetry import ServerHealth, Telemetry
from clio_agent.client.api.tools import Tools

if TYPE_CHECKING:
    from clio_agent.client.api.messages import Messages
    from clio_agent.client.api.sessions import Sessions
    from clio_agent.client.api.workspaces import Workspaces
    from clio_agent.client.client import ClioClient

#: The names :class:`ServerAPI` gives a client.
NAMESPACES = (
    "agents",
    "artifacts",
    "auth",
    "compute",
    "connectors",
    "health",
    "interactions",
    "marketplaces",
    "mcp",
    "memory",
    "messages",
    "models",
    "peers",
    "plugins",
    "policies",
    "schedules",
    "sessions",
    "sources",
    "tasks",
    "telemetry",
    "tools",
    "workspaces",
)


class ServerAPI:
    """The namespaces of a :class:`~clio_agent.client.client.ClioClient`, which has this
    as a base. Each is made when it is first used."""

    @property
    def _self(self) -> ClioClient:
        return cast("ClioClient", self)

    @cached_property
    def sessions(self) -> Sessions:
        """Conversations: find, move, copy, share, and all of ``SessionsAPI``."""

        from clio_agent.client.api.sessions import Sessions  # noqa: PLC0415 - loads client.py

        return Sessions(self._self)

    @cached_property
    def messages(self) -> Messages:
        """The messages of a conversation, and its queue."""

        from clio_agent.client.api.messages import Messages  # noqa: PLC0415 - loads client.py

        return Messages(self._self)

    @cached_property
    def workspaces(self) -> Workspaces:
        """Workspaces, their files and grants."""

        from clio_agent.client.api.workspaces import Workspaces  # noqa: PLC0415 - as above

        return Workspaces(self._self)

    @cached_property
    def artifacts(self) -> Artifacts:
        """The files agents made."""

        return Artifacts(self._self)

    @cached_property
    def tasks(self) -> Tasks:
        """The work under way and done."""

        return Tasks(self._self)

    @cached_property
    def schedules(self) -> Schedules:
        """Messages sent later."""

        return Schedules(self._self)

    @cached_property
    def agents(self) -> Agents:
        """The agents the server can run; called, the list of them."""

        return Agents(self._self)

    @cached_property
    def peers(self) -> Peers:
        """The external agents, and the work of their conversations."""

        return Peers(self._self)

    @cached_property
    def plugins(self) -> Plugins:
        """The installed plugins."""

        return Plugins(self._self)

    @cached_property
    def marketplaces(self) -> Marketplaces:
        """Where plugins and agents come from."""

        return Marketplaces(self._self)

    @cached_property
    def models(self) -> Models:
        """Accounts, their models, and the helper models."""

        return Models(self._self)

    @cached_property
    def auth(self) -> Auth:
        """Sign-ins and the vault."""

        return Auth(self._self)

    @cached_property
    def connectors(self) -> Connectors:
        """Outside services."""

        return Connectors(self._self)

    @cached_property
    def mcp(self) -> Mcp:
        """MCP servers."""

        return Mcp(self._self)

    @cached_property
    def sources(self) -> Sources:
        """The data attached to a workspace."""

        return Sources(self._self)

    @cached_property
    def compute(self) -> Compute:
        """Clusters and their jobs."""

        return Compute(self._self)

    @cached_property
    def policies(self) -> Policies:
        """Permission rules."""

        return Policies(self._self)

    @cached_property
    def tools(self) -> Tools:
        """Tools and their settings; called, the list of tools."""

        return Tools(self._self)

    @cached_property
    def memory(self) -> Memory:
        """What CLIO remembers."""

        return Memory(self._self)

    @cached_property
    def telemetry(self) -> Telemetry:
        """Figures about the server's turns."""

        return Telemetry(self._self)

    @cached_property
    def health(self) -> ServerHealth:
        """How the server is; called, its health."""

        return ServerHealth(self._self)

    @cached_property
    def interactions(self) -> Interactions:
        """What waits for a person."""

        return Interactions(self._self)

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any | None = None,
        params: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        """Send a request to any route of the server, with this client's sign-in, retries
        and typed errors. The arguments are those of :func:`request`."""

        return request(
            self._self,
            method,
            path,
            json=json,
            params=params,
            content=content,
            headers=headers,
            timeout=timeout,
        )


__all__ = [
    "NAMESPACES",
    "CannotChange",
    "ServerAPI",
    "TaskRefused",
    "cancel_task",
    "pause_task",
    "request",
    "resume_task",
    "schedule",
]
