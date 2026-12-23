"""Snapshot copy/hard-link and git-plugin prefetch helpers for :mod:`clio_agent.plugins.store`."""

from __future__ import annotations

import os
import shutil
import stat
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

from clio_agent.platform_paths import (
    remove_tree,
    rename_extended,
    win_extended_path,
)

from .marketplace import GitPin
from .package_files import ignored_package_names
from .sources import FetchedSource, fetch


def _mark_readonly(path: str) -> None:
    """Clear write bits on a shared immutable inode so in-place writes fail with PermissionError."""
    mode = stat.S_IMODE(os.stat(path).st_mode)
    readonly = mode & ~0o222
    if readonly != mode:
        os.chmod(path, readonly)


def _link_or_copy(src: str, dst: str) -> None:
    """Hard-link an immutable cached file on the same volume (read-only); fall back to ``copy2``."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)
    else:
        _mark_readonly(dst)


def _copy_tree(source: Path, target: Path, *, link_immutable: bool = False) -> None:
    """Copy ``source`` to the content-addressed ``target``, once, however many install it.

    Each copy stages in its own folder, so concurrent installs of the same content never
    share one; the first to finish names it, and the others find it there and drop theirs.
    When ``link_immutable`` is true (a commit-pinned tree inside ``sources/``), files are
    hard-linked read-only on the same filesystem so zero bytes are rewritten, Windows
    Defender does not re-scan every file, and any accidental in-place write fails loudly.
    """

    if target.exists():
        return
    staging = target.with_name(f"{target.name}.partial-{uuid.uuid4().hex[:12]}")
    try:
        _copy_files(
            win_extended_path(source.absolute()),
            win_extended_path(staging.absolute()),
            link_immutable=link_immutable,
        )
        rename_extended(staging, target)
    except OSError:
        with suppress(OSError):
            remove_tree(staging)
        if not target.is_dir():
            raise
        # Another install of the same content finished first: its copy is identical.


def _copy_files(source: str, target: str, *, link_immutable: bool = False) -> None:
    """``shutil.copytree(source, target, ignore=ignored_package_names)``, files placed in parallel.

    The same tree and metadata (symlinks followed, ``copy2`` times kept, directory stats
    last). Worker concurrency is bounded so background marketplace installs do not starve
    foreground turns or thrash real-time AV scanners.
    """

    files: list[tuple[str, str]] = []
    directories: list[tuple[str, str]] = []
    for directory, subdirs, names in os.walk(source, followlinks=True, onerror=_raise):
        ignored = ignored_package_names(directory, [*subdirs, *names])
        subdirs[:] = [name for name in subdirs if name not in ignored]
        relative = os.path.relpath(directory, source)
        destination = target if relative == os.curdir else os.path.join(target, relative)
        os.makedirs(destination)
        directories.append((directory, destination))
        files.extend(
            (os.path.join(directory, name), os.path.join(destination, name))
            for name in names
            if name not in ignored
        )
    if files:

        def _copy_file(src: str, dst: str) -> None:
            shutil.copy2(src, dst)

        place = _link_or_copy if link_immutable else _copy_file
        workers = min(8, max(2, os.cpu_count() or 2), len(files))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="clio-snapshot") as pool:
            for future in [pool.submit(place, src, dst) for src, dst in files]:
                future.result()
    for directory, destination in reversed(directories):
        shutil.copystat(directory, destination)


def _raise(error: OSError) -> None:
    raise error


class _Prefetch:
    """A marketplace's pinned git plugins, fetched in parallel while its snapshot is made.

    Started from the marketplace's index, before the copy and the read; each fetch is the
    one :meth:`PluginStore._git_plugins` would make, and a pin not started here is fetched
    there as before.
    """

    def __init__(self, pins: list[GitPin], cache: Path) -> None:
        self._cache = cache
        wanted = list(dict.fromkeys((pin.url, pin.commit) for pin in pins))
        self._pool = (
            ThreadPoolExecutor(
                max_workers=min(16, len(wanted)), thread_name_prefix="clio-plugin-fetch"
            )
            if wanted
            else None
        )
        import contextvars  # noqa: PLC0415

        self._futures: dict[tuple[str, str], Future[FetchedSource]] = {
            key: self._pool.submit(
                contextvars.copy_context().run,
                fetch,
                key[0],
                cache=cache,
                commit=key[1],
                declared=True,
            )
            for key in wanted
            if self._pool is not None
        }

    def get(self, pin: GitPin) -> FetchedSource:
        future = self._futures.get((pin.url, pin.commit))
        if future is None:
            return fetch(pin.url, cache=self._cache, commit=pin.commit, declared=True)
        return future.result()

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
