"""The temporary folder of one installer, and how it goes when the installer does.

A download that is stopped midway leaves hundreds of megabytes. So an installer gets a folder
of its own beside what it installs (``<root>/.staging-*``): the browser's
(:mod:`clio_agent.gact.browser.install`) and a plugin's Python packages
(:mod:`clio_agent.plugins.environments`). It goes when the installer ends, however it ends
(:func:`installer_staging`). What a killed one left is removed by the next that installs into
that root (:func:`remove_unfinished`), which holds the root's lock.

An installer can outlive the process that started it and hold no lock. Each folder names its
installer's process, and while that one runs nothing in the root is removed.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import psutil

from clio_agent.runtime import trace

__all__ = ["Staging", "installer_staging", "remove_partial", "remove_unfinished", "unfinished"]

_PREFIX = ".staging-"
_OWNER = "installer.pid"


class Staging:
    """One installer's temporary folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def env(self) -> dict[str, str]:
        """The variables that make the installer put its temporary files here, on each OS."""
        return dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.folder))

    def started(self, pid: int) -> None:
        """Record the installer using this folder, for a process that finds it abandoned."""
        with contextlib.suppress(psutil.Error):  # it ended already
            created = psutil.Process(pid).create_time()
            (self.folder / _OWNER).write_text(f"{pid} {created}", encoding="utf-8")


@contextmanager
def installer_staging(root: Path) -> Iterator[Staging]:
    """A temporary folder under ``root`` for one installer, removed when it ends.

    It is also removed when the process exits before the block does: a server that stops
    does not wait for its download thread.
    """
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=_PREFIX, dir=root, ignore_cleanup_errors=True
    ) as folder:
        yield Staging(Path(folder))


def _in_use(staging: Path) -> bool:
    """Whether the installer that uses ``staging`` still runs.

    One that ended stays listed until its parent asks about it. In a container whose first
    process never does, that is forever.
    """
    try:
        pid, created = (staging / _OWNER).read_text(encoding="utf-8").split()
        installer = psutil.Process(int(pid))
        return (
            abs(installer.create_time() - float(created)) < 1.0
            and installer.status() != psutil.STATUS_ZOMBIE
        )
    except (OSError, ValueError, psutil.Error):
        return False


def unfinished(root: Path, partial: Callable[[Path], bool] | None = None) -> list[Path]:
    """What stopped installers left in ``root``: their folders, and what ``partial`` knows."""
    entries = list(root.iterdir()) if root.is_dir() else []
    return [
        path
        for path in entries
        if path.name.startswith(_PREFIX) or (partial is not None and partial(path))
    ]


def remove_partial(path: Path) -> bool:
    """Remove one unfinished file or folder; whether it is gone."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
    removed = not path.exists()
    reason = "staging_removed" if removed else "staging_kept"
    trace.event("INSTALL", "unfinished download path=%s reason=%s", path, reason)
    return removed


def remove_unfinished(root: Path, partial: Callable[[Path], bool] | None = None) -> list[Path]:
    """Remove what stopped installers left in ``root``; the caller holds its lock.

    Args:
        root: Where they installed.
        partial: Whether a path directly in ``root`` is half of something they made there.

    Returns:
        The paths removed: none while an installer that outlived its server still runs.
    """
    found = unfinished(root, partial)
    if any(path.name.startswith(_PREFIX) and _in_use(path) for path in found):
        trace.event("INSTALL", "unfinished download kept root=%s reason=installer_running", root)
        return []
    return [path for path in found if remove_partial(path)]
