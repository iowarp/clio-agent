"""Whose a peer id is, when several installed plugins declare a peer with it.

An agent hands work to a peer by its id, so one plugin has it: the one that was installed
first. It keeps the id until it is removed or no longer declares the peer, whatever is
installed, changed or trusted after it. The other plugin says so on its card, and its peer
says so in the list of peers.

The store writes who has each id with the rest of its state (:func:`settled`), under
:data:`KEY`: by project, then by peer id. A project's plugins exist only in its own
conversations, so they share their ids with each other alone. The project of the plugins that
are installed for every conversation is ``""``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.records import Diagnostic, PluginRecord, stored_peers

#: Where the store's state has who owns each id.
KEY = "peer_owners"

Owners = dict[str, dict[str, str]]


def _scope(state: Mapping[str, Any], market: str) -> str:
    """The marketplace of a project's plugins, or ``""`` for one of every conversation."""

    return market if (state["marketplaces"].get(market) or {}).get("project") else ""


def settled(state: Mapping[str, Any]) -> Owners:
    """Who has each peer id: who had it before and still declares it, else who came first."""

    markets = state["marketplaces"]
    declared: dict[str, dict[str, list[str]]] = {}

    def installed(ref: str) -> tuple[str, str]:
        return str((markets.get(ref.partition("/")[0]) or {}).get("installed_at") or ""), ref

    for ref in sorted(state["plugins"], key=installed):
        ids = declared.setdefault(_scope(state, ref.partition("/")[0]), {})
        for peer in stored_peers(state["plugins"][ref]):
            ids.setdefault(str(peer["id"]), []).append(ref)
    before = state.get(KEY) or {}
    return {
        scope: {
            peer: had if (had := (before.get(scope) or {}).get(peer)) in refs else refs[0]
            for peer, refs in ids.items()
        }
        for scope, ids in declared.items()
        if ids
    }


def owner(state: Mapping[str, Any], ref: str, peer_id: str) -> str:
    """The plugin that has ``peer_id`` instead of the plugin ``ref``; empty when ``ref`` can use
    it."""

    owners = state[KEY] if KEY in state else settled(state)
    has = (owners.get(_scope(state, ref.partition("/")[0])) or {}).get(peer_id, "")
    return "" if has == ref else has


def others(state: Mapping[str, Any], record: PluginRecord) -> dict[str, str]:
    """The peers of ``record`` whose id another plugin has, and that plugin's reference."""

    ref = f"{record.marketplace}/{record.id}"
    return {peer["id"]: has for peer in record.peers if (has := owner(state, ref, peer["id"]))}


def refusal(peer_id: str, has: str) -> str:
    """Why a peer cannot be used while the plugin ``has`` has its id."""

    return (
        f"The plugin {has} was installed first and has a peer with the id {peer_id!r}, so "
        "CLIO uses that one. Uninstall that plugin, or give one of the two peers another id"
    )


def diagnostics(record: PluginRecord, taken: Mapping[str, str]) -> tuple[Diagnostic, ...]:
    """What the card of ``record`` says of its peers in ``taken`` (:func:`others`)."""

    ref = f"{record.marketplace}/{record.id}"
    return tuple(
        Finding(
            code=FindingCode.peer_id_taken,
            message=f"The plugins {has} and {ref} both have a peer with the id {peer_id!r}. "
            f"{has} was installed first, so CLIO uses the peer of that one.",
            fix="Uninstall one of the two plugins, or give one of the peers another id.",
        ).diagnostic(record.id, "warning")
        for peer_id, has in taken.items()
    )


__all__ = ["KEY", "diagnostics", "others", "owner", "refusal", "settled"]
