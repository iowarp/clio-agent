"""``client.plugins``, ``client.marketplaces`` and ``client.agents``: what is installed.

A marketplace is a folder or repository of plugins and agents. Installing one does not
trust it: until :meth:`Marketplaces.trust`, its plugins are listed with ``trusted`` false
and none of their code is loaded. An agent is a selection of plugins, by its ref: ``clio/standard``.
"""

from __future__ import annotations

import builtins
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.api.models import model_choice, model_name
from clio_agent.client.types import AgentInfo


class PluginInfo(Row):
    """An installed plugin, and what it brings."""

    id: str
    #: ``<marketplace>/<id>``.
    ref: str = ""
    title: str = ""
    version: str = ""
    description: str = ""
    marketplace: str = ""
    requires: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    subagents: list[str] = Field(default_factory=list)
    #: Its code may be loaded.
    trusted: bool = False
    #: A newer version, held back because its code changed since it was trusted.
    pending_trust: bool = False
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


class PluginFiles(Row):
    """A plugin and its files, as installed."""

    plugin: PluginInfo
    #: Each file's ``path``, ``text``, ``bytes`` and ``sha256``.
    files: list[dict[str, Any]] = Field(default_factory=list)
    #: Not every file is here; ``reason`` says why.
    incomplete: bool = False
    reason: str = ""


class PluginSetting(Row):
    """A value the person can set for a plugin."""

    name: str
    title: str = ""
    description: str = ""
    default: bool | int | float | str = ""
    value: bool | int | float | str = ""
    #: The person set it; else ``value`` is the default.
    set: bool = False


class PluginRole(Row):
    """A job a plugin has a model for."""

    name: str
    title: str = ""
    description: str = ""
    #: ``classifier`` for one that answers with a label, else ``text``.
    kind: str = ""
    #: What the plugin suggests.
    prefers: dict[str, Any] = Field(default_factory=dict)
    #: The model the person chose, as ``<account>/<model>``. ``None``: the one the plugin
    #: suggests, else the conversation's.
    model: str | None = None


class PluginSettings(Row):
    """What the person can choose for a plugin, and what it is now."""

    settings: list[PluginSetting] = Field(default_factory=list)
    roles: list[PluginRole] = Field(default_factory=list)


class Marketplace(Row):
    """An installed marketplace."""

    name: str
    source: str = ""
    #: The branch or tag it follows.
    ref: str = ""
    commit: str = ""
    #: It stays at its commit when newer ones appear.
    pinned: bool = False
    trusted: bool = False
    default: bool = False
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


class MarketplaceChange(Row):
    """What installing, trusting or updating a marketplace left in place."""

    marketplace: str = ""
    trusted: bool = False
    #: The plugins that are installed; ``trusted`` says whether their code is loaded.
    plugins: list[str] = Field(default_factory=list)
    #: Those an update holds back, because their code changed since it was trusted.
    pending_trust: list[str] = Field(default_factory=list)
    agents: list[Any] = Field(default_factory=list)
    #: What was left out, and why.
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)


class MarketplaceUpdate(Row):
    """Whether a marketplace has a newer version."""

    name: str
    #: ``current``, ``update_available``, ``local``, ...
    status: str = ""
    update_available: bool = False
    installed_commit: str = ""
    remote_commit: str = ""
    message: str = ""
    error: str = ""


class Resolution(Row):
    """An agent with everything it would run with."""

    agent: dict[str, Any] = Field(default_factory=dict)
    plugins: list[dict[str, Any]] = Field(default_factory=list)
    #: The names of the tools it carries.
    tool_names: list[str] = Field(default_factory=list)
    skills: list[dict[str, Any]] = Field(default_factory=list)
    subagents: list[dict[str, Any]] = Field(default_factory=list)
    #: Its system prompt, whole (``text``) and by ``sections``.
    prompt: dict[str, Any] = Field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def plugin_ids(self) -> list[str]:
        """The ids of its plugins."""

        return [str(row.get("id") or "") for row in self.plugins]


