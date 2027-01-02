"""The npm packages of a plugin for its Node.js programs: each waits for them itself.

CLIO does not know what a program a plugin starts will import, or whether something it starts is a
Node.js program at all. So no program is held back: every one gets two variables
(:class:`NpmForPrograms`), with which Node.js loads a small file of CLIO's first. That file waits for
the packages when a name is asked for that is not there, and no sooner. A Python tool, a shell and a
Node.js program that uses none of them do not wait.

Where the packages are, or why they are not, is a file beside them, ``<version>.json``, which
:func:`for_programs` writes. A program CLIO starts itself as ``node`` is waited for here instead
(:func:`ready_for`), so that the wait is seen on the tool's row and is not the program's own time.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

from clio_agent.platform_paths import atomic_write_text
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.npm_locks import installed_npm, npm_for
from clio_agent.plugins.npm_packages import InstalledNpm, NpmPackages
from clio_agent.plugins.personal_versions import version_id

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

__all__ = ["NpmForPrograms", "for_programs", "is_node", "ready_for"]

logger = logging.getLogger(__name__)

_LOADER = Path(__file__).parent / "node" / "use-packages.cjs"
_VARIABLE = "CLIO_NPM_PACKAGES"
#: The installations that are followed now, by the file that will say where they are.
_FOLLOWED: set[Path] = set()
_LOCK = threading.Lock()


@dataclass(frozen=True)
class NpmForPrograms:
    """What a plugin's program is given.

    Attributes:
        folder: The folder of all the plugin's packages, for its fence to let it read.
        where: The file that says where those of this version are.
    """

    folder: Path
    where: Path

    def environment(self, given: Mapping[str, str]) -> dict[str, str]:
        """The variables to add for a program that starts with ``given``."""

        loader = (self.folder / _LOADER.name).as_posix().replace('"', '\\"')
        options = (given.get("NODE_OPTIONS", ""), f'--require "{loader}"')
        return {"NODE_OPTIONS": " ".join(filter(None, options)), _VARIABLE: str(self.where)}


def is_node(command: str) -> bool:
    """Whether a command starts Node.js itself."""

    return PurePath(command.replace("\\", "/")).name.lower().removesuffix(".exe") == "node"


def for_programs(
    store: PluginStore, marketplace: str, plugin: str, root: Path, requirements: Sequence[str]
) -> NpmForPrograms:
    """What a program of the plugin's version at ``root`` is given; it waits for nothing. Packages
    that are not there are fetched from now on.

    Raises:
        OSError: CLIO's own folder cannot be written.
    """

    whose = (store, marketplace, plugin, root, tuple(requirements))
    folder = NpmPackages().of_plugin(f"{marketplace}/{plugin}")
    made = NpmForPrograms(folder, folder / f"{version_id(root)}.json")
    loader = _LOADER.read_text(encoding="utf-8")
    _put(folder / _LOADER.name, loader)
    try:
        there = installed_npm(*whose)
    except PluginPackagesError:
        there = None  # the lock cannot be used: following it says so
    if there is not None:
        _say(made.where, there)
        return made
    with _LOCK:
        if made.where in _FOLLOWED:
            return made
        _FOLLOWED.add(made.where)
    made.where.unlink(missing_ok=True)  # of an attempt that failed, or of packages that are gone

    def follow() -> None:
        try:
            _say(made.where, npm_for(*whose))
        except Exception as exc:  # noqa: BLE001 - forwards: to the program that asks for one
            logger.warning("npm packages failed plugin=%s: %s", plugin, exc)
            _put(made.where, json.dumps({"failed": str(exc)}))
        finally:
            with _LOCK:
                _FOLLOWED.discard(made.where)

    threading.Thread(target=follow, name=f"clio-npm-{plugin}", daemon=True).start()
    return made


def ready_for(
    command: str,
    store: PluginStore,
    marketplace: str,
    plugin: str,
    root: Path,
    requirements: Sequence[str],
) -> NpmForPrograms:
    """:func:`for_programs`, once the packages are there when ``command`` is ``node``.

    Raises:
        PluginPackagesError: They cannot be installed.
        OSError: As :func:`for_programs`.
    """

    whose = (store, marketplace, plugin, root, requirements)
    if is_node(command):
        npm_for(*whose)
    return for_programs(*whose)


def _say(where: Path, there: InstalledNpm) -> None:
    _put(where, json.dumps({"home": os.fspath(there.root)}))


def _put(path: Path, text: str) -> None:
    """Write a file whose text is another now."""

    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, text)
