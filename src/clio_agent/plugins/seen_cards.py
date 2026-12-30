"""Which plugins were trusted with nobody there, so that no person has seen their card.

What a card names is approved by accepting it. Where the setting of
:mod:`clio_agent.gact.unattended_trust` accepted the plugin instead, nobody read what it names,
and the person's own sign-in is asked about before it is used at an endpoint they did not
connect.

It is kept in the plugin store's record of the marketplace, by plugin, for a conversation that
accepts everything. What a script's run trusts is in the store's ``run_trust`` while it lasts
(:mod:`clio_agent.plugins.run_holds`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: Where it is kept in the plugin store's record of a marketplace.
KEY = "unseen_cards"


def note(entry: dict[str, Any], plugins: Iterable[str], *, seen: bool) -> None:
    """Note in a marketplace's stored ``entry`` whether a person saw the cards of ``plugins``
    they are trusted by now. For the trust step, under the store's lock."""

    kept = entry.setdefault(KEY, {})
    for plugin in plugins:
        if seen:
            kept.pop(plugin, None)
        else:
            kept[plugin] = True


def was_seen(state: Mapping[str, Any], market: str, plugin: str) -> bool:
    """Whether a person accepted the plugin's card, or it is one CLIO or the script brings."""

    entry = state["marketplaces"].get(market) or {}
    hold = (state.get("run_trust") or {}).get(market) or {}
    return plugin not in (entry.get(KEY) or {}) and plugin not in (hold.get("given") or {})


__all__ = ["KEY", "note", "was_seen"]
