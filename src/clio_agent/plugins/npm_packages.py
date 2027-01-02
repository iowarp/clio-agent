"""A plugin's npm packages, in a ``node_modules`` of that plugin alone.

A plugin states them in ``npm_requirements``, for its pages and its Node.js programs alike.
:func:`~clio_agent.plugins.npm_resolve.resolve` finds the whole tree, the person accepts the
plugin with it, and :meth:`NpmPackages.prepare` fetches exactly that: each file from the registry
(:mod:`clio_agent.plugins.npm_registry`), or from what a desktop bundle carries, compared with the
SHA-512 of the lock before it is opened, and unpacked. CLIO does that itself, in Python: no
Node.js and no ``npm`` is needed, and no script of a package runs, the ones it has for its
installation included. A package that must build something to work is therefore not for CLIO.

An installation is a folder of the plugin's (:mod:`clio_agent.plugins.installations`)::

    pn/<plugin>/<lock>/node_modules/       the packages
    pn/<plugin>/<lock>/imports.json        what a page imports by name (:mod:`.npm_imports`)
    pn/<plugin>/<lock>/use-packages.cjs    has a Node.js program find them
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tarfile
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import IO, Any

from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.plugins.installations import RECEIPT, Installations
from clio_agent.plugins.npm_imports import import_map
from clio_agent.plugins.npm_lock import LockedNpmPackage, NpmLock
from clio_agent.plugins.npm_registry import registry
from clio_agent.runtime.install_staging import Staging

__all__ = ["CARRIED_FOLDER", "InstalledNpm", "NpmPackages", "carried_file"]

#: The folder of a desktop bundle with the packages of the plugins it brings, each file named by
#: its SHA-512 (``install/build_plugin_npm.py``).
CARRIED_FOLDER = "plugin-npm"
MODULES = "node_modules"
IMPORTS_FILE = "imports.json"
_LOADER = "use-packages.cjs"
_LOADER_SOURCE = Path(__file__).parent / "node" / _LOADER
#: What one package may take: more than any has, and less than a disk.
_MOST_BYTES = 2_000_000_000
_MOST_FILES = 200_000


@dataclass(frozen=True)
class InstalledNpm:
    """A plugin's npm packages that are there.

    Attributes:
        root: The folder that holds their ``node_modules``. A fence lets the plugin read it.
    """

    root: Path

    @property
    def modules(self) -> Path:
        """Their ``node_modules``."""

        return self.root / MODULES

    @cached_property
    def imports(self) -> Mapping[str, Any]:
        """The import map of a page, with addresses from the folder of the packages."""

        found = json.loads((self.root / IMPORTS_FILE).read_text(encoding="utf-8"))
        return dict(found)

    def environment(self, given: Mapping[str, str]) -> dict[str, str]:
        """The variables with which a Node.js program that starts with ``given`` finds them."""

        loader = (self.root / _LOADER).as_posix().replace('"', '\\"')
        options = (given.get("NODE_OPTIONS", ""), f'--require "{loader}"')
        paths = (given.get("NODE_PATH", ""), str(self.modules))
        return {
            "NODE_OPTIONS": " ".join(filter(None, options)),
            "NODE_PATH": os.pathsep.join(filter(None, paths)),
        }


class NpmPackages(Installations[NpmLock, InstalledNpm]):
    """The npm packages of the plugins of this home."""

    kind = "npm"
    folder = "pn"
    what = "npm packages"
    preparing = PackageProblem.npm_packages_preparing
    failed = PackageProblem.npm_packages_install_failed

    @staticmethod
    def read(text: str) -> NpmLock:
        """A lock from its text."""

        return NpmLock.parse(text)

    def find(self, plugin_id: str, lock: NpmLock) -> InstalledNpm | None:
        """The packages of exactly ``lock``, when they are installed."""

        home = self._home(plugin_id, lock)
        return self._made(home) if (home / RECEIPT).is_file() else None

    def _made_of(self, lock: NpmLock) -> str:
        return lock.digest[:12]

    def _made(self, home: Path) -> InstalledNpm:
        return InstalledNpm(home)

    def _build(
        self, home: Path, lock: NpmLock, staging: Staging, report: Callable[[str], None]
    ) -> None:
        packages = lock.packages()
        staging.started(os.getpid())
        (home / MODULES).mkdir(parents=True)
        _Download(home, packages, staging.folder, report).run()
        made = import_map(home / MODULES, [package.place for package in packages])
        (home / IMPORTS_FILE).write_text(json.dumps(made), encoding="utf-8")
        shutil.copyfile(_LOADER_SOURCE, home / _LOADER)


class _Stopped(Exception):
    """Another package failed, so this one is given up."""


class _Download:
    """Fetching the packages of one lock, several at a time."""

    def __init__(
        self,
        home: Path,
        packages: Sequence[LockedNpmPackage],
        scratch: Path,
        report: Callable[[str], None],
    ) -> None:
        self._home, self._scratch, self._report = home, scratch, report
        #: The places of each file, once: a tree can have one package in several.
        self._wanted: dict[str, list[LockedNpmPackage]] = {}
        for package in packages:
            self._wanted.setdefault(package.sha512, []).append(package)
        self._registry = registry()
        self._lock = threading.Lock()
        self._over = threading.Event()
        self._bytes = self._done = 0
        self._said = 0.0

    def run(self) -> None:
        """Fetch and unpack them all.

        Raises:
            PluginPackagesError: One did not come, or is not the accepted file.
        """

        self._say(first=True)
        with ThreadPoolExecutor(max_workers=6) as threads:
            work = [threads.submit(self._one, rows) for rows in self._wanted.values()]
            try:
                for one in work:
                    one.result()
            except BaseException:
                self._over.set()
                threads.shutdown(wait=False, cancel_futures=True)
                # The first that failed by itself says why.
                for one in work:
                    if one.done() and not one.cancelled():
                        problem = one.exception()
                        if problem is not None and not isinstance(problem, _Stopped):
                            raise problem from None
                raise

    def _one(self, rows: list[LockedNpmPackage]) -> None:
        package = rows[0]
        if self._over.is_set():
            raise _Stopped
        file = carried_file(package.sha512)
        fetched = self._scratch / f"{package.sha512[:32]}.tgz"
        if file is None:
            self._registry.download(package.url, package.sha512, fetched, self._got)
        for row in rows:
            unpack(file or fetched, self._home / row.place, f"{row.name} {row.version}")
        fetched.unlink(missing_ok=True)
        with self._lock:
            self._done += 1
        self._say()

    def _got(self, size: int) -> None:
        if self._over.is_set():
            raise _Stopped
        with self._lock:
            self._bytes += size
        self._say()

    def _say(self, *, first: bool = False) -> None:
        """Report how far it is, at most a few times a second."""

        with self._lock:
            now = time.monotonic()
            if not first and now - self._said < 0.3 and self._done < len(self._wanted):
                return
            self._said, count = now, len(self._wanted)
            came = f", {self._bytes / 1_000_000:.1f} MB" if self._bytes else ""
            noun = "npm package" if count == 1 else "npm packages"
            self._report(f"Downloading {noun}: {self._done} of {count}{came}")


def carried_file(sha512: str) -> Path | None:
    """The file this installation brought for a package; ``None``: it is to be downloaded.

    Its bytes are compared like a download's. One that differs is not used.
    """

    from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

    root = bundled_root()
    file = root / CARRIED_FOLDER / f"{sha512[:40]}.tgz" if root is not None else None
    if file is None or not file.is_file():
        return None
    with file.open("rb") as stream:
        same = hashlib.file_digest(stream, "sha512").hexdigest() == sha512
    return file if same else None


def unpack(file: Path, folder: Path, what: str) -> None:
    """Unpack one package's file as ``folder``.

    Only files are taken, as npm does: a link in a package is left out. Nothing leaves the folder.

    Args:
        file: The download, compared with its SHA-512 before.
        folder: Where it goes. What nests in it may be there already.
        what: The package, for a message.

    Raises:
        PluginPackagesError: It is no package, or names a file outside itself.
    """

    try:
        with tarfile.open(file, mode="r:gz") as archive:
            for name, entry in _files(archive):
                stream = archive.extractfile(entry)
                assert stream is not None  # it is a file
                _write(folder / name, stream, executable=bool(entry.mode & 0o111))
        if not (folder / "package.json").is_file():
            raise ValueError("it has no package.json")
    except (tarfile.TarError, zlib.error, EOFError, ValueError, OSError) as exc:
        raise PluginPackagesError(
            PackageProblem.npm_packages_install_failed,
            f"The npm package {what} could not be unpacked: {exc}.",
        ) from exc


def _files(archive: tarfile.TarFile) -> Iterator[tuple[Path, tarfile.TarInfo]]:
    """The files of a package's archive, each with its path in the package."""

    size = count = 0
    for entry in archive:
        if not entry.isfile():
            continue
        # The first folder is `package/`, or what the author called it.
        name = PurePosixPath(*PurePosixPath(entry.name.replace("\\", "/")).parts[1:])
        if not name.parts or name.is_absolute() or ".." in name.parts or ":" in str(name):
            raise ValueError(f"{entry.name!r} is a path outside it")
        size, count = size + entry.size, count + 1
        if size > _MOST_BYTES or count > _MOST_FILES:
            raise ValueError("it is too large")
        yield Path(*name.parts), entry


def _write(path: Path, stream: IO[bytes], *, executable: bool) -> None:
    long = win_extended_path(path.absolute())
    os.makedirs(os.path.dirname(long), exist_ok=True)
    with open(long, "wb") as out:
        shutil.copyfileobj(stream, out)
    if os.name != "nt":
        os.chmod(long, 0o755 if executable else 0o644)
