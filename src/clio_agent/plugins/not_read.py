"""The plugins of an installed marketplace that this CLIO cannot use, and why.

The plugins on a computer can be newer than its CLIO: a marketplace updated itself, a newer
CLIO shares the home, or the person went back to an older one. A plugin this CLIO cannot read
is set aside alone. Its marketplace's ``diagnostics`` say why and what to do, and an agent that
has it resolves without it, with a ``removed`` row that says the same (:func:`removed_row`).
What requires it leaves too (``cascade``). Every other plugin and every conversation go on, and
it comes back in them by itself once this CLIO can read it (:mod:`.named_gone`).

What a marketplace was read as is kept in the store, with the CLIO that read it (``read_by``).
:func:`must_read_again` says when this CLIO reads the snapshot itself instead: what a newer
one kept may hold what this one does not know, and what an older one could not read this one
may. Nothing is fetched for it, and nothing the person set for a plugin is forgotten.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from typing import Any

from clio.agent import AgentSpec
from clio_agent.plugins import marketplace_updates
from clio_agent.plugins.records import NEEDS_NEWER_CLIO, Diagnostic, PluginRecord

logger = logging.getLogger(__name__)

#: Typed ``removed`` reason of a plugin that is installed and cannot be read for another
#: reason than the age of this CLIO.
PLUGIN_NOT_READ = "plugin_not_read"
#: The reasons an agent goes without a plugin that is set aside.
REASONS = frozenset({NEEDS_NEWER_CLIO, PLUGIN_NOT_READ})

Key = tuple[str, str]


def explained(rows: Iterable[Diagnostic], min_clio_version: str) -> list[Diagnostic]:
    """``rows``, with each error put down to the age of this CLIO where the marketplace says
    that it needs a newer one (``min_clio_version``)."""

    rows = list(rows)
    running = marketplace_updates.current_clio_version()
    if marketplace_updates.clio_version_compatible(min_clio_version, running):
        return rows
    needs = f"This needs CLIO {min_clio_version} or newer, and this is CLIO {running}"
    return [
        row
        if row.severity != "error" or row.code == NEEDS_NEWER_CLIO
        else replace(
            row,
            code=NEEDS_NEWER_CLIO,
            message=f"{needs}: {row.message}",
            fix="Update CLIO. The rest of the marketplace works as it is.",
        )
        for row in rows
    ]


def explained_record(record: PluginRecord, min_clio_version: str) -> PluginRecord:
    """:func:`explained` for what is wrong with one plugin."""

    if record.valid:
        return record
    return replace(record, diagnostics=tuple(explained(record.diagnostics, min_clio_version)))


def not_read(state: Mapping[str, Any], records: Iterable[PluginRecord]) -> dict[Key, Diagnostic]:
    """Why each plugin that is set aside is, by marketplace and id.

    One whose update cannot be read while the version before still runs is not among them.

    Args:
        state: The plugin store's state.
        records: The installed plugins in it.
    """

    found: dict[Key, Diagnostic] = {}
    usable: set[Key] = set()
    for record in records:
        if record.valid:
            usable.add((record.marketplace, record.id))
        else:
            found[record.marketplace, record.id] = record.errors[0]
    for market, entry in state["marketplaces"].items():
        for row in entry.get("diagnostics") or ():
            key = (market, str(row.get("plugin") or ""))
            # A row named after the marketplace is about the whole of it, or its agents.
            if row.get("severity") == "error" and key[1] not in ("", market):
                if key not in usable:
                    found.setdefault(key, _diagnostic(row))
    return found


def _diagnostic(row: Mapping[str, Any]) -> Diagnostic:
    return Diagnostic(**{k: row[k] for k in Diagnostic.__dataclass_fields__ if k in row})


def removed_row(key: Key, why: Diagnostic) -> dict[str, str]:
    """The ``removed`` row of an agent that goes without the plugin ``key``."""

    said = why.message.rstrip(".")
    return {
        "id": key[1],
        "reason": why.code if why.code == NEEDS_NEWER_CLIO else PLUGIN_NOT_READ,
        "because": "",
        "ref": "/".join(key),
        "message": f"{said}. {why.fix}" if why.fix else f"{said}.",
    }


def readable_specs(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, AgentSpec]:
    """The stored agents this CLIO can read, by reference. One that a newer CLIO kept in
    another form is left out until its marketplace is read again (:func:`must_read_again`)."""

    specs: dict[str, AgentSpec] = {}
    for ref, row in rows.items():
        try:
            specs[ref] = AgentSpec.from_dict(dict(row))
        except (ValueError, KeyError, TypeError) as exc:
            logger.error("agent left out reason=stored_agent_unreadable ref=%s: %r", ref, exc)
    return specs


def must_read_again(
    entry: Mapping[str, Any],
    *,
    unknown: bool,
) -> bool:
    """Whether this CLIO must read the marketplace's snapshot itself, as its own reader does.

    Args:
        entry: The marketplace in the store.
        unknown: A plugin or agent of it is stored in a form this CLIO does not know.
    """

    running = marketplace_updates.current_clio_version()
    read_by = str(entry.get("read_by") or "")
    if unknown or read_by == running:
        return unknown
    if any(row.get("severity") == "error" for row in entry.get("diagnostics") or ()):
        return True  # this CLIO may read what that one could not
    # A store from before ``read_by`` says at least which CLIO its marketplace is for.
    newest = read_by or str(entry.get("min_clio_version") or "")
    return not marketplace_updates.clio_version_compatible(newest, running)


def unknown_to_this_clio(
    market: str, records: Iterable[PluginRecord], stored: Collection[str], specs: Collection[str]
) -> bool:
    """Whether a plugin or agent of ``market`` is stored in a form this CLIO does not know.

    Args:
        market: The marketplace.
        records: The stored plugins, as this CLIO reads them.
        stored: The references of the stored agents.
        specs: Those of them this CLIO reads.
    """

    return any(
        record.marketplace == market and any(row.code == NEEDS_NEWER_CLIO for row in record.errors)
        for record in records
    ) or any(ref.startswith(f"{market}/") and ref not in specs for ref in stored)


__all__ = [
    "PLUGIN_NOT_READ",
    "REASONS",
    "explained",
    "explained_record",
    "must_read_again",
    "not_read",
    "readable_specs",
    "removed_row",
    "unknown_to_this_clio",
]
