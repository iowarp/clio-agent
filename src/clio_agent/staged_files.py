"""The files CLIO writes beside another before it takes its place, and those a crash left.

A file is replaced by writing its new version beside it and moving that into place. When CLIO is
killed in between, the file it was writing stays behind. Its name says that it is CLIO's, which
computer and process wrote it, and for which file, so a leftover is told from a file of a person's
and from one that is being written now.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import socket
import stat
import time
from collections.abc import Iterable
from functools import cache
from uuid import uuid4

__all__ = ["remove_leftovers", "remove_leftovers_under", "staged_name"]

logger = logging.getLogger(__name__)

#: As much of a file's name as its staged file carries, so that the whole fits in a name.
_NAME_BYTES = 120
_STAGED = re.compile(
    r"^\.(?P<name>.+)\.clio-(?P<computer>[0-9a-f]{8})-(?P<process>[0-9]+)-[0-9a-f]{8}"
    r"\.(?:new|old|tmp)$",
    re.DOTALL,
)
#: How old a file must be to be a leftover when its writer cannot be asked for: it is on another
#: computer, or its process number belongs to another program by now. Unit: seconds.
_ABANDONED_AFTER_S = 3600.0
#: Holds content by its hash: many files, and none that is replaced.
_SKIPPED_FOLDERS = frozenset({"cas", "node_modules"})


@cache
def _computer() -> str:
    return hashlib.sha256(socket.gethostname().encode()).hexdigest()[:8]


def _carried(name: str) -> str:
    return name.encode("utf-8", "surrogateescape")[:_NAME_BYTES].decode("utf-8", "ignore")


def staged_name(name: str, suffix: str) -> str:
    """A new name for a file written beside ``name``; ``suffix`` is ``.new``, ``.old`` or ``.tmp``."""

    return f".{_carried(name)}.clio-{_computer()}-{os.getpid()}-{uuid4().hex[:8]}{suffix}"


def _is_abandoned(found: re.Match[str], modified: float) -> bool:
    import psutil  # noqa: PLC0415

    process = int(found["process"])
    if found["computer"] == _computer() and process != os.getpid():
        try:
            if not psutil.pid_exists(process):
                return True
        except (OverflowError, ValueError):  # no process has that number
            return True
    return time.time() - modified > _ABANDONED_AFTER_S


def _remove(folder: str, names: Iterable[str], folder_fd: int | None) -> list[str]:
    removed = []
    for name in names:
        found = _STAGED.match(name)
        if found is None:
            continue
        path = name if folder_fd is not None else os.path.join(folder, name)
        try:
            facts = os.stat(path, dir_fd=folder_fd, follow_symlinks=False)
            if stat.S_ISREG(facts.st_mode) and _is_abandoned(found, facts.st_mtime):
                os.unlink(path, dir_fd=folder_fd)
                removed.append(name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("a leftover of CLIO's in %s could not be removed: %s", folder, exc)
    if removed:
        logger.info("removed %d leftover(s) of an interrupted write in %s", len(removed), folder)
    return removed


def remove_leftovers(folder: str, name: str, *, folder_fd: int | None = None) -> list[str]:
    """Remove what interrupted writes of the file ``name`` left in ``folder``.

    ``folder_fd`` is the folder held open, where the caller reached it that way. A folder that
    may not be listed is left as it is. Returns the names removed.
    """

    try:
        if folder_fd is None:
            names = os.listdir(folder)
        else:
            held = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=folder_fd)
            try:
                names = os.listdir(held)
            finally:
                os.close(held)
    except OSError as exc:
        logger.debug("leftovers in %s were not looked for: %s", folder, exc)
        return []
    start = f".{_carried(name)}.clio-"
    return _remove(folder, [one for one in names if one.startswith(start)], folder_fd)


def remove_leftovers_under(root: str, depth: int) -> list[str]:
    """Remove every leftover in ``root``, one of CLIO's own folders, and ``depth`` levels below."""

    names, folders = [], []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    names.append(entry.name)
                if depth and entry.is_dir(follow_symlinks=False):
                    folders.append(entry)
    except OSError as exc:
        logger.debug("leftovers in %s were not looked for: %s", root, exc)
        return []
    removed = _remove(root, names, None)
    for folder in folders:
        if folder.name not in _SKIPPED_FOLDERS:
            removed += remove_leftovers_under(folder.path, depth - 1)
    return removed
