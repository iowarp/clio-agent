"""Downloads CLIO staged outside its own folders, recorded so ``uninstall --purge`` removes them.

The GitHub Copilot SDK stages its pinned runtime in a per-user cache shared by every
program using the SDK (``~/.cache/github-copilot-sdk/cli/<version>`` on Linux). CLIO
records a version folder there only when its own ``download-runtime`` created it, so a
runtime someone else staged is never removed. The record is a plain text file in CLIO's
config folder, one ``KIND PATH`` line each, which ``install/uninstall.sh`` reads before it
removes that folder::

    copilot-runtime /home/me/.cache/github-copilot-sdk/cli/1.0.112

A record that cannot be written is logged with the typed reason
:data:`STAGED_DOWNLOAD_NOT_RECORDED`; the download itself stands.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from clio_agent import paths

logger = logging.getLogger(__name__)

#: The record's file name inside :func:`clio_agent.paths.user_config_dir`.
RECORD_NAME = "staged-downloads"

#: Typed reason: a staged download could not be recorded, so purge will not remove it.
STAGED_DOWNLOAD_NOT_RECORDED = "staged_download_not_recorded"

COPILOT_RUNTIME = "copilot-runtime"

_LOCK = threading.Lock()


def record_path() -> Path:
    """Where the record lives."""
    return paths.user_config_dir() / RECORD_NAME


def record_staged(kind: str, path: Path) -> bool:
    """Record that CLIO staged ``path``; ``False`` (logged) when it could not."""
    line = f"{kind} {path}"
    target = record_path()
    try:
        with _LOCK:
            existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
            if line not in existing:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
    except OSError as exc:
        logger.warning(
            "⚑ STAGED-DOWNLOAD reason=%s kind=%s path=%s record=%s detail=%s",
            STAGED_DOWNLOAD_NOT_RECORDED,
            kind,
            path,
            target,
            exc,
        )
        return False
    return True


def copilot_runtime_root() -> Path | None:
    """The SDK's folder of staged runtime versions, or ``None`` when CLIO must not own it.

    ``None`` without the SDK, and when ``COPILOT_CLI_EXTRACT_DIR`` points the runtime at a
    folder someone chose (not a shared cache CLIO adds a version to).
    """
    if os.environ.get("COPILOT_CLI_EXTRACT_DIR"):
        return None
    try:
        from copilot._cli_download import get_cache_dir  # noqa: PLC0415
    except ImportError:
        return None
    return get_cache_dir()


def staged_versions(root: Path | None) -> set[Path]:
    """The version folders under ``root`` now."""
    if root is None or not root.is_dir():
        return set()
    return {entry for entry in root.iterdir() if entry.is_dir()}


def record_new_copilot_runtimes(root: Path | None, before: set[Path]) -> list[Path]:
    """Record the version folders that appeared under ``root`` since ``before``."""
    if root is None:
        logger.warning(
            "⚑ STAGED-DOWNLOAD reason=%s kind=%s detail=%s",
            STAGED_DOWNLOAD_NOT_RECORDED,
            COPILOT_RUNTIME,
            "the runtime cache folder is not known to this process "
            "(no SDK here, or COPILOT_CLI_EXTRACT_DIR chose it)",
        )
        return []
    created = sorted(staged_versions(root) - before)
    for path in created:
        record_staged(COPILOT_RUNTIME, path)
    return created


__all__ = [
    "COPILOT_RUNTIME",
    "RECORD_NAME",
    "STAGED_DOWNLOAD_NOT_RECORDED",
    "copilot_runtime_root",
    "record_new_copilot_runtimes",
    "record_path",
    "record_staged",
    "staged_versions",
]
