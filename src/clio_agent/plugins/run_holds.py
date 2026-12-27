"""Trust a run took, in the plugin store's state, and how it ends with the run.

An unattended run trusts the plugins its agent needs (:mod:`clio_agent.gact.run_trust`).
Loading them needs the store's own trust, so the store has it while the run lasts, and
``state.json`` keeps beside it, under ``run_trust``, who took it and what was there before::

    {"<marketplace>": {
        "trusted": false, "trust_reason": "", "trusted_at": "",  # before the first run
        "given": {"<part>": "<digest the runs trusted>"},
        "had": {"<part>": "<digest trusted before>"},
        "plugins": {"<plugin>": <its record before>}, "agents": {"<ref>": <spec before>},
        "runs": {"<run>": {"parts": [...], "pid": 1, "pid_created": 0.0}}}}

A *part* is a plugin's id, or ``@agents`` for the marketplace's agents. When the last run
that holds a part ends, the part goes back to what it was: not trusted, or the version
trusted before. A person who trusts it meanwhile keeps it (:func:`person_trusted`). A run
whose server is gone ends when the store is next read by a starting server
(:func:`release_dead`).

The functions that take a ``state`` change it in place; their caller holds the store's lock
and writes it.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.arc.pid_identity import pid_alive, proc_create_time

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

_KEY = "run_trust"
_AGENTS = "@agents"  # store.AGENTS_DIGEST, whose module imports this one
_BEFORE = ("trusted", "trust_reason", "trusted_at")


def _of(table: dict[str, Any], market: str) -> dict[str, Any]:
    return {key: row for key, row in table.items() if key.split("/", 1)[0] == market}


def _join(hold: dict[str, Any], run: str, parts: Iterable[str]) -> None:
    row = hold["runs"].setdefault(
        run, {"parts": [], "pid": os.getpid(), "pid_created": proc_create_time(os.getpid())}
    )
    row["parts"] = sorted({*row["parts"], *parts})


def before_trust(state: dict[str, Any], market: str, run: str) -> dict[str, Any]:
    """What ``run``'s trust of ``market`` will change, taken before it is applied."""

    entry = state["marketplaces"][market]
    return {
        **{key: entry.get(key) for key in _BEFORE},
        "digests": dict(entry.get("trusted_digests") or {}) if entry.get("trusted") else {},
        "plugins": _of(state["plugins"], market),
        "agents": _of(state["agents"], market),
        "run": run,
    }


def after_trust(
    state: dict[str, Any], market: str, plugins: frozenset[str], before: dict[str, Any]
) -> None:
    """Record that the run of ``before`` holds what its trust just gave: ``plugins``, or
    everything of the marketplace when none is named."""

    digests = state["marketplaces"][market]["trusted_digests"]
    parts = [part for part in digests if not plugins or part in plugins]
    hold = state.setdefault(_KEY, {}).setdefault(
        market,
        {
            **{key: before[key] for key in _BEFORE},
            **{"given": {}, "had": {}, "plugins": {}, "agents": {}, "runs": {}},
        },
    )
    for part in parts:
        if part not in hold["given"]:
            if part in before["digests"]:
                hold["had"][part] = before["digests"][part]
            if part == _AGENTS:
                hold["agents"] = before["agents"]
            elif row := before["plugins"].get(f"{market}/{part}"):
                hold["plugins"][part] = row
        hold["given"][part] = digests[part]
    _join(hold, before["run"], parts)


def person_trusted(state: dict[str, Any], market: str, plugins: frozenset[str]) -> None:
    """A person trusted ``plugins`` of ``market`` (all of it when none is named): what runs
    hold of it is no longer taken back."""

    hold = (state.get(_KEY) or {}).get(market)
    if hold is None:
        return
    if not plugins:
        del state[_KEY][market]
        return
    entry = state["marketplaces"][market]
    hold.update({key: entry.get(key) for key in _BEFORE})
    for part in plugins:
        hold["given"].pop(part, None)
        hold["had"].pop(part, None)


