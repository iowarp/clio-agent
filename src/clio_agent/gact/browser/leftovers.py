"""What a stopped browser download leaves in CLIO's cache, and its removal.

The browser is installed into ``<cache>/browser/playwright-<version>/``, through a temporary
folder there (:mod:`clio_agent.runtime.install_staging`) that takes the place of the system's:
Playwright's installer removes its own only when it finishes. What a killed server left is
removed by the next server that starts (:func:`remove_abandoned`) and by the next install.

An install holds ``.chromium.lock`` in that folder, so nothing here touches a download in
progress in another server of the same home: a folder whose lock is taken is left alone.
"""

from __future__ import annotations

import re
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from clio_agent import paths
from clio_agent.runtime import trace
from clio_agent.runtime.install_staging import remove_partial, remove_unfinished, unfinished

__all__ = ["LOCK_NAME", "half_made", "remove_abandoned"]

#: The lock an install of this folder's browser holds.
LOCK_NAME = ".chromium.lock"
#: The pinned archive's download and its unpacking (``install._fetch_pinned``,
#: ``install._unpack_chromium``), written by the process holding the lock.
_PINNED = (".download-", ".unpack-")
#: A folder Playwright installs a browser or helper into; complete once it has the marker.
_INSTALLED = re.compile(r"(?:chromium|chromium_headless_shell|ffmpeg|winldd)-\d+")
_MARKER = "INSTALLATION_COMPLETE"
#: The bundled runtime's Node.js download (``driver._attempt``): it names its process.
_NODE_PART = re.compile(r"\.node-.+\.(?P<pid>\d+)\.\d+\.part")


def half_made(path: Path) -> bool:
    """Whether ``path``, in a Playwright release's folder, is half of a browser or helper."""
    return path.name.startswith(_PINNED) or bool(
        _INSTALLED.fullmatch(path.name) and not (path / _MARKER).exists()
    )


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
            if not psutil.pid_exists(int(part["pid"])) and remove_partial(path):
                removed.append(path)
        elif path.name.startswith("playwright-") and unfinished(path, half_made):
            try:
                with FileLock(str(path / LOCK_NAME), timeout=0):
                    removed += remove_unfinished(path, half_made)
            except Timeout:
                trace.event(
                    "INSTALL", "unfinished download kept root=%s reason=download_running", path
                )
    return removed
