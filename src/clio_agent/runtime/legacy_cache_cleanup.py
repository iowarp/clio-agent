"""Non-blocking background removal of legacy long-named cache folders on upgrade.

When CLIO shortens cache directory names (e.g. ``document-runtime`` -> ``dr``,
``mcp-project-envs`` -> ``mcp``, ``mcp-uv-cache`` -> ``uv``), existing installations would
otherwise keep both the old and new trees on disk. The private LibreOffice that earlier
versions downloaded is such a tree too, with nothing in its place; one the person installed
is not CLIO's and stays. This module removes the superseded directories in a daemon
background thread so startup is never blocked and locked files are safely ignored for a
later retry.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from clio_agent import paths
from clio_agent.platform_paths import rmtree_extended

logger = logging.getLogger(__name__)

# Legacy directory names under user_cache_dir() superseded by cache\{dr,mcp,uv}\.
LEGACY_USER_CACHE_DIRS: tuple[str, ...] = (
    "document-runtime",
    "mcp-project-envs",
    "mcp-uv-cache",
    # The private LibreOffice, its profiles under both of their names, and its font cache.
    "document-office",
    "document-office-profiles",
    "lo",
    "office-fontconfig",
)

# Legacy directory names that may also live under a redirected Windows mcp_build_cache_dir().
LEGACY_MCP_CACHE_DIRS: tuple[str, ...] = (
    "mcp-project-envs",
    "mcp-uv-cache",
)

_LOCK = threading.Lock()
_STARTED_ROOTS: set[str] = set()


def _candidate_targets(
    cache_dir: Path | None = None,
    mcp_cache_dir: Path | None = None,
) -> list[Path]:
    user_cache = cache_dir if cache_dir is not None else paths.user_cache_dir()
    mcp_cache = mcp_cache_dir if mcp_cache_dir is not None else paths.mcp_build_cache_dir()
    targets: list[Path] = []
    seen: set[Path] = set()
    for name in LEGACY_USER_CACHE_DIRS:
        candidate = user_cache / name
        if candidate not in seen:
            seen.add(candidate)
            targets.append(candidate)
    # The font cache of the oldest private copies was a folder beside the cache.
    targets.append(user_cache.parent / "clio-office-fontconfig")
    if mcp_cache != user_cache:
        for name in LEGACY_MCP_CACHE_DIRS:
            candidate = mcp_cache / name
            if candidate not in seen:
                seen.add(candidate)
                targets.append(candidate)
    return targets


def remove_legacy_cache_dirs(
    cache_dir: Path | None = None,
    mcp_cache_dir: Path | None = None,
) -> list[Path]:
    """Delete any present legacy cache folders, returning the paths removed."""
    removed: list[Path] = []
    for target in _candidate_targets(cache_dir=cache_dir, mcp_cache_dir=mcp_cache_dir):
        if not target.exists():
            continue
        try:
            rmtree_extended(target, ignore_errors=True)
            if not target.exists():
                removed.append(target)
                logger.info("legacy_cache_cleanup removed=%s", target)
            else:
                logger.debug("legacy_cache_cleanup partial=%s (in use; will retry)", target)
        except OSError as exc:
            logger.debug("legacy_cache_cleanup skipped=%s err=%r", target, exc)
    return removed


def start_legacy_cache_cleanup(
    cache_dir: Path | None = None,
    mcp_cache_dir: Path | None = None,
) -> threading.Thread | None:
    """Spawn a daemon thread to remove legacy cache folders, at most once per cache root."""
    user_cache = cache_dir if cache_dir is not None else paths.user_cache_dir()
    mcp_cache = mcp_cache_dir if mcp_cache_dir is not None else paths.mcp_build_cache_dir()
    targets = [t for t in _candidate_targets(user_cache, mcp_cache) if t.exists()]
    if not targets:
        return None
    key = f"{user_cache}|{mcp_cache}"
    with _LOCK:
        if key in _STARTED_ROOTS:
            return None
        _STARTED_ROOTS.add(key)

    def _run() -> None:
        remove_legacy_cache_dirs(cache_dir=user_cache, mcp_cache_dir=mcp_cache)

    thread = threading.Thread(target=_run, name="clio-legacy-cache-cleanup", daemon=True)
    thread.start()
    return thread