def join(store: PluginStore, run: str, parts: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Have ``run`` hold too what another run holds of ``parts`` (marketplace, part).

    Returns:
        What it holds now and did not before.
    """

    if not store.holds_run_trust():
        return []
    joined: list[tuple[str, str]] = []
    with store.lock:
        state = store.read_state()
        for market, part in parts:
            hold = (state.get(_KEY) or {}).get(market)
            if hold is None or part not in hold["given"]:
                continue
            if part not in (hold["runs"].get(run) or {"parts": []})["parts"]:
                _join(hold, run, [part])
                joined.append((market, part))
        if joined:
            store._write_state(state)  # noqa: SLF001 - the store's own state
    return joined


def rename(store: PluginStore, run: str, to: str) -> None:
    """``run`` is known as ``to`` from now on (its session has been created)."""

    if not store.holds_run_trust():
        return
    with store.lock:
        state = store.read_state()
        for hold in (state.get(_KEY) or {}).values():
            if row := hold["runs"].pop(run, None):
                _join(hold, to, row["parts"])
        store._write_state(state)  # noqa: SLF001


def release(
    store: PluginStore, run: str, *, unless: Callable[[], bool] = lambda: False
) -> list[str]:
    """Take back what only ``run`` holds.

    Args:
        store: The plugin store.
        run: The run that ended.
        unless: Asked once no other run can change the store: the run goes on after all.

    Returns:
        What went back, as ``marketplace/part``.
    """

    if not store.holds_run_trust():
        return []
    with store.lock:
        return [] if unless() else _release(store, lambda name, _row: name == run)


def release_dead(store: PluginStore) -> list[str]:
    """Take back what the runs of servers that are gone hold; see :func:`release`."""

    if not store.holds_run_trust():
        return []
    with store.lock:
        return _release(store, lambda _name, row: not pid_alive(row["pid"], row["pid_created"]))


def _release(store: PluginStore, over: Callable[[str, dict[str, Any]], bool]) -> list[str]:
    state = store.read_state()
    back: list[str] = []
    ended = False
    for market, hold in list((state.get(_KEY) or {}).items()):
        runs = {name: row for name, row in hold["runs"].items() if not over(name, row)}
        if len(runs) == len(hold["runs"]):
            continue
        ended = True
        hold["runs"] = runs
        held = {part for row in runs.values() for part in row["parts"]}
        back += [f"{market}/{part}" for part in _take_back(store, state, market, held)]
        if not runs:
            del state[_KEY][market]
    if ended:
        store._write_state(state)  # noqa: SLF001
    return back


def _take_back(store: PluginStore, state: dict[str, Any], market: str, held: set[str]) -> list[str]:
    """Put every part of ``market`` that is not ``held`` back to what it was before."""

    from clio_agent.plugins.store import StoreError  # noqa: PLC0415 - import cycle

    hold, entry = state[_KEY][market], state["marketplaces"].get(market)
    parts = [part for part in hold["given"] if part not in held]
    if entry is None or not parts:
        return []  # uninstalled meanwhile, or another run needs it all
    digests = entry["trusted_digests"]
    for part in parts:
        del hold["given"][part]
        digests.pop(part, None)
        if part in hold["had"]:
            digests[part] = hold["had"].pop(part)
    if not held:
        entry.update({key: hold[key] for key in _BEFORE})
    try:
        store._apply(state, market, Path(str(entry["snapshot"])), entry)  # noqa: SLF001
    except (StoreError, OSError) as exc:
        # Its files are gone: with no digest left nothing of it passes the trust check.
        logger.warning("run trust ended reason=marketplace_unreadable market=%s: %s", market, exc)
        return parts
    for part in parts:
        if part == _AGENTS:
            for key in _of(state["agents"], market):
                del state["agents"][key]
            state["agents"].update(hold["agents"])
        elif f"{market}/{part}" in state["pending"] and part in hold["plugins"]:
            state["plugins"][f"{market}/{part}"] = hold["plugins"][part]
    return parts


__all__ = [
    "after_trust",
    "before_trust",
    "join",
    "person_trusted",
    "release",
    "release_dead",
    "rename",
]
