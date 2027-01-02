"""The environment a plugin's process runs in, from the packages trusted with its version."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.plugins import bundled_packages, trusted_packages
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock
from clio_agent.plugins.environments import Environment, PluginEnvironments
from clio_agent.plugins.personal_versions import lock_of, version_id

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore


def lock_for(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> Lock:
    """The exact packages of a plugin's version at ``root``.

    A plugin file's are kept with the version the person accepted
    (:mod:`clio_agent.plugins.personal_versions`), a package may bring them (``pylock.toml``),
    and any other plugin's are kept with the trust in it
    (:mod:`clio_agent.plugins.trusted_packages`). Where none are kept, those the installation
    carries are used (:mod:`clio_agent.plugins.bundled_packages`) before the index is asked. They
    are not kept: an updated app brings the wheels of its own list.

    Raises:
        PluginPackagesError: They cannot be had.
    """

    known = _known_lock(store, marketplace, plugin, root, requirements)
    if known is not None:
        return known
    return trusted_packages.looked_up(store, marketplace, plugin, tuple(requirements))


def _known_lock(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> Lock | None:
    """The packages when they are known already, without the package index."""

    if (accepted := lock_of(root)) is not None:
        return accepted
    if (brought := root / LOCK_FILE).is_file():
        lock = Lock.parse(brought.read_text(encoding="utf-8"))
        if lock.covers(requirements):
            return lock
    kept = trusted_packages.known(store, marketplace, plugin, requirements)
    return kept or bundled_packages.lock_for(requirements)


def environment_for(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> Environment:
    """The installed environment of a plugin's version, waiting for it when it is not there yet.

    Raises:
        PluginPackagesError: Its packages cannot be installed.
    """

    lock = lock_for(store, marketplace, plugin, root, requirements)
    return PluginEnvironments().prepare(f"{marketplace}/{plugin}", version_id(root), lock)


def start_environment(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> None:
    """Start installing the environment of a plugin's version in the background.

    Raises:
        PluginPackagesError: Its packages cannot be had.
    """

    lock = lock_for(store, marketplace, plugin, root, requirements)
    PluginEnvironments().start(f"{marketplace}/{plugin}", version_id(root), lock)


def packages_installed(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> bool:
    """Whether a plugin's packages can be used now. It asks no package index: packages that were
    never looked up are not installed."""

    lock = _known_lock(store, marketplace, plugin, root, requirements)
    return (
        lock is not None and PluginEnvironments().find(f"{marketplace}/{plugin}", lock) is not None
    )


def bare_environment(marketplace: str, plugin: str, root: Path) -> Environment:
    """An environment of the plugin without its packages, which needs no package index.

    Raises:
        PluginPackagesError: It cannot be made.
    """

    environments = PluginEnvironments()
    return environments.prepare(f"{marketplace}/{plugin}", version_id(root), environments.lock(()))


__all__ = [
    "PluginPackagesError",
    "bare_environment",
    "environment_for",
    "lock_for",
    "packages_installed",
    "start_environment",
]
