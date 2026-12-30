"""The package file boundary shared by plugin hashing and installed snapshots."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from clio_agent.platform_paths import win_extended_path

_IGNORED_NAMES = frozenset({".git", "__pycache__", ".venv", "node_modules"})


def _ignored(name: str) -> bool:
    return name in _IGNORED_NAMES or name.endswith(".pyc")


def ignored_package_names(directory: str, names: list[str]) -> set[str]:
    """Return generated names excluded from both snapshots and their digests."""
    del directory
    return {name for name in names if _ignored(name)}


def _package_walk(
    root: Path,
) -> Iterator[tuple[Path, list[os.DirEntry[str]], list[os.DirEntry[str]]]]:
    """Keep scandir's file types instead of probing every name again after os.walk.

    Scan afresh for each pass. Directory enumeration errors must reach the caller:
    an unreadable subtree cannot silently disappear from a trust digest.
    """
    pending = [(root, win_extended_path(root.absolute()))]
    while pending:
        logical, directory = pending.pop()
        directories: list[os.DirEntry[str]] = []
        files: list[os.DirEntry[str]] = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if _ignored(entry.name):
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    # Like os.walk, leave an unclassifiable entry to the file/link checks.
                    is_dir = False
                if is_dir:
                    directories.append(entry)
                else:
                    files.append(entry)
        directories.sort(key=lambda entry: entry.name)
        files.sort(key=lambda entry: entry.name)
        yield logical, directories, files
        # The caller may have changed a directory during the yield (as in os.walk).
        for child in reversed(directories):
            if not os.path.islink(child.path):
                pending.append((logical / child.name, child.path))


def package_files(root: Path) -> Iterator[Path]:
    """Yield package files, pruning generated directories before entering them."""
    for logical, _, files in _package_walk(root):
        for entry in files:
            is_file = os.path.isfile(entry.path) if entry.is_symlink() else entry.is_file()
            if is_file:
                yield logical / entry.name


def outside_link(root: Path) -> Path | None:
    """The first symbolic link in the package that a snapshot must not copy, else None.

    A snapshot copies a link's target, so a file link that leaves ``root`` (absolute, or
    ``..`` up out of a fetched archive) would copy a file of this computer into it. A
    directory link is refused too: copying follows it, and it can loop.
    """
    inside = root.resolve()
    for logical, directories, files in _package_walk(root):
        for entry in [*directories, *files]:
            if entry.is_symlink():
                path = logical / entry.name
                if os.path.isdir(entry.path) or not path.resolve().is_relative_to(inside):
                    return path
    return None


def source_stamp(root: Path) -> str:
    """The version of a local source (a folder or one file) as its file metadata: names,
    sizes and mtimes.

    Recorded at install and compared at start, so an unchanged source is recognised
    from one directory walk without reading or hashing any file (B4). A differing
    stamp means "maybe changed", never "changed": the caller then compares contents.
    """
    import hashlib  # noqa: PLC0415 - only the stamp needs it

    digest = hashlib.sha256()
    for path in (
        [root] if os.path.isfile(win_extended_path(root.absolute())) else package_files(root)
    ):
        info = os.stat(win_extended_path(path.absolute()))
        digest.update(
            f"{path.relative_to(root).as_posix()}\0{info.st_size}\0{info.st_mtime_ns}\n".encode()
        )
    return digest.hexdigest()
