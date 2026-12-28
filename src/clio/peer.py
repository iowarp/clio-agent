"""The peers of an agent: which it has, and the names a script and a server know them by.

A peer is an external agent, such as :class:`clio.marketplace.default.ClioCoder`. A plugin
declares it, and an agent that has the plugin starts it like a subagent, by the peer's
``subagent`` name. :mod:`clio.definition.peers` is the attribute that lists them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeGuard, cast

from clio.agent import CORE_PLUGIN, Agent
from clio.definition import declared
from clio.external import ExternalAgent
from clio.versions import PluginRef

if TYPE_CHECKING:
    from collections.abc import Iterator


def is_peer(value: Any) -> TypeGuard[type[ExternalAgent]]:
    """Whether ``value`` is the class of one peer, and not a base to define one with."""

    return isinstance(value, type) and issubclass(value, ExternalAgent) and not value.__derived_id__


def plugins_of(peer: type[ExternalAgent]) -> dict[str, Any]:
    """The plugins ``peer``'s classes list, by id, as they are written; one declares it."""

    return {
        found: entry
        for klass, entries in declared(peer, "plugins")
        if klass is not Agent
        for entry in entries or ()
        if (found := plugin_id(entry)) != CORE_PLUGIN
    }


def peers_of(cls: type) -> Iterator[type[ExternalAgent]]:
    """The peers ``cls`` and its parents list, less those whose plugin it dropped."""

    listed: dict[str, type[ExternalAgent]] = {}
    for _klass, peers in declared(cls, "peers"):
        listed |= {str(peer.id): peer for peer in peers}
    carried = {row.ref.id for row in cast("type[Agent]", cls).spec().plugins} if listed else set()
    for peer in listed.values():
        if carried.issuperset(plugins_of(peer)):
            yield peer


def plugin_id(entry: Any) -> str:
    """The id of an entry of ``plugins`` or ``without``."""

    return PluginRef.parse(entry if isinstance(entry, str) else entry.ref).id


__all__ = ["is_peer", "peers_of", "plugin_id", "plugins_of"]
