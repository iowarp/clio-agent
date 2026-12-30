"""What fills ``${NAME}`` in the configuration of a plugin's MCP servers.

A plugin's server gets what the plugin declares, and nothing from CLIO's own environment:

* a **secret**: a ``${NAME}`` in ``env`` or ``headers``, which a class writes as
  ``Secret.env("NAME")``. The person gives its value once for that plugin
  (:mod:`.plugin_secrets`), or a script gives it for its own run (:mod:`clio_agent.run_secrets`);
* a **setting**: a ``${NAME}`` that a ``Setting`` of the plugin is called. Its value is the
  person's, or the setting's default.

Any other name is a mistake the plugin's author is told about when it is read
(:func:`undeclared`), apart from those CLIO fills in itself (``${PLUGIN_ROOT}``). A secret is
not allowed in a program's arguments or in an address, which other programs can read.

A gateway declaration carries names only (``servers.OWNER_KEY``). The values are looked up when the
server's launch is built (:func:`values`), so none is in a declaration, a record or a log.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio_agent import run_secrets
from clio_agent.plugins.servers import (
    CLIO_SUPPLIED_VARIABLES,
    IDENTITY_VARIABLES,
    OWNER_KEY,
    Identity,
)

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
#: Names in a server's entry that CLIO fills in itself.
_CLIO_FILLS = frozenset(
    {
        *("PLUGIN_ROOT", "PLUGIN_DATA", "CLAUDE_PLUGIN_ROOT"),
        *CLIO_SUPPLIED_VARIABLES,
        *IDENTITY_VARIABLES,
    }
)
_ACCOUNT_FILE = re.compile(r"CLIO_ACCOUNT_[A-Z0-9_]+_FILE")
#: The fields of an entry whose values reach the server alone.
_PRIVATE = ("env", "headers")


def _references(value: Any) -> Iterator[tuple[str, str | None]]:
    """Each ``${NAME}`` in ``value``, with its ``:-default``, without what CLIO fills in."""

    if isinstance(value, str):
        for name, given in ((m.group(1), m.group(2)) for m in _VARIABLE.finditer(value)):
            if name not in _CLIO_FILLS and not _ACCOUNT_FILE.fullmatch(name):
                yield name, given
    elif isinstance(value, Mapping):
        for inner in value.values():
            yield from _references(inner)
    elif isinstance(value, list | tuple):
        for inner in value:
            yield from _references(inner)


def variables_of(value: Any) -> tuple[str, ...]:
    """The names ``value`` has as ``${NAME}``, each once, without what CLIO fills in."""

    return tuple(dict.fromkeys(name for name, _default in _references(value)))


def identities_of(entry: Mapping[str, Any]) -> tuple[Identity, ...]:
    """What of the person's a server signs in as them with, by the variables its entry has."""

    text = json.dumps(entry)
    named = {match.group(1) for match in _VARIABLE.finditer(text)}
    return tuple(kind for name, (kind, _held) in IDENTITY_VARIABLES.items() if name in named)


def secrets_of(entry: Mapping[str, Any]) -> tuple[str, ...]:
    """What ``env`` and ``headers`` of an entry of ``mcp.json`` name: each is a secret, unless
    a setting of the plugin's is called that."""

    return variables_of([entry.get(key) for key in _PRIVATE])


def takes(entry: Mapping[str, Any], name: str) -> bool:
    """Whether a server cannot start without ``name``: its entry has it with no default."""

    return any(found == name and default is None for found, default in _references(entry))


def undeclared(
    entry: Mapping[str, Any], secrets: Collection[str], settings: Collection[str] = ()
) -> tuple[str, ...]:
    """The names of ``entry`` that nothing fills: one the plugin does not declare, or a secret
    outside ``env`` and ``headers``."""

    private = {key: value for key, value in entry.items() if key in _PRIVATE}
    open_to_all = {key: value for key, value in entry.items() if key not in _PRIVATE}
    found = [name for name in variables_of(private) if name not in secrets]
    found += variables_of(open_to_all)
    return tuple(name for name in dict.fromkeys(found) if name not in settings)


def undeclared_message(server: str, names: tuple[str, ...]) -> tuple[str, str]:
    """What is wrong with a server that has ``names``, and what to do about it."""

    first = names[0]
    return (
        f"The MCP server `{server}` uses {', '.join(f'${{{name}}}' for name in names)}, and "
        "nothing fills it: CLIO's own environment is never read for a plugin.",
        f'For a secret, pass it in env or headers as Secret.env("{first}") (in mcp.json, '
        f'"${{{first}}}" there). For another value, list a Setting called {first}.',
    )


