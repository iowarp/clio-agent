"""The packages of the plugin files' versions, of Python and of npm: their locks, and installing
them.

A plugin's ``requirements`` and ``npm_requirements`` are looked up once, when the person accepts a version whose list
they have not accepted before. The exact packages are kept with that version and are part of what
names it, so what is installed is what was accepted. A change that leaves the list as it is keeps
the packages. :func:`renew` finds newer ones, which wait for the person like any change.

What installs them is :mod:`clio_agent.plugins.environments` and
:mod:`clio_agent.plugins.npm_packages`. A version's environment is kept as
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
from clio_agent.plugins.npm_lock import NpmLock, brought_lock
from clio_agent.plugins.npm_locks import look_up
from clio_agent.plugins.npm_packages import NpmPackages
from clio_agent.plugins.npm_resolve import resolve
from clio_agent.plugins.personal_versions import (
    Locks,
    load_version,
    lock_of,
    locks_of,
    npm_lock_of,
    version_id,
    with_locks,
)
from clio_agent.plugins.records import PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)


def accepted_locks(entry: Mapping[str, Any], plugin: str) -> list[Locks]:
    """The packages the person accepted for a plugin, the latest first."""

    roots = [Path(row["root"]) for row in reversed(personal_state.versions(entry, plugin))]
    return list(map(locks_of, roots))


def find_packages(store: PluginStore, market: str, plugins: Collection[str] = ()) -> None:
    """Find the exact packages of the versions in a place that wait and have none yet.

    It asks the package index and the npm registry, so it runs without the store's lock.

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
        kept = locks_of(Path(record.root))
        python, npm = kept.python, kept.npm
        if record.requirements and python is None:
            python = PluginEnvironments().lock(record.requirements)
        if record.npm_requirements and npm is None:
            brought = brought_lock(Path(record.root), record.npm_requirements)
            npm = brought or look_up(record.npm_requirements)
        if (python, npm) != (kept.python, kept.npm):
            _replace(store, market, record, Locks(python, npm))


def renew(store: PluginStore, market: str, plugin: str) -> bool:
    """Look for newer packages for the version that runs; ``False``: there are none.

    The same version with the newer packages then waits for the person.

    Raises:
        PluginPackagesError: The packages cannot be had.
    """

    state = store.view()
    entry = state["marketplaces"].get(market) or {}
    record = personal_state.running(state, entry, plugin) if entry else None
    if record is None or not (record.requirements or record.npm_requirements):
        return False
    now = locks_of(Path(record.root))
    python, npm = now.python, now.npm
    if record.requirements:
        found = PluginEnvironments().lock(record.requirements)
        if python is None or _packages(python) != _packages(found) or python.python != found.python:
            python = found
    if record.npm_requirements:
        newer = resolve(record.npm_requirements)
        if npm is None or _npm_packages(npm) != _npm_packages(newer):
            npm = newer
    if (python, npm) == (now.python, now.npm):
        return False
    with store.changing() as changed:
        entry = changed["marketplaces"][market]
        root = with_locks(store.root, market, Path(record.root), Locks(python, npm))
        waits = load_version(root, market, plugin, trusted=False)
        personal_state.wait(changed, entry, waits)
        personal_state.close(changed, store.root, market)
    return True


def _packages(lock: Lock) -> set[tuple[str, str]]:
    return {(package.name, package.version) for package in lock.packages()}


def _npm_packages(lock: NpmLock) -> set[tuple[str, str]]:
    return {(package.place, package.version) for package in lock.packages()}


def _replace(store: PluginStore, market: str, record: PluginRecord, locks: Locks) -> None:
    """Have the waiting version ``record`` be the same one with its packages."""

    root = with_locks(store.root, market, Path(record.root), locks)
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

    lock, npm = lock_of(Path(record.root)), npm_lock_of(Path(record.root))
    ref = f"{record.marketplace}/{record.id}"
    try:
        if npm is not None:
            NpmPackages().start(ref, version_id(record.root), npm)
        if lock is not None and (
            lock.requirements or home_of(record.marketplace) is not CodeHome.server
        ):
            PluginEnvironments().start(ref, version_id(record.root), lock)
    except (OSError, PluginPackagesError) as exc:
        # The first tool that needs them installs them, and says why when it cannot.
        logger.warning("plugin packages not started reason=start_failed ref=%s: %s", ref, exc)


def remove(ref: str) -> None:
    """Remove the packages of a plugin that left."""

    try:
        PluginEnvironments().remove(ref)
        NpmPackages().remove(ref)
    except OSError as exc:
        # What is left goes with the unused environments (plugins/environment_gc.py).
        logger.warning("plugin packages left reason=remove_failed ref=%s: %s", ref, exc)


__all__ = ["accepted_locks", "find_packages", "install", "remove", "renew"]
