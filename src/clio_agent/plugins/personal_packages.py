"""The Python packages of the plugin files' versions: their locks, and installing them.

A plugin's ``requirements`` are looked up once, when the person accepts a version whose list
they have not accepted before. The exact packages are kept with that version and are part of what
names it, so what is installed is what was accepted. A change that leaves the list as it is keeps
the packages. :func:`renew` finds newer ones, which wait for the person like any change.

What installs them is :mod:`clio_agent.plugins.environments`. A version's environment is kept as
long as the store names the version (:func:`~.personal_versions.version_id`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.plugins import personal_state
from clio_agent.plugins.code import CodeHome, home_of
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.environment_lock import Lock
from clio_agent.plugins.environments import PluginEnvironments
from clio_agent.plugins.personal_versions import load_version, lock_of, version_id, with_lock
from clio_agent.plugins.records import PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)


def accepted_locks(entry: Mapping[str, Any], plugin: str) -> list[Lock]:
    """The packages the person accepted for a plugin, the latest first."""

    roots = [Path(row["root"]) for row in reversed(personal_state.versions(entry, plugin))]
    return [lock for lock in map(lock_of, roots) if lock is not None]


def find_packages(store: PluginStore, market: str, plugins: Collection[str] = ()) -> None:
    """Find the exact packages of the versions in a place that wait and have none yet.

    It asks the package index, so it runs without the store's lock.

    Args:
        store: The plugin store.
        market: The place's marketplace.
        plugins: Those to look at; all of the place when it is empty.

    Raises:
        PluginPackagesError: A plugin's packages cannot be had.
    """

    state = store.view()
    entry = state["marketplaces"].get(market) or {}
    if not entry.get("place"):
        return
    for plugin in sorted({row["plugin"] for row in entry["files"].values()} - {""}):
        record = personal_state.candidate(state, entry, plugin)
        if record is None or (plugins and plugin not in plugins):
            continue
        if record.requirements and lock_of(Path(record.root)) is None:
            _replace(store, market, record, PluginEnvironments().lock(record.requirements))


def renew(store: PluginStore, market: str, plugin: str) -> bool:
    """Look for newer packages for the version that runs; ``False``: there are none.

    The same version with the newer packages then waits for the person.

    Raises:
        PluginPackagesError: The packages cannot be had.
    """

    state = store.view()
    entry = state["marketplaces"].get(market) or {}
    record = personal_state.running(state, entry, plugin) if entry else None
    if record is None or not record.requirements:
        return False
    lock, now = PluginEnvironments().lock(record.requirements), lock_of(Path(record.root))
    if now is not None and _packages(now) == _packages(lock) and now.python == lock.python:
        return False
    with store.changing() as changed:
        entry = changed["marketplaces"][market]
        root = with_lock(store.root, market, Path(record.root), lock)
        newer = load_version(root, market, plugin, trusted=False)
        personal_state.wait(changed, entry, newer)
        personal_state.close(changed, store.root, market)
    return True


def _packages(lock: Lock) -> set[tuple[str, str]]:
    return {(package.name, package.version) for package in lock.packages()}


def _replace(store: PluginStore, market: str, record: PluginRecord, lock: Lock) -> None:
    """Have the waiting version ``record`` be the same one with its packages."""

    root = with_lock(store.root, market, Path(record.root), lock)
    with store.changing() as state:
        entry = state["marketplaces"][market]
        now = personal_state.candidate(state, entry, record.id)
        if now is None or now.root != record.root:
            return  # another change waits by now
        for table in ("plugins", "pending"):
            row = state[table].get(f"{market}/{record.id}")
            if row is not None and row["root"] == record.root:
                there = load_version(root, market, record.id, trusted=False)
                state[table][f"{market}/{record.id}"] = there.to_dict()
        personal_state.close(state, store.root, market)


def install(record: PluginRecord) -> None:
    """Start installing the packages of a version that runs, in the background."""

    lock = lock_of(Path(record.root))
    if lock is None or not (
        lock.requirements or home_of(record.marketplace) is not CodeHome.server
    ):
        return
    ref = f"{record.marketplace}/{record.id}"
    try:
        PluginEnvironments().start(ref, version_id(record.root), lock)
    except (OSError, PluginPackagesError) as exc:
        # The first tool that needs them installs them, and says why when it cannot.
        logger.warning("plugin packages not started reason=start_failed ref=%s: %s", ref, exc)


def remove(ref: str) -> None:
    """Remove the environments of a plugin that left."""

    try:
        PluginEnvironments().remove(ref)
    except OSError as exc:
        # What is left goes with the unused environments (plugins/environment_gc.py).
        logger.warning("plugin packages left reason=remove_failed ref=%s: %s", ref, exc)


__all__ = ["accepted_locks", "find_packages", "install", "remove", "renew"]
