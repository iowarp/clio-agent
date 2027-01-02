"""The files a command left in a format CLIO only reads, which no write policy sees.

A script saves where it likes, and the command that ran it does not name the file, so the folder
itself is looked at once the call has ended: for names alone, folder by folder from the workspace's
down, and no further than :data:`MAX_ENTRIES`. Only a file with an old extension is opened at all. A
copy of an old file that is there is no new document and is left out.
"""

from __future__ import annotations

import logging
import os
from collections import deque
from collections.abc import Iterator
from pathlib import Path

from clio_agent.gact.artifacts.cas import sha256_file
from clio_agent.runtime.old_formats import is_old_format

__all__ = ["MAX_ENTRIES", "left_behind"]

logger = logging.getLogger(__name__)

#: The names one look reads. A workspace with more is looked at from the top as far as this goes.
MAX_ENTRIES = 5000
_NOT_THE_PERSONS = frozenset({"node_modules", "__pycache__"})
#: A file is stamped by a clock that runs a few milliseconds behind the one a call is timed by.
_SLACK_S = 0.05


def left_behind(root: Path, since: float) -> list[Path]:
    """The old-format files under ``root`` that a call which began at ``since`` wrote.

    Args:
        root: The workspace's folder.
        since: When the call began, in seconds since the epoch.

    Returns:
        The files, in the order they were found.
    """
    try:
        there = [(path, path.stat()) for path in _old_files(root)]
        new = [(path, stat) for path, stat in there if stat.st_mtime >= since - _SLACK_S]
        kept = [(path, stat) for path, stat in there if stat.st_mtime < since - _SLACK_S]
        return [
            path
            for path, stat in new
            if not any(
                stat.st_size == other.st_size and sha256_file(path) == sha256_file(earlier)
                for earlier, other in kept
            )
        ]
    except OSError as exc:  # a file went while it was looked at
        logger.info("reason=old_formats_not_checked root=%s error=%s", root, exc)
        return []


def _old_files(root: Path) -> Iterator[Path]:
    folders, left = deque([str(root)]), MAX_ENTRIES
    while folders:
        try:
            with os.scandir(folders.popleft()) as entries:
                for entry in entries:
                    if (left := left - 1) < 0:
                        logger.info("reason=old_formats_partly_checked root=%s", root)
                        return
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.name.startswith(".") and entry.name not in _NOT_THE_PERSONS:
                            folders.append(entry.path)
                    elif is_old_format(entry.name) and entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
        except PermissionError:
            continue
