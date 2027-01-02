"""What this CLIO makes of a marketplace that a newer CLIO read, kept in memory.

Two CLIOs of different versions may share a home. The store has each marketplace as the newer one
read it (``read_by``), with plugins this one may not know in full. This one reads the same
snapshot for itself and looks at the store through that (:func:`over`). It never writes it back:
the newer one would lose what this one could not read. Where the person trusts such a marketplace
here, only that is written (:func:`merge`).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Mapping
from typing import Any

from clio_agent.plugins import marketplace_updates
from clio_agent.plugins.records import PluginRecord

State = dict[str, Any]
_TABLES = ("plugins", "pending", "agents")
#: What of a marketplace's entry says how it was read.
_READING = frozenset({"reader", "read_by", "diagnostics", "snapshot", "updated_at"})
#: What of an entry a reading is made from, and what of it the reading has its own of. The rest,
#: as what the person set, is as the store has it now.
_MADE_FROM = ("snapshot", "trusted", "trusted_digests", "agents_pending_trust")
_OWN = ("diagnostics", "trusted_digests", "agents_pending_trust")
_lock = threading.Lock()
_one_at_a_time = threading.Lock()
#: By the store's file and the marketplace: what it was made from, and the reading.
_readings: dict[tuple[str, str], tuple[str, State]] = {}
_reading_now: set[tuple[str, str]] = set()
#: Counts the readings of a store, so that what is derived from it is derived again.
_times: dict[str, int] = {}


def read_by_newer(entry: Mapping[str, Any]) -> bool:
    """Whether a newer CLIO than this one read the marketplace last."""

    read_by = str(entry.get("read_by") or "")
    running = marketplace_updates.current_clio_version()
    return not marketplace_updates.clio_version_compatible(read_by, running)


def _rows(table: Mapping[str, Any], market: str) -> State:
    return {key: row for key, row in table.items() if key.split("/", 1)[0] == market}


def _source(state: State, market: str) -> str:
    """What a reading of ``market`` is made from: another one is needed when it differs."""

    entry = state["marketplaces"][market]
    parts = [
        [entry.get(name) for name in _MADE_FROM],
        *(_rows(state[table], market) for table in _TABLES),
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def times(store: str) -> int:
    """How often a marketplace of ``store`` was read here so far."""

    return _times.get(store, 0)


def keep(store: str, state: State, market: str, read: Callable[[State, str], object]) -> None:
    """Read ``market`` with ``read``, which changes the copy of ``state`` it is given. One that
    is read already as it is now is not read again."""

    source = _source(state, market)
    with _one_at_a_time:
        found = _readings.get((store, market))
        if found is not None and found[0] == source:
            return
        mine: State = json.loads(json.dumps(state))
        read(mine, market)
        reading = {table: _rows(mine[table], market) for table in _TABLES}
        own = mine["marketplaces"][market]
        reading["entry"] = {name: own[name] for name in _OWN if name in own}
        with _lock:
            _readings[store, market] = (source, reading)
            _times[store] = times(store) + 1


def over(store: str, state: State, read_soon: Callable[[str], None]) -> State:
    """``state`` with this CLIO's own reading of the marketplaces a newer one read.

    ``read_soon`` is called, once at a time, for one that is not read yet as it is now. Until it
    is, it is as this CLIO read it last, or as the newer one has it when it never did.
    """

    newer = [name for name, entry in state["marketplaces"].items() if read_by_newer(entry)]
    if not newer:
        return state
    state = {**state, "marketplaces": {**state["marketplaces"]}}
    for market in newer:
        source = _source(state, market)
        with _lock:
            found = _readings.get((store, market))
            due = found is None or found[0] != source
            ask = due and (store, market) not in _reading_now
            if ask:
                _reading_now.add((store, market))
        if ask:
            read_soon(market)
        if found is None:
            continue
        for table in _TABLES:
            others = {
                key: row for key, row in state[table].items() if key.split("/", 1)[0] != market
            }
            state[table] = others | found[1][table]
        state["marketplaces"][market] = state["marketplaces"][market] | found[1]["entry"]
    return state


def done(store: str, market: str) -> None:
    """The reading :func:`over` asked for ended, whether or not it could be made."""

    with _lock:
        _reading_now.discard((store, market))


def merge(state: State, mine: State, market: str) -> None:
    """Write into ``state`` what the person decided about ``market``, as ``mine`` has it.

    The plugins and agents stay as the newer CLIO stored them, those this one cannot read among
    them. One that was trusted moves from those that wait to those that run.
    """

    entry, own = state["marketplaces"][market], mine["marketplaces"][market]
    agents_waited = bool(entry.get("agents_pending_trust"))
    entry.update({key: value for key, value in own.items() if key not in _READING})
    for key, row in _rows(mine["plugins"], market).items():
        if key in mine["pending"] or not PluginRecord.from_dict(row).valid:
            continue
        waited = state["pending"].pop(key, None)
        if waited is not None:
            state["plugins"][key] = waited
        else:
            state["plugins"].setdefault(key, row)
    for key, row in _rows(mine["pending"], market).items():
        state["pending"].setdefault(key, row)
    for key, row in _rows(mine["agents"], market).items():
        if agents_waited and not entry.get("agents_pending_trust"):
            state["agents"][key] = row
        else:
            state["agents"].setdefault(key, row)


__all__ = ["done", "keep", "merge", "over", "read_by_newer", "times"]
