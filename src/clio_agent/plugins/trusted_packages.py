"""The Python packages of the plugins of installed marketplaces: looked up once, at trust.

What a plugin's ``requirements`` stand for changes with every release of a package. So the exact
packages are looked up when the person trusts the plugin and are kept with their trust, in the
marketplace's record in ``state.json``: what runs is what was trusted, whenever the server
starts. The same list of requirements keeps its packages through an update of the plugin.

A plugin file's packages are kept with its version instead
(:mod:`clio_agent.plugins.personal_packages`), and a package that brings a ``pylock.toml`` has said
which they are. What a desktop bundle carries (:mod:`clio_agent.plugins.bundled_packages`) needs no
looking up either. CLIO's own plugins, and those a script brings, are not trusted in that step:
theirs are looked up at the first use, and then kept here too.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.plugins import bundled_packages
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock, running_python
from clio_agent.plugins.environments import PluginEnvironments
from clio_agent.plugins.npm_lock import NpmLock, brought_lock
from clio_agent.plugins.personal_state import holder_of
from clio_agent.plugins.personal_versions import version_id
from clio_agent.plugins.records import PluginRecord

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

__all__ = ["Found", "find", "keep_npm", "kept", "known", "known_npm", "looked_up"]

#: Where they are in the record: by plugin, and by the requirements they stand for.
_KEY = "packages"
_NPM_KEY = "npm_packages"


@dataclass
class Found:
    """What was looked up for the plugins of a marketplace that are being trusted."""

    records: dict[str, PluginRecord] = field(default_factory=dict)
    locks: dict[str, Lock] = field(default_factory=dict)
    problems: dict[str, PluginPackagesError] = field(default_factory=dict)
    #: Those with npm packages, which each package says exactly itself.
    npm: dict[str, PluginRecord] = field(default_factory=dict)

    def keep(self, entry: dict[str, Any]) -> list[dict[str, Any]]:
        """Put them in the marketplace's ``entry``; what could not be had, as diagnostics.

        One plugin whose packages cannot be had does not undo the trust in the others. They are
        looked up again when it is first used, which says what is wrong if they still cannot.
        """

        for plugin, lock in self.locks.items():
            _put(entry, plugin, lock)
        said = [
            problem.finding.diagnostic(plugin).to_dict()
            for plugin, problem in self.problems.items()
        ]
        entry["diagnostics"] = [*(entry.get("diagnostics") or []), *said]
        return said

    def start(self) -> None:
        """Start installing them, in the background."""

        from clio_agent.plugins.npm_packages import NpmPackages  # noqa: PLC0415 - heavy

        for plugin, record in self.npm.items():
            if plugin in self.problems:
                continue
            npm = brought_lock(Path(record.root), record.npm_requirements)
            if npm is not None:
                ref = f"{record.marketplace}/{plugin}"
                NpmPackages().start(ref, version_id(record.root), npm)
        for plugin, lock in self.locks.items():
            record = self.records[plugin]
            ref = f"{record.marketplace}/{plugin}"
            try:
                PluginEnvironments().start(ref, version_id(record.root), lock)
            except (OSError, PluginPackagesError) as exc:
                logger.warning(
                    "plugin packages not started reason=start_failed ref=%s: %s", ref, exc
                )


def find(store: PluginStore, market: str, plugins: Iterable[str] = ()) -> Found:
    """Look up the packages of a marketplace's plugins that have none kept yet.

    It asks the package index, so it runs without the store's lock.

    Args:
        store: The plugin store.
        market: The marketplace that is being trusted.
        plugins: Those of its plugins; all when it is empty.
    """

    from clio_agent.plugins.npm_locks import npm_lock_for  # noqa: PLC0415 - it uses this

    entry, wanted, found = store.view()["marketplaces"].get(market) or {}, set(plugins), Found()
    if entry.get("place"):
        return found
    for record in (*store.every_installed_record(), *store.pending()):
        if record.marketplace != market or (wanted and record.id not in wanted):
            continue
        if record.npm_requirements:
            found.npm[record.id] = record
        if not record.requirements or (Path(record.root) / LOCK_FILE).is_file():
            continue
        found.records[record.id] = record  # the version that waits comes last, and is trusted
    for plugin, record in found.npm.items():
        try:
            npm_lock_for(store, market, plugin, Path(record.root), record.npm_requirements)
        except PluginPackagesError as exc:
            found.problems[plugin] = exc
    for plugin, record in found.records.items():
        if kept(entry, plugin, record.requirements) is not None:
            continue
        try:
            if bundled_packages.lock_for(record.requirements) is not None:
                continue
            found.locks[plugin] = PluginEnvironments().lock(record.requirements)
        except PluginPackagesError as exc:
            found.problems[plugin] = exc
    return found


def kept(entry: Mapping[str, Any], plugin: str, requirements: Iterable[str]) -> Lock | None:
    """The packages kept with the trust in a plugin, for exactly these requirements and the
    Python CLIO runs plugins with."""

    text = ((entry.get(_KEY) or {}).get(plugin) or {}).get(_name(requirements))
    return Lock.parse(text) if text else None


def known(store: PluginStore, market: str, plugin: str, requirements: Iterable[str]) -> Lock | None:
    """The packages kept with the trust in a plugin; ``None``: they were never looked up."""

    return kept(_holder(store.view(), market), plugin, requirements)


def looked_up(store: PluginStore, market: str, plugin: str, requirements: tuple[str, ...]) -> Lock:
    """The packages of a plugin that is used and brings none: those kept with the trust in it,
    else the present ones, kept from then on.

    Raises:
        PluginPackagesError: They cannot be had.
    """

    from clio_agent.gact.agents.tool_progress import report_tool_progress  # noqa: PLC0415

    if (there := known(store, market, plugin, requirements)) is not None:
        return there
    if requirements:
        report_tool_progress(f"Looking up the Python packages of {plugin}")
    lock = PluginEnvironments().lock(requirements)
    if requirements:
        with store.changing() as state:
            holder = _holder(state, market)
            if (other := kept(holder, plugin, requirements)) is not None:
                return other  # another server did it first
            _put(holder, plugin, lock)
    return lock


def known_npm(
    store: PluginStore, market: str, plugin: str, requirements: Iterable[str]
) -> NpmLock | None:
    """The npm packages kept with the trust in a plugin that brings no list of them."""

    kept_here = (_holder(store.view(), market).get(_NPM_KEY) or {}).get(plugin) or {}
    text = kept_here.get(_npm_name(requirements))
    return NpmLock.parse(text) if text else None


def keep_npm(store: PluginStore, market: str, plugin: str, lock: NpmLock) -> NpmLock:
    """Keep the npm packages looked up for a plugin that is used; those kept first stay."""

    with store.changing() as state:
        rows = _holder(state, market).setdefault(_NPM_KEY, {}).setdefault(plugin, {})
        text = rows.setdefault(_npm_name(lock.requirements), lock.text)
    return NpmLock.parse(text)


def _npm_name(requirements: Iterable[str]) -> str:
    return hashlib.sha256(json.dumps(sorted(requirements)).encode()).hexdigest()[:16]


def _holder(state: dict[str, Any], market: str) -> dict[str, Any]:
    return holder_of(state, market) or {}


def _put(entry: dict[str, Any], plugin: str, lock: Lock) -> None:
    entry.setdefault(_KEY, {}).setdefault(plugin, {})[_name(lock.requirements)] = lock.text


def _name(requirements: Iterable[str]) -> str:
    stated = json.dumps([running_python(), *sorted(requirements)])
    return hashlib.sha256(stated.encode()).hexdigest()[:16]
