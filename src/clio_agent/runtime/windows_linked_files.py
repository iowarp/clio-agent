"""Opens the packages of a Python environment to a container, file by file.

``uv`` fills an environment with links to the files of its cache. All links of a file share one
access list, and it holds what the file was given in the folder it was first put in, or what a
later change to *another* folder with a link to it passed on. So the entry on an environment's
folder opens the folder and not the packages in it: a program saw ``fastmcp`` and was refused its
first file. An entry of the file's own holds under every one of its names, and no folder takes it
away again.

What is looked at is each package's ``METADATA``, which gets its entry last. So a start looks at
one file for each package, and a package that was added since is opened then.
"""

from __future__ import annotations

import csv
import logging
import os
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

_WORKERS = 8
#: The environments looked at, as their folder of packages was then.
_SEEN: dict[tuple[Path, str], int] = {}


class Lists(Protocol):
    """Reads and changes the access lists of files."""

    def readable(self, path: str, sid: str, *, own: bool) -> bool:
        """Whether ``sid`` may read ``path``; with ``own`` by an entry of the file's own."""

    def let_read(self, path: str, sid: str) -> None:
        """Give ``path`` an entry of its own that lets ``sid`` read it."""


def packages_folder(root: Path) -> Path | None:
    """The folder of ``root``'s Python packages, when it has one."""
    inside = root / "Lib" / "site-packages"
    if inside.is_dir():
        return inside
    return root if root.is_dir() and next(root.glob("*.dist-info"), None) else None


def open_packages(root: Path, sid: str, lists: Callable[[], Lists] | None = None) -> int:
    """Let ``sid`` read the linked files of the packages in ``root``; how many it took.

    Raises:
        OSError: Windows refused one.
    """
    folder = packages_folder(root)
    if folder is None or _SEEN.get((folder, sid)) == (seen := folder.stat().st_mtime_ns):
        return 0
    started, made = time.perf_counter(), 0
    using = lists() if lists else _windows()

    def closed(path: Path) -> bool:
        try:
            linked = path.stat().st_nlink > 1
        except FileNotFoundError:
            return False  # a file the package has lost, which nothing can read
        return not using.readable(str(path), sid, own=linked)

    def give(path: Path) -> int:
        if not closed(path):
            return 0
        using.let_read(str(path), sid)
        return 1

    with ThreadPoolExecutor(_WORKERS) as pool:
        for package in folder.glob("*.dist-info"):
            mark = package / "METADATA"
            if closed(mark):
                made += sum(pool.map(give, _files(folder, package))) + give(mark)
    _SEEN[folder, sid] = seen
    if made:
        ms = (time.perf_counter() - started) * 1000
        logger.info("sandbox packages opened folder=%s files=%d ms=%.1f", folder, made, ms)
    return made


def _files(folder: Path, package: Path) -> Iterator[Path]:
    """What the package's own list names, without its ``METADATA``."""
    try:
        with (package / "RECORD").open(encoding="utf-8", newline="") as stream:
            names = [row[0] for row in csv.reader(stream) if row]
    except FileNotFoundError:
        return
    for name in names:
        path = Path(os.path.normpath(folder / name))
        if path != package / "METADATA":
            yield path


def _windows() -> Lists:
    from clio_agent.runtime.acl_parallel import FileLists  # noqa: PLC0415 - Windows only

    return FileLists()


__all__ = ["Lists", "open_packages", "packages_folder"]
