"""The peers of an agent: which it has, and the names a script and a server know them by.

A peer is an external agent. A plugin declares one such as
:class:`clio.marketplace.default.ClioCoder`, and an agent that has the plugin starts it like
a subagent, by the peer's ``subagent`` name. A script's own peer
(:func:`clio.external.defined_by_script`) comes with the agent that lists it instead.
:mod:`clio.definition.peers` is the attribute that lists them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeGuard, cast

from clio.agent import CORE_PLUGIN, Agent
from clio.definition import declared
from clio.external import (
    A2aExternalAgent,
    AcpExternalAgent,
    ExternalAgent,
    defined_by_script,
    token_variable,
)
from clio.versions import PluginRef

if TYPE_CHECKING:
    from collections.abc import Iterator

    from clio.secret import Secret


def is_peer(value: Any) -> TypeGuard[type[ExternalAgent]]:
    """Whether ``value`` is the class of one peer, and not a base to define one with."""

    return (
        isinstance(value, type)
        and issubclass(value, ExternalAgent)
        and (not value.__derived_id__ or defined_by_script(value))
    )


def plugins_of(peer: type[ExternalAgent]) -> dict[str, Any]:
    """The plugins ``peer``'s classes list, by id, as they are written; one declares it."""

    return {
        found: entry
        for klass, entries in declared(peer, "plugins")
        if klass is not Agent
        for entry in entries or ()
        if (found := plugin_id(entry)) != CORE_PLUGIN
    }


def name_of(peer: type[ExternalAgent]) -> str:
    """What to call ``peer`` when asking a server: its id, with that of the plugin that declares
    it, since another plugin may have a peer with the same id."""

    brings = [] if defined_by_script(peer) else list(plugins_of(peer))
    return f"{peer.id}@{brings[0]}" if len(brings) == 1 else str(peer.id)


def peers_of(cls: type) -> Iterator[type[ExternalAgent]]:
    """The peers ``cls`` and its parents list, less those whose plugin it dropped."""

    listed: dict[str, type[ExternalAgent]] = {}
    for _klass, peers in declared(cls, "peers"):
        listed |= {str(peer.id): peer for peer in peers}
    carried = {row.ref.id for row in cast("type[Agent]", cls).spec().plugins} if listed else set()
    for peer in listed.values():
        if carried.issuperset(plugins_of(peer)):
            yield peer


def own_peers(cls: type) -> list[type[ExternalAgent]]:
    """The peers a script defines that ``cls`` brings: itself, when it is one, or those it
    and its parents list."""

    if issubclass(cls, ExternalAgent):
        return [cls] if defined_by_script(cls) else []
    return [peer for peer in peers_of(cls) if defined_by_script(peer)]


def _script_peers(cls: type[Agent]) -> Iterator[tuple[str, type[ExternalAgent]]]:
    """The peers the script brings with ``cls``: its own and those of the plugin classes it
    lists, each with the id of the one that brings it."""

    from clio.script_content import plugin_classes  # noqa: PLC0415 - it reads this module

    yield from ((str(cls.id), peer) for peer in own_peers(cls))
    for plugin in plugin_classes(cls).values():
        for _klass, entries in declared(plugin, "peers"):
            yield from ((plugin.id, peer) for peer in entries if defined_by_script(peer))


def tokens(cls: type[Agent]) -> Iterator[tuple[type[ExternalAgent], str, Secret]]:
    """Each token the script's own peers of ``cls`` take, with the variable it travels as."""

    for brought_by, peer in _script_peers(cls):
        if issubclass(peer, A2aExternalAgent) and peer.auth is not None:
            yield peer, token_variable(brought_by, str(peer.id)), peer.auth


def variables(cls: type[Agent]) -> Iterator[tuple[type[ExternalAgent], str]]:
    """Each variable of the script's environment that an own peer of ``cls`` is given."""

    for _brought_by, peer in _script_peers(cls):
        if issubclass(peer, AcpExternalAgent):
            yield from ((peer, name) for name in peer.env)


def plugin_id(entry: Any) -> str:
    """The id of an entry of ``plugins`` or ``without``."""

    return PluginRef.parse(entry if isinstance(entry, str) else entry.ref).id


__all__ = [
    "is_peer",
    "name_of",
    "own_peers",
    "peers_of",
    "plugin_id",
    "plugins_of",
    "tokens",
    "variables",
]
