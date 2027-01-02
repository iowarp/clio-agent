"""Which npm packages a plugin's version uses: where its lock is kept, and having them there.

* A plugin package brings its lock (``npm-lock.json``, written by ``plugin export``). Loading one
  asks the registry for nothing. A package without it, or with one for other requirements, is
  refused (``npm_lock_missing``).
* A plugin file's is found before the person is asked about it, shown to them, and kept with the
  version they accept (:mod:`clio_agent.plugins.personal_versions`).
* CLIO's own plugins and those a script brings are looked up at their first use, and kept with
  the trust in them (:mod:`clio_agent.plugins.trusted_packages`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from clio._npm import parse_npm
from clio_agent.plugins import trusted_packages
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.npm_lock import NpmLock, brought_lock
from clio_agent.plugins.npm_packages import InstalledNpm, NpmPackages
from clio_agent.plugins.npm_resolve import resolve
from clio_agent.plugins.personal_versions import npm_lock_of, version_id
from clio_agent.plugins.records import BUILTIN_MARKETPLACE, SCRIPT_MARKETPLACE

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

__all__ = ["installed_npm", "known_npm_lock", "look_up", "npm_for", "npm_lock_for", "start_npm"]

#: Seconds what was looked up for a question stands: what the person was shown is what they get.
_KEPT_S = 3600.0
_LOOKED_UP: dict[tuple[str, ...], tuple[float, NpmLock]] = {}
_LOCK = threading.Lock()


def look_up(requirements: Sequence[str]) -> NpmLock:
    """The exact packages ``requirements`` bring, the same for a while once they were shown.

    Raises:
        PluginPackagesError: They cannot be had.
    """

    wanted = tuple(sorted(str(parse_npm(text)) for text in requirements))
    with _LOCK:
        found = _LOOKED_UP.get(wanted)
    if found is not None and time.monotonic() - found[0] < _KEPT_S:
        return found[1]
    lock = resolve(wanted)
    with _LOCK:
        _LOOKED_UP[wanted] = (time.monotonic(), lock)
    return lock


def known_npm_lock(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> NpmLock | None:
    """The packages of a plugin's version at ``root``, without asking the registry.

    Raises:
        PluginPackagesError: The lock a package brings cannot be used.
    """

    kept = npm_lock_of(root)
    if kept is not None and kept.covers(requirements):
        return kept
    return brought_lock(root, requirements) or trusted_packages.known_npm(
        store, marketplace, plugin, requirements
    )


def npm_lock_for(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> NpmLock:
    """The exact packages of a plugin's version at ``root``.

    Raises:
        PluginPackagesError: They cannot be had.
    """

    known = known_npm_lock(store, marketplace, plugin, root, requirements)
    if known is not None:
        return known
    if marketplace not in (BUILTIN_MARKETPLACE, SCRIPT_MARKETPLACE):
        raise PluginPackagesError(
            PackageProblem.npm_lock_missing,
            f"The plugin {plugin} does not say which npm packages it brings exactly: it has no "
            "npm-lock.json for its `npm_requirements`.",
        )
    return trusted_packages.keep_npm(store, marketplace, plugin, look_up(requirements))


def npm_for(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> InstalledNpm:
    """The installed packages of a plugin's version, waiting for them when they are not there yet.

    Raises:
        PluginPackagesError: They cannot be installed.
    """

    lock = npm_lock_for(store, marketplace, plugin, root, requirements)
    return NpmPackages().prepare(f"{marketplace}/{plugin}", version_id(root), lock)


def installed_npm(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> InstalledNpm | None:
    """The packages when they are there now; it asks no registry and waits for nothing.

    Raises:
        PluginPackagesError: The lock a package brings cannot be used.
    """

    lock = known_npm_lock(store, marketplace, plugin, root, requirements)
    return NpmPackages().find(f"{marketplace}/{plugin}", lock) if lock is not None else None


def start_npm(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> None:
    """Start installing them in the background. What is wrong is told by what needs them first."""

    lock = npm_lock_for(store, marketplace, plugin, root, requirements)
    NpmPackages().start(f"{marketplace}/{plugin}", version_id(root), lock)