class Marketplaces(Namespace):
    """The installed marketplaces."""

    def list(self) -> list[Marketplace]:
        """Every installed marketplace."""

        body = self._get("/v1/plugins/marketplaces")
        return [Marketplace.model_validate(row) for row in body.get("marketplaces") or []]

    def install(
        self,
        source: str | os.PathLike[str],
        *,
        ref: str | None = None,
        commit: str | None = None,
        name: str | None = None,
        trust: bool = False,
    ) -> MarketplaceChange:
        """Install a marketplace, or a single plugin.

        Args:
            source: A repository (``github.com/acme/lab-plugins``), or a folder on the
                server's machine. A folder that exists here is sent as its full path.
            ref: The branch or tag to follow.
            commit: The exact commit to install.
            name: The name to install it under, instead of its own.
            trust: Trust its code too. :meth:`review` shows what that code is.

        Raises:
            InvalidRequestError: ``source_unavailable``, ``marketplace_invalid``,
                ``marketplace_name_reserved``, ...
        """

        text = os.fspath(source)
        folder = Path(text).expanduser()
        if folder.is_dir():
            text = str(folder.resolve())
        body = given(source=text, ref=ref, commit=commit, name=name)
        answer = self._send("POST", "/v1/plugins/marketplaces", body, timeout=LONG_REQUEST_S)
        installed = MarketplaceChange.model_validate(answer)
        return self.trust(installed.marketplace) if trust else installed

    def review(self, name: str) -> dict[str, Any]:
        """What a marketplace, or an installed plugin, would run once trusted."""

        return dict(self._get(f"/v1/plugins/{segment(name)}/review"))

    def trust(self, name: str) -> MarketplaceChange:
        """Trust the code a marketplace has now, so its plugins and agents can be used."""

        return MarketplaceChange.model_validate(
            self._send("POST", f"{_market(name)}/trust", timeout=LONG_REQUEST_S)
        )

    def updates(self, name: str | None = None) -> builtins.list[MarketplaceUpdate]:
        """Whether marketplaces, or this one, have newer versions."""

        response = self._client._request(
            "GET",
            "/v1/plugins/marketplaces/updates",
            params={"name": name} if name else None,
            timeout=LONG_REQUEST_S,
        )
        rows = response.json().get("marketplaces") or []
        return [MarketplaceUpdate.model_validate(row) for row in rows]

    def update(self, name: str) -> dict[str, Any]:
        """Install the newest version it follows. ``updated`` says whether it changed."""

        return dict(self._send("POST", f"{_market(name)}/update", timeout=LONG_REQUEST_S))

    def pin(self, name: str) -> Marketplace:
        """Keep it at the commit it has."""

        return self._configure(name, pinned=True)

    def follow(self, name: str, ref: str | None = None) -> Marketplace:
        """Follow a branch or tag, or the one it follows already, and unpin it.
        :meth:`update` then installs its newest commit."""

        return self._configure(name, pinned=False, ref=ref)

    def uninstall(self, name: str) -> None:
        """Remove a marketplace, its plugins and its agents."""

        self._send("DELETE", _market(name))

    def _configure(self, name: str, **changes: Any) -> Marketplace:
        return Marketplace.model_validate(
            self._send("PATCH", _market(name), given(**changes))["marketplace"]
        )


class Plugins(Namespace):
    """The installed plugins."""

    def list(self, *, marketplace: str | None = None) -> list[PluginInfo]:
        """Every installed plugin, or one marketplace's."""

        rows = [PluginInfo.model_validate(r) for r in self._get("/v1/plugins")["plugins"]]
        return [r for r in rows if marketplace is None or r.marketplace == marketplace]

    def inspect(self, ref: str, *, pending: bool = False) -> PluginFiles:
        """A plugin's files. ``pending`` reads the newer version that is held
        back until it is trusted."""

        return PluginFiles.model_validate(
            self._get("/v1/plugins/inspect", ref=ref, pending=pending)
        )

    def check(
        self, path: str | os.PathLike[str] | None = None, *, installed: str | None = None
    ) -> dict[str, Any]:
        """Look for mistakes in a plugin folder on the server's machine, or in an
        installed one. ``ok`` is the verdict and ``text`` the report."""

        if (path is None) == (installed is None):
            raise TypeError("plugins.check() needs a folder or installed=<ref>, one of them")
        body = given(path=os.fspath(path) if path is not None else None, installed=installed)
        return dict(self._send("POST", "/v1/plugins/check", body, timeout=LONG_REQUEST_S))

    def settings(self, ref: str) -> PluginSettings:
        """What the person can choose for a plugin (``<marketplace>/<id>``), and what it is
        now: its settings, and the models of its roles."""

        return _settings(self._get(f"{_plugin(ref)}/settings"))

    def set(self, ref: str, setting: str, value: bool | int | float | str | None) -> PluginSettings:
        """Set a setting of a plugin; ``None`` goes back to its default. The plugin reads it
        the next time it asks. A secret is no setting.

        Raises:
            NotFoundError: The plugin, or its setting, is not there.
            InvalidRequestError: The value is of another kind than the default.
        """

        path = f"{_plugin(ref)}/settings/{segment(setting)}"
        return self._chosen(path, None if value is None else {"value": value})

    def set_role(self, ref: str, role: str, model: str | None) -> PluginSettings:
        """Choose the model of one of a plugin's roles, as ``<account>/<model>``; ``None``
        goes back to what the plugin suggests, else to the conversation's model.

        Raises:
            NotFoundError: The plugin, or its role, is not there.
            InvalidRequestError: The account is unknown.
        """

        chosen = None if model is None else {"model": model_choice(model)}
        return self._chosen(f"{_plugin(ref)}/roles/{segment(role)}", chosen)

    def _chosen(self, path: str, body: dict[str, Any] | None) -> PluginSettings:
        return _settings(self._send("DELETE" if body is None else "PUT", path, body))

    def install(
        self,
        source: str | os.PathLike[str],
        *,
        ref: str | None = None,
        commit: str | None = None,
        name: str | None = None,
        trust: bool = False,
    ) -> MarketplaceChange:
        """Install a marketplace, or a single plugin: :meth:`Marketplaces.install`."""

        return Marketplaces(self._client).install(
            source, ref=ref, commit=commit, name=name, trust=trust
        )


