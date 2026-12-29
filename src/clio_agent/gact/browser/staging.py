"""Where the browser's download keeps its unfinished files, and how they are removed.

Playwright's installer downloads into a ``playwright-download-*`` folder of the system's
temporary directory and removes it only when it finishes, so a server stopped midway left
about 200 MB there each time. CLIO gives the installer a temporary folder of its own under
the browser cache (``<cache>/browser/playwright-<version>/.staging-*``). It goes when the
installer ends, however it ends (:func:`installer_staging`). What a killed server left is
removed by the next server that starts (:func:`remove_abandoned`) and by the next install
(:func:`remove_unfinished`).

An install holds ``.chromium.lock`` in that folder, so nothing here touches a download in
progress in another server of the same home: a folder whose lock is taken is left alone.
The installer can outlive a killed server and hold no lock; each staging folder names its
installer's process, and while that one runs the folder is left alone too.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from clio_agent import paths
from clio_agent.runtime import trace

__all__ = ["LOCK_NAME", "Staging", "installer_staging", "remove_abandoned", "remove_unfinished"]

#: The lock an install of this folder's browser holds.
LOCK_NAME = ".chromium.lock"
_PREFIX = ".staging-"
_OWNER = "installer.pid"
#: The pinned archive's download and its unpacking (``install._fetch_pinned``,
#: ``install._unpack_chromium``), written by the process holding the lock.
_PINNED = (".download-", ".unpack-")
#: A folder Playwright installs a browser or helper into; complete once it has the marker.
_INSTALLED = re.compile(r"(?:chromium|chromium_headless_shell|ffmpeg|winldd)-\d+")
_MARKER = "INSTALLATION_COMPLETE"
#: The bundled runtime's Node.js download (``driver._attempt``): it names its process.
_NODE_PART = re.compile(r"\.node-.+\.(?P<pid>\d+)\.\d+\.part")


class Staging:
    """One installer's temporary folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def env(self) -> dict[str, str]:
        """The variables that make the installer put its temporary files here, on each OS."""
        return dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(self.folder))

    def started(self, pid: int) -> None:
        """Record the installer using this folder, for a server that finds it abandoned."""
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
    """Whether the installer that uses ``staging`` still runs."""
    try:
        pid, created = (staging / _OWNER).read_text(encoding="utf-8").split()
        return abs(psutil.Process(int(pid)).create_time() - float(created)) < 1.0
    except (OSError, ValueError, psutil.Error):
        return False


def _unfinished(root: Path) -> list[Path]:
    found = []
    for path in root.iterdir() if root.is_dir() else ():
        partial = path.name.startswith((_PREFIX, *_PINNED))
        incomplete = _INSTALLED.fullmatch(path.name) and not (path / _MARKER).exists()
        if partial or incomplete:
            found.append(path)
    return found


def _remove(path: Path) -> bool:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
    removed = not path.exists()
    trace.event(
        "BROWSER",
        "unfinished download path=%s reason=%s",
        path,
        "browser_staging_removed" if removed else "browser_staging_kept",
    )
    return removed


def remove_unfinished(root: Path) -> list[Path]:
    """Remove what unfinished installs left in ``root``; the caller holds its lock.

    Returns:
        The paths removed: none while an installer that outlived its server still runs.
    """
    found = _unfinished(root)
    if any(path.name.startswith(_PREFIX) and _in_use(path) for path in found):
        trace.event("BROWSER", "unfinished download kept root=%s reason=installer_running", root)
        return []
    return [path for path in found if _remove(path)]


def remove_abandoned() -> list[Path]:
    """Remove the downloads that servers killed midway left in this home's browser cache.

    Returns:
        The paths removed. A folder another server is downloading into is left alone.
    """
    cache = paths.user_cache_dir() / "browser"
    removed: list[Path] = []
    for path in sorted(cache.iterdir()) if cache.is_dir() else ():
        part = _NODE_PART.fullmatch(path.name)
        if part is not None:
            if not psutil.pid_exists(int(part["pid"])) and _remove(path):
                removed.append(path)
        elif path.name.startswith("playwright-") and _unfinished(path):
            try:
                with FileLock(str(path / LOCK_NAME), timeout=0):
                    removed += remove_unfinished(path)
            except Timeout:
                trace.event(
                    "BROWSER", "unfinished download kept root=%s reason=download_running", path
                )
    return removed
