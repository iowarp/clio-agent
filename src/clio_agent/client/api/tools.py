"""``client.tools``: the tools of the server, and the person's settings for them.

Two settings for each tool: its *permission* (run it, ask first, or refuse it) and its
*callers* (the model, code the model writes, or both). They are defaults for every
conversation; an agent's ``tool_policy`` sets them for a run.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row
from clio_agent.client.types import Tool

Permission = Literal["allow", "ask", "deny"]
Callers = Literal["direct", "code", "both"]


class _Unset(Enum):
    UNSET = "unset"


_UNSET = _Unset.UNSET


class ToolSetting(Row):
    """A tool, and how it is set."""

    name: str
    title: str = ""
    description: str = ""
    read_only: bool = False
    #: The person's choice, empty when they made none; ``plugin_permission`` is what
    #: applies then.
    permission: str = ""
    plugin_permission: str = ""
    #: What applies: the person's choice, else the plugin's.
    callers: str = ""


class ToolSettings(Row):
    """The tools of a plugin or of an MCP server."""

    tools: list[ToolSetting] = Field(default_factory=list)
    #: The plugin's servers whose tools are not known yet.
    servers_not_loaded: list[Any] = Field(default_factory=list)
    server_errors: dict[str, Any] = Field(default_factory=dict)


class Tools(Namespace):
    """The tools of the server. ``client.tools()`` lists them too."""

    def __call__(self) -> list[Tool]:
        """Every tool the server has loaded."""

        return self.list()

    def list(self) -> list[Tool]:
        """Every tool the server has loaded."""

        return [Tool.model_validate(row) for row in self._get("/v1/tools").get("tools") or []]

    def settings(
        self, plugin: str | None = None, *, server: str | None = None, refresh: bool = False
    ) -> ToolSettings:
        """The tools of a plugin (``clio/shell``) or of a saved MCP server, with their
        settings. ``refresh`` asks its servers again."""

        if (plugin is None) == (server is None):
            raise TypeError("tools.settings() needs a plugin's ref or server=<name>, one of them")
        params = {"ref": plugin} if plugin is not None else {"server": server or ""}
        if refresh:
            params["refresh"] = "true"
        response = self._client._request(
            "GET", "/v1/settings/tools", params=params, timeout=LONG_REQUEST_S
        )
        return ToolSettings.model_validate(response.json())

    def set(
        self,
        tools: str | Sequence[str],
        *,
        permission: Permission | None | _Unset = _UNSET,
        callers: Callers | None | _Unset = _UNSET,
    ) -> None:
        """Set tools, by name, for every workspace.

        Only what is given changes; ``None`` goes back to the plugin's own setting. A
        rule for one workspace, path or conversation is ``client.policies.add``.
        """

        if permission is _UNSET and callers is _UNSET:
            raise TypeError("tools.set() needs permission= or callers=")
        body: dict[str, Any] = {"tools": [tools] if isinstance(tools, str) else [*tools]}
        if permission is not _UNSET:
            body["permission"] = permission
        if callers is not _UNSET:
            body["callers"] = callers
        self._send("PUT", "/v1/settings/tools", body)


__all__ = ["ToolSetting", "ToolSettings", "Tools"]
