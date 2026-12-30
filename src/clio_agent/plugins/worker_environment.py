"""The environment a plugin's process runs in, from the packages kept with its version."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from pathlib import Path

from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock
from clio_agent.plugins.environments import Environment, PluginEnvironments
from clio_agent.plugins.personal_versions import lock_of, version_id
from clio_agent.runtime import trace

#: The locks made here, by the plugin's folder and requirements: one for the server's life.
_MADE: dict[tuple[Path, tuple[str, ...]], Lock] = {}
_MADE_LOCK = threading.Lock()


def lock_for(root: Path, requirements: Sequence[str]) -> Lock:
    """The exact packages of the version at ``root``.

    A plugin file's are kept with the version the person accepted
    (:mod:`clio_agent.plugins.personal_versions`), and a package may bring them
    (``pylock.toml``). Without either, the present versions that meet ``requirements`` are
    looked up and used while the server runs.

    Raises:
        PluginPackagesError: They cannot be had.
    """

    if (accepted := lock_of(root)) is not None:
        return accepted
    if (brought := root / LOCK_FILE).is_file():
        kept = Lock.parse(brought.read_text(encoding="utf-8"))
        if kept.covers(requirements):
            return kept
    with _MADE_LOCK:
        key = (root, tuple(requirements))
        if key not in _MADE:
            if requirements:
                trace.event("PLUGIN-ENV", "plugin_packages_not_kept root=%s", root)
            _MADE[key] = PluginEnvironments().lock(requirements)
        return _MADE[key]


def environment_for(
    marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> Environment:
    """The installed environment of a plugin's version, waiting for it when it is not there yet.

    Raises:
        PluginPackagesError: Its packages cannot be installed.
    """

    lock = lock_for(root, requirements)
    return PluginEnvironments().prepare(f"{marketplace}/{plugin}", version_id(root), lock)


__all__ = ["PluginPackagesError", "environment_for", "lock_for"]
