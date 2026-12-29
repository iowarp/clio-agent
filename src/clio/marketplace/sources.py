"""``Marketplace``: a marketplace a script names itself, beside CLIO's own.

::

    ours = Marketplace.path("../our-plugins")                           # a folder
    acme = Marketplace("github.com/acme/lab-plugins", ref="v1.4.0")     # git, pinned

    class Lab(StandardAgent):
        '''Runs our lab's spectra analysis.'''

        plugins = [ours.plugin("fitting"), acme.plugin("spectra")]

    Chemist = acme.agent("chemist")          # an agent that marketplace ships
    Chemist.run("Fit the peaks in run42.h5")

The CLIO the script runs on gets each one installed before the agent is sent
(:func:`install_named`). A folder is read when the script names it, so a wrong plugin id
fails there; a git marketplace is only read when it is installed.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast
from weakref import WeakKeyDictionary

from clio._paths import beside_caller
from clio.marketplace.objects import MarketplacePlugin, PluginInput
from clio.versions import PluginRef, valid_plugin_id
from clio_agent.client.connection import ServerSetupError
from clio_agent.client.errors import ClioAPIError

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient
    from clio_agent.plugins.records import PluginRecord

#: Installing one may clone a repository.
_INSTALL_TIMEOUT_S = 900.0
#: ``github.com/acme/plugins``: a git address written without its scheme.
_BARE_HOST = re.compile(r"[\w-]+(\.[\w-]+)+/[^:]+")


class MarketplaceNotInstalled(ServerSetupError):
    """The CLIO server could not install a marketplace the agent names, or it lacks the
    plugin named from it."""


class Marketplace:
    """A marketplace in a git repository, or in a folder with :meth:`path`.

    Args:
        source: The repository: ``"github.com/acme/lab-plugins"`` or any git URL.
        ref: The branch or tag to use. Default: the repository's own default branch.
        commit: The exact commit to use.
        name: The name to install it under. Default: the one it gives itself. Another
            version of a marketplace the person already has needs a name of its own, or
            it takes that one's place.
    """

    def __init__(self, source: str, *, ref: str = "", commit: str = "", name: str = "") -> None:
        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

        if not isinstance(source, str) or not source.strip():
            raise AgentDefinitionError("Marketplace(...) takes a git repository's address")
        text = source.strip()
        if text.startswith((".", "/", "~")):
            raise AgentDefinitionError(
                f"{source!r} is a folder: use Marketplace.path({source!r}), or give a git "
                "repository's address, such as 'github.com/acme/lab-plugins'"
            )
        if name and not valid_plugin_id(name):
            raise AgentDefinitionError(
                f"Marketplace name {name!r} must be lowercase letters, digits and hyphens"
            )
        self.source = f"https://{text}" if _BARE_HOST.fullmatch(text) else text
        self.ref = ref
        self.commit = commit
        #: The name it is installed under; empty until a git one has been installed.
        self.name = name
        self._shown = text
        self._folder: Path | None = None
        self._plugins: dict[str, MarketplacePlugin] = {}

    @classmethod
    def path(cls, folder: str | os.PathLike[str], *, name: str = "") -> Marketplace:
        """The marketplace in ``folder``, read now; a relative path starts at the script's
        folder. A folder that is a single plugin counts.

        Raises:
            AgentDefinitionError: It is not a marketplace that can be read.
        """

        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
        from clio_agent.plugins.marketplace import read_marketplace  # noqa: PLC0415 - lazy

        shown, root = os.fspath(folder), beside_caller(folder)
        try:
            contents = read_marketplace(root, trusted=False, name_hint=name)
        except (OSError, ValueError) as exc:
            raise AgentDefinitionError(
                f"{shown} is not a marketplace that can be read: {exc}"
            ) from exc
        market = cls.__new__(cls)
        market.source, market.ref, market.commit = str(root), "", ""
        market.name, market._shown, market._folder = contents.name, shown, root
        market._plugins = {
            record.id: _plugin(
                market, record.id, record.description, record.kind, _inputs_of(record)
            )
            for record in contents.plugins
        }
        return market

    def plugin(self, plugin_id: str) -> MarketplacePlugin:
        """The plugin ``plugin_id`` of this marketplace, for ``plugins``.

        Raises:
            AgentDefinitionError: The folder has no such plugin. For a git marketplace,
                that shows when the agent is sent.
        """

        if self._folder is not None:
            if plugin_id not in self._plugins:
                self._no_plugin(plugin_id, self._plugins)
            return self._plugins[plugin_id]
        if not valid_plugin_id(plugin_id):
            self._no_plugin(plugin_id, ())
        return _plugin(self, plugin_id)

    def agent(self, agent_id: str) -> type[Agent]:
        """The agent ``agent_id`` this marketplace ships, to run as an agent class::

            Chemist = acme.agent("chemist")
            Chemist(max_turns=40).run("...")

        What it is made of is known only to the server, so it cannot be subclassed.
        """

        from clio.agent import Agent, AgentDefinitionError  # noqa: PLC0415 - import cycle

        if not valid_plugin_id(agent_id):
            raise AgentDefinitionError(f"{agent_id!r} is not an agent id")
        class_name = "".join(part.capitalize() for part in re.split(r"[-.]", agent_id))
        market = self

        def refuse(cls: type, **_kwargs: Any) -> NoReturn:
            raise AgentDefinitionError(
                f"{cls.__name__} cannot inherit from {agent_id!r} of {market._shown}: what that "
                "agent is made of is not known here. Build on an agent of "
                "clio.marketplace.default and add the plugins you need with "
                "Marketplace.plugin(...)."
            )

        body = {
            "__shipped__": _AgentRef(self, agent_id),
            "__doc__": f"The agent {agent_id!r} of {self._shown}.",
            "__init_subclass__": classmethod(refuse),
            "id": agent_id,
            "name": agent_id,
        }
        return cast("type[Agent]", type(class_name, (Agent,), body))

    def _no_plugin(self, plugin_id: str, known: Any) -> NoReturn:
        from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

        has = f" It has: {', '.join(sorted(known))}." if known else ""
        raise AgentDefinitionError(f"{self._shown} has no plugin {plugin_id!r}.{has}")

    def __repr__(self) -> str:
        if self._folder is not None:
            return f"Marketplace.path({self._shown!r})"
        pins = [f"{key}={value!r}" for key in ("ref", "commit") if (value := getattr(self, key))]
        return f"Marketplace({', '.join([repr(self._shown), *pins])})"


@dataclass(frozen=True)
class SourcePlugin(MarketplacePlugin):
    """A plugin of a :class:`Marketplace` a script names."""

    source: Marketplace = field(kw_only=True, repr=False, compare=False)
    #: Whether ``inputs`` is what it takes. A git marketplace is read when it is installed:
    #: the server checks the names then.
    inputs_known: bool = field(default=False, kw_only=True, repr=False, compare=False)

    def _inputs(self) -> tuple[PluginInput, ...] | None:
        return self.inputs if self.inputs_known else None

    @property
    def ref(self) -> str:
        """Its reference, with its marketplace once that has a name."""

        return str(PluginRef(self.id, self.range, self.source.name))


def _plugin(
    market: Marketplace,
    plugin_id: str,
    description: str = "",
    kind: Any = "plugin",
    inputs: tuple[PluginInput, ...] | None = None,
) -> SourcePlugin:
    return SourcePlugin(
        plugin_id,
        market.name,
        title=plugin_id,
        description=description,
        kind=kind,
        inputs=inputs or (),
        inputs_known=inputs is not None,
        source=market,
    )


def _inputs_of(record: PluginRecord) -> tuple[PluginInput, ...] | None:
    """What a plugin on disk takes: its connector's needs, or the variables its servers read;
    ``None`` when only the server knows the connector."""

    from clio_agent.connectors import entries  # noqa: PLC0415 - lazy
    from clio_agent.plugins.settings_report import plugin_settings  # noqa: PLC0415 - lazy

    if not record.follows:
        return tuple(
            PluginInput(row["name"], "variable", row["default"] is None)
            for row in plugin_settings(record.mcp_servers)
        )
    # The files alone: the connectors a server derives from clio-kit are its own to list.
    catalog = entries.Catalog()
    for folder in entries.catalog_dirs():
        entries.load_folder(folder, catalog)
    connector = catalog.entries.get(record.follows)
    if connector is None:
        return None
    return tuple(PluginInput(n.key, n.kind, n.required) for n in connector.needs)


class _AgentRef:
    """``<marketplace>/<agent>``, complete once the marketplace is installed."""

    def __init__(self, market: Marketplace, agent_id: str) -> None:
        self.market = market
        self.agent_id = agent_id

    def __str__(self) -> str:
        return f"{self.market.name}/{self.agent_id}" if self.market.name else self.agent_id


# --------------------------------------------------------------------------- #
# installing what a class names
# --------------------------------------------------------------------------- #

_LOCK = threading.Lock()
#: The marketplaces each client has installed on its server, with the plugins they have.
_INSTALLED: WeakKeyDictionary[Any, dict[Marketplace, set[str]]] = WeakKeyDictionary()


def _named(cls: type[Agent]) -> Iterator[tuple[Marketplace, str]]:
    """Each marketplace ``cls`` names, with the plugin named from it (or ``""``)."""

    from clio.definition import subagents  # noqa: PLC0415 - import cycle

    shipped = cls.__dict__.get("__shipped__")
    if isinstance(shipped, _AgentRef):
        yield shipped.market, ""
        return
    kept = {selection.ref.id for selection in cls.spec().plugins}
    listed = [entry for klass in cls.__mro__ for entry in klass.__dict__.get("plugins") or ()]
    for subagent in subagents._subagents(cls).values():
        listed += [entry for entry in subagent.plugins if isinstance(entry, SourcePlugin)]
        kept |= {entry.id for entry in subagent.plugins if isinstance(entry, SourcePlugin)}
    for entry in listed:
        if isinstance(entry, SourcePlugin) and entry.id in kept:
            yield entry.source, entry.id


def install_named(client: ClioClient, cls: type[Agent]) -> None:
    """Install on the client's server each marketplace ``cls`` names, once per client.

    A folder is installed again whenever an agent that names it is sent, so an edited
    plugin reaches the next run.

    Raises:
        MarketplaceNotInstalled: The server refused one, or it lacks the plugin named.
    """

    wanted: dict[Marketplace, set[str]] = {}
    for market, plugin_id in _named(cls):
        wanted.setdefault(market, set()).add(plugin_id)
    for market, plugin_ids in wanted.items():
        with _LOCK:
            done = _INSTALLED.setdefault(client, {})
            if market not in done or market._folder is not None:
                done[market] = _install(client, market)
            has = done[market]
        for plugin_id in sorted(plugin_ids - {""} - has):
            raise MarketplaceNotInstalled(
                f"{cls.__name__} names the plugin {plugin_id!r} of {market._shown}, which has "
                f"none of that name. It has: {', '.join(sorted(has)) or 'none'}."
            )


def _install(client: ClioClient, market: Marketplace) -> set[str]:
    here = client._in_process or client.options.is_local
    if market._folder is not None and not here:
        raise MarketplaceNotInstalled(
            f"{market._shown} is a folder on this machine, which the CLIO server at "
            f"{client.options.base_url} cannot read. Put it in a git repository and name that "
            "with Marketplace(...)."
        )
    body = {
        "source": market.source,
        "ref": market.ref,
        "commit": market.commit,
        "name": market.name,
    }
    try:
        summary = client._request(
            "POST", "/v1/plugins/marketplaces", json=body, timeout=_INSTALL_TIMEOUT_S
        ).json()
    except ClioAPIError as exc:
        raise MarketplaceNotInstalled(
            f"CLIO could not install {market._shown}: {exc.info.message}"
        ) from exc
    market.name = str(summary["marketplace"])
    return {str(row) for row in [*summary.get("plugins", []), *summary.get("pending_trust", [])]}


__all__ = ["Marketplace", "MarketplaceNotInstalled", "SourcePlugin", "install_named"]
