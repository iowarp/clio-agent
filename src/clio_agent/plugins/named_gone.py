"""What an agent's definition names that has left this server since.

A definition is saved only when everything it names is there, so a plugin a saved one names
and nothing installed answers to was there and has left: the person removed the peer, or
uninstalled the marketplace. The agent resolves without it, and the resolution's ``removed``
says so: ``peer_removed`` or ``plugin_uninstalled``. What required it leaves too
(``cascade``). It comes back when it is there again. The plugins a conversation added are
treated the same way.

An installed plugin that this CLIO cannot use (:mod:`clio_agent.plugins.not_read`) is treated as
one that left, and its row says what is wrong with it.

A name given for the first time is not one that left: that is refused with
``plugin_not_installed``, as a misspelled one must be.

An open conversation keeps the copy of an uninstalled plugin it runs until its agent is next
resolved, because the store keeps that copy for it. Of a removed peer nothing is kept, so it
leaves at once (:mod:`clio_agent.gact.plugin_update_follow`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from clio.versions import PluginRef
from clio_agent.connectors import follow
from clio_agent.connectors.state import all_entries
from clio_agent.plugins import not_read
from clio_agent.plugins.person_peers import PEER_MARKETPLACE, PEER_REMOVED
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, Diagnostic

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Catalog

#: Typed ``removed`` reason of a plugin a definition names that is not installed any more.
PLUGIN_UNINSTALLED = "plugin_uninstalled"
#: The reasons a definition goes without something it names although nobody changed it.
REASONS = frozenset({PEER_REMOVED, PLUGIN_UNINSTALLED, *not_read.REASONS})
#: Those of them after which the plugin comes back by itself once it is there.
_RETURNS = frozenset({PLUGIN_UNINSTALLED, *not_read.REASONS})


def _there(ref: PluginRef, records: Iterable[Any]) -> bool:
    return any(
        record.id == ref.id and record.valid and ref.marketplace in ("", record.marketplace)
        for record in records
    )


def _set_aside(ref: PluginRef, catalog: Catalog) -> tuple[tuple[str, str], Diagnostic] | None:
    return next(
        (
            (key, why)
            for key, why in catalog.not_read.items()
            if key[1] == ref.id and ref.marketplace in ("", key[0])
        ),
        None,
    )


def gone(refs: Iterable[str], catalog: Catalog, *, new: Iterable[str] = ()) -> list[dict[str, str]]:
    """A ``removed`` row for each of ``refs`` that has left.

    Args:
        refs: What the agent's definition and its conversation name.
        catalog: What is installed.
        new: The references given for the first time, which are left for the resolution to
            refuse. A person's peer by its full reference says itself what it was.
    """

    unknown = {PluginRef.parse(ref).id for ref in new}
    rows: dict[str, dict[str, str]] = {}
    for text in refs:
        ref = PluginRef.parse(text)
        if ref.marketplace == SCRIPT_MARKETPLACE or _there(ref, catalog.records):
            continue
        if ref.marketplace == PEER_MARKETPLACE:
            rows[ref.id] = {"id": ref.id, "reason": PEER_REMOVED, "because": ref.id}
        elif ref.id in unknown:
            continue
        elif ref.id.startswith(follow.CARRIER_PREFIX):
            connector = ref.id.removeprefix(follow.CARRIER_PREFIX)
            reason = follow.CONNECTOR_OFF if connector in all_entries() else follow.CONNECTOR_GONE
            rows[ref.id] = {"id": ref.id, "reason": reason, "because": connector}
        elif found := _set_aside(ref, catalog):
            rows[ref.id] = not_read.removed_row(*found)
        else:
            name = str(PluginRef(ref.id, marketplace=ref.marketplace))
            rows[ref.id] = {
                "id": ref.id,
                "reason": PLUGIN_UNINSTALLED,
                "because": "",
                "ref": name,
            }
    return list(rows.values())


def back(resolution: Any, records: Iterable[Any]) -> list[str]:
    """The plugins ``resolution`` goes without because they were uninstalled or could not be
    used, that are there again."""

    lost = [row for row in resolution.removed if row.get("reason") in _RETURNS]
    if not lost:
        return []
    installed = list(records)
    return [
        str(row["id"])
        for row in lost
        if _there(PluginRef.parse(str(row.get("ref") or row["id"])), installed)
    ]


def as_saved(refs: Iterable[str], earlier: Iterable[str], catalog: Catalog) -> dict[str, str]:
    """Which of ``refs`` name, by id alone, a peer the ``earlier`` definition was saved with
    and the person has removed: each with its full reference, which says what it was."""

    peers = {
        ref.id for text in earlier if (ref := PluginRef.parse(text)).marketplace == PEER_MARKETPLACE
    }
    return {
        text: f"{PEER_MARKETPLACE}/{ref.id}"
        for text in refs
        if not (ref := PluginRef.parse(text)).marketplace
        and ref.id in peers
        and not _there(ref, catalog.records)
    }


def peers_in_full(refs: Iterable[str], resolution: Any) -> dict[str, str]:
    """Which of ``refs`` name a person's peer of ``resolution`` by id alone, each with its full
    reference: once the peer is removed, the id says nothing of what it was."""

    peers = {
        str(row["id"]) for row in resolution.plugins if row.get("marketplace") == PEER_MARKETPLACE
    }
    return {
        text: f"{PEER_MARKETPLACE}/{ref.id}"
        for text in refs
        if not (ref := PluginRef.parse(text)).marketplace and ref.id in peers
    }


__all__ = ["PLUGIN_UNINSTALLED", "REASONS", "as_saved", "back", "gone", "peers_in_full"]
