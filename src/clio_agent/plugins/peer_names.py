"""What a peer is called, when several plugins may declare one with the same id.

Each peer of a plugin is a peer of its own. Its :func:`key` is its id with the plugin it is of,
such as ``weather@lab@lab-market``, and that is what a conversation, a setting and the app keep
it by. Its id alone, or with the plugin's id, is a name for it as long as no other peer has that
name (:func:`names`).

The ``peers`` section of the user's configuration named every peer by its id alone once, and a
person may still write one so. Such an entry is about the peer of the plugin that was installed
first (:func:`by_id`), so a plugin that is installed later never gets the address and the token
of another's peer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.plugins.records import stored_peers

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord


def key(peer_id: str, plugin_id: str, marketplace: str) -> str:
    """The one name of the peer ``peer_id`` of a plugin that no other peer has."""

    return "@".join(filter(None, (peer_id, plugin_id, marketplace)))


def names(peer_id: str, plugin_id: str, marketplace: str) -> tuple[str, ...]:
    """Every name of a peer, the shortest first and its :func:`key` last."""

    return peer_id, key(peer_id, plugin_id, ""), key(peer_id, plugin_id, marketplace)


def ambiguous(name: str, keys: Iterable[str]) -> str:
    """What to say when ``name`` is that of several peers, whose keys are ``keys``."""

    return f"Several peers are called {name!r}. Name one with its plugin: {', '.join(keys)}"


def by_id(state: Mapping[str, Any], record: PluginRecord) -> frozenset[str]:
    """The peers of ``record`` that a configuration entry with their id alone is about.

    Args:
        state: The plugin store's state.
        record: The plugin. One of a project comes after every plugin of all conversations.
    """

    markets = state["marketplaces"]

    def market(ref: str) -> Mapping[str, Any]:
        return markets.get(ref.partition("/")[0]) or {}

    everywhere = [ref for ref in state["plugins"] if not market(ref).get("project")]
    first: dict[str, str] = {}
    for ref in sorted(
        everywhere, key=lambda ref: (str(market(ref).get("installed_at") or ""), ref)
    ):
        for peer in stored_peers(state["plugins"][ref]):
            first.setdefault(str(peer["id"]), ref)
    own = f"{record.marketplace}/{record.id}"
    project = bool(market(own).get("project"))
    return frozenset(
        peer["id"] for peer in record.peers if first.get(peer["id"], own if project else "") == own
    )


__all__ = ["ambiguous", "by_id", "key", "names"]