class Agents(Namespace):
    """The agents the server can run. ``client.agents()`` lists them too."""

    def __call__(self) -> list[AgentInfo]:
        """Every agent: those marketplaces bring, and the person's own."""

        return self.list()

    def list(self) -> list[AgentInfo]:
        """Every agent: those marketplaces bring, and the person's own."""

        return [AgentInfo.model_validate(row) for row in self._get("/v1/agents")["agents"]]

    def resolve(
        self,
        ref: str,
        *,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
        conversation: str | None = None,
    ) -> Resolution:
        """What an agent would run with, without starting anything.

        ``add`` and ``remove`` are plugins to try with and without, and ``conversation``
        is ``science`` or ``coding``.

        Raises:
            NotFoundError: There is no such agent.
            InvalidRequestError: Its plugins do not fit together; ``.details["errors"]``
                lists each problem.
        """

        params: dict[str, Any] = given(ref=ref, conversation_mode=conversation)
        params.update({k: [*v] for k, v in (("add", add), ("remove", remove)) if v})
        return Resolution.model_validate(self._get("/v1/agents/resolve", **params))

    def save(
        self,
        id: str,  # noqa: A002 - the name an agent's id has everywhere
        *,
        extends: str,
        add: Sequence[str] = (),
        remove: Sequence[str] = (),
        name: str | None = None,
        description: str | None = None,
        replace: bool = True,
    ) -> AgentInfo:
        """Save an agent of the person's own: another agent, with plugins added and
        removed. It appears in the app, as ``user/<id>``.

        Raises:
            ConflictError: ``replace`` is false and it exists already.
        """

        body = given(
            id=id,
            extends=extends,
            add=list(add),
            remove=list(remove),
            name=name,
            description=description,
            create_only=not replace,
        )
        return AgentInfo.model_validate(self._send("POST", "/v1/agents/user", body))

    def delete(self, id: str) -> None:  # noqa: A002 - as in save()
        """Delete an agent of the person's own, by its id."""

        self._send("DELETE", f"/v1/agents/user/{segment(id.removeprefix('user/'))}")


def _settings(body: dict[str, Any]) -> PluginSettings:
    roles = [{**row, "model": model_name(row.get("model"))} for row in body.get("roles") or []]
    return PluginSettings.model_validate({**body, "roles": roles})


def _plugin(ref: str) -> str:
    marketplace, _, plugin = ref.partition("/")
    if not marketplace or not plugin:
        raise ValueError(f"name a plugin as <marketplace>/<id>, not {ref!r}")
    return f"/v1/plugins/{segment(marketplace)}/{segment(plugin)}"


def _market(name: str) -> str:
    return f"/v1/plugins/marketplaces/{segment(name)}"


__all__ = [
    "Agents",
    "Marketplace",
    "MarketplaceChange",
    "MarketplaceUpdate",
    "Marketplaces",
    "PluginFiles",
    "PluginInfo",
    "PluginRole",
    "PluginSetting",
    "PluginSettings",
    "Plugins",
    "Resolution",
]
