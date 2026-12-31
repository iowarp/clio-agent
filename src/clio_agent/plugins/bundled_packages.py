"""The Python packages a desktop bundle carries, for plugins that work without a network.

A bundled runtime has ``plugin-wheels/`` beside its ``runtime.json``: the wheels of the plugins
whose first use must not need the network, a lock for each of those plugins
(``<plugin>.pylock.toml``, :mod:`clio_agent.plugins.environment_lock`) and ``manifest.json``,
which has each wheel's SHA-256. ``install/build_plugin_wheels.py`` makes it.

Whose plugin asks does not matter. :func:`lock_for` answers for the requirements a lock was made
from, :func:`pins` for any lock whose packages are all here, and :func:`pydantic_pins` for a
plugin that requires nothing. A source installation has no such
folder and asks the package index.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from packaging import tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock, LockedPackage
from clio_agent.runtime import trace

__all__ = ["FOLDER", "MANIFEST", "Pins", "bundled_folder", "lock_for", "pins", "pydantic_pins"]

#: Its folder in the runtime.
FOLDER = "plugin-wheels"
#: Lists the wheels: ``{"schema": 1, "packages": [{name, version, filename, sha256}]}``. A signed
#: macOS wheel has ``codesigned_from`` too, the SHA-256 of the download it was.
MANIFEST = "manifest.json"


@dataclass(frozen=True)
class Pins:
    """What installs a lock from the bundle alone.

    Attributes:
        requirements: The text of a requirements file, each package with its wheel's hash.
        folder: Where the wheels are.
    """

    requirements: str
    folder: Path


def bundled_folder() -> Path | None:
    """The running installation's wheels; ``None`` where it carries none."""

    from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

    root = bundled_root()
    if root is None or not (root / FOLDER / MANIFEST).is_file():
        return None
    return root / FOLDER


def lock_for(requirements: Iterable[str]) -> Lock | None:
    """The packages the installation carries for exactly ``requirements``.

    ``None`` when it carries none, or those of another CLIO: one updated in place keeps the
    wheels it was installed with.

    Raises:
        PluginPackagesError: What the installation carries cannot be read.
    """

    folder = bundled_folder()
    wanted = tuple(requirements)
    if folder is None or not wanted:
        return None
    for lock in _locks(folder):
        if not lock.covers(wanted):
            continue
        if (why := lock.outdated()) is None:
            return lock
        trace.event("PLUGIN-ENV", "bundled packages not used reason=lock_outdated: %s", why)
    return None


def pins(lock: Lock) -> Pins | None:
    """What installs ``lock`` from the bundle; ``None`` when it does not carry all of it.

    Raises:
        PluginPackagesError: No wheel of a package fits this computer, or what the installation
            carries cannot be read.
    """

    folder = bundled_folder()
    return None if folder is None else _pinned(folder, lock.packages())


def pydantic_pins(names: Collection[str]) -> Pins | None:
    """What installs pydantic for a plugin that requires nothing; ``None``: use CLIO's own copy.

    Every lock has it, because ``clio`` needs it. A bundled runtime packs its own pydantic into
    archives, so there it is not a set of files to copy.

    Args:
        names: pydantic and what it needs.
    """

    folder = bundled_folder()
    lock = next((lock for lock in _locks(folder) if not lock.outdated()), None) if folder else None
    if folder is None or lock is None:
        return None
    wanted = set(map(canonicalize_name, names))
    return _pinned(folder, [package for package in lock.packages() if package.name in wanted])


def _pinned(folder: Path, packages: Iterable[LockedPackage]) -> Pins | None:
    entries, lines, missing = _wheels(folder), [], []
    for package in packages:
        entry = entries.get((package.name, package.version))
        if entry is None or _accepted(entry) not in package.hashes or not _fits(entry):
            missing.append(package.name)
            continue
        lines.append(f"{package.name}=={package.version} --hash=sha256:{entry['sha256']}\n")
    if missing:
        trace.event(
            "PLUGIN-ENV", "bundled packages not used reason=not_carried %s", ",".join(missing)
        )
        return None
    return Pins("".join(lines), folder)


@lru_cache(maxsize=4)
def _locks(folder: Path) -> tuple[Lock, ...]:
    files = sorted(folder.glob(f"*.{LOCK_FILE}"))
    return tuple(Lock.parse(file.read_text(encoding="utf-8")) for file in files)


@lru_cache(maxsize=4)
def _wheels(folder: Path) -> Mapping[tuple[str, str], dict[str, Any]]:
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        return {(entry["name"], entry["version"]): entry for entry in manifest["packages"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PluginPackagesError(
            PackageProblem.packages_install_failed,
            f"The Python packages CLIO was installed with cannot be read: {exc}. "
            "Install CLIO again.",
        ) from exc


def _accepted(entry: Mapping[str, Any]) -> str:
    """The SHA-256 the lock has for it. The app's own signature covers a signed wheel."""

    return str(entry.get("codesigned_from") or entry["sha256"])


def _fits(entry: Mapping[str, Any]) -> bool:
    """Whether this computer takes the wheel: the one that made the bundle may be newer."""

    try:
        return not parse_wheel_filename(str(entry["filename"]))[-1].isdisjoint(tags.sys_tags())
    except InvalidWheelFilename:
        return False