@dataclass(frozen=True)
class ServerVariable:
    """A name the servers of a plugin take, without its value."""

    name: str
    #: The servers that take it.
    servers: tuple[str, ...]
    #: A secret of the person's; else a setting.
    secret: bool
    #: What stands in for it: the ``:-default`` of the entry, or the setting's. ``None``: none.
    default: str | None = None

    @property
    def required(self) -> bool:
        """Whether a server waits for it."""

        return self.default is None


def server_variables(record: PluginRecord) -> tuple[ServerVariable, ...]:
    """The names the servers of ``record`` take, in the order its servers are listed."""

    settings = {row.id: _text(row.default) for row in record.settings}
    found: dict[str, ServerVariable] = {}
    for server, entry in record.mcp_servers.items():
        for name, default in _references(entry):
            was = found.get(name)
            default = settings.get(name, default)
            if was is not None and (default is None or was.default is None):
                default = None  # one place that needs it is enough
            servers = dict.fromkeys((*(was.servers if was else ()), server))
            found[name] = ServerVariable(name, tuple(servers), name not in settings, default)
    return tuple(found.values())


def owner_row(record: PluginRecord, entry: Mapping[str, Any]) -> dict[str, Any]:
    """The ``servers.OWNER_KEY`` row of one server: whose names it has. ``{}`` when it has none."""

    names = variables_of(entry)
    if not names:
        return {}
    settings = {row.id: row.default for row in record.settings if row.id in names}
    needed = {name for name, default in _references(entry) if default is None}
    secrets = [name for name in secrets_of(entry) if name not in settings]
    optional = [name for name in secrets if name not in needed]
    return {
        OWNER_KEY: {
            "marketplace": record.marketplace,
            "secrets": secrets,
            **({"optional": optional} if optional else {}),
            **({"settings": settings} if settings else {}),
        }
    }


@dataclass(frozen=True)
class Values:
    """What fills one server's names."""

    given: Mapping[str, str] = field(default_factory=dict, repr=False)
    #: The secrets nobody has given.
    lacking: tuple[str, ...] = ()


def values(owner: Mapping[str, Any], *, run: str = "") -> Values:
    """The values of the names in a declaration's ``servers.OWNER_KEY`` row.

    Args:
        owner: The row, with the ``plugin`` it belongs to.
        run: The :mod:`~clio_agent.run_secrets` token of a script's conversation. What the
            script gave comes before what the person saved.
    """

    from clio_agent.plugins.records import SCRIPT_MARKETPLACE  # noqa: PLC0415 - import cycle

    plugin, marketplace = str(owner["plugin"]), str(owner.get("marketplace") or "")
    from_script = marketplace == SCRIPT_MARKETPLACE
    given: dict[str, str] = {}
    lacking: list[str] = []
    for name, default in (owner.get("settings") or {}).items():
        own = run_secrets.plugin_value(run, plugin, name)
        given[name] = own or _text(_setting(plugin, name, default))
    for name in owner.get("secrets") or ():
        if from_script:
            value = run_secrets.script_value(run, name)
        else:
            value = run_secrets.plugin_value(run, plugin, name) or _saved(marketplace, plugin, name)
        if value:
            given[name] = value
        elif name not in (owner.get("optional") or ()):
            lacking.append(name)
    return Values(given, tuple(lacking))


def setting_texts(record: PluginRecord) -> dict[str, str]:
    """The settings of ``record`` as text: what the person set, else the default."""

    return {row.id: _text(_setting(record.id, row.id, row.default)) for row in record.settings}


def _saved(marketplace: str, plugin: str, name: str) -> str:
    from clio_agent.plugins.plugin_secrets import plugin_secret  # noqa: PLC0415 - the vault

    return plugin_secret(marketplace, plugin, name)


def _setting(plugin: str, name: str, default: Any) -> Any:
    from clio_agent.plugin_host.settings import setting_value  # noqa: PLC0415 - import cycle

    return setting_value(plugin, name, default)


def _text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def needs_secret_message(plugin: str, names: tuple[str, ...]) -> str:
    """What a server that lacks ``names`` says, to the person and to the agent."""

    what = " and ".join(names)
    return (
        f"the plugin {plugin} needs a secret the person has not given it: {what}. They give it "
        "where CLIO shows the plugin, and a script gives it as an input of the plugin"
    )


__all__ = [
    "ServerVariable",
    "Values",
    "identities_of",
    "needs_secret_message",
    "owner_row",
    "secrets_of",
    "server_variables",
    "setting_texts",
    "takes",
    "undeclared",
    "undeclared_message",
    "values",
    "variables_of",
]
