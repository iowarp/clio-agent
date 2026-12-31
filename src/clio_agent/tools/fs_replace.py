"""Putting new contents in the place of files, all of them or none.

:func:`replace_files` writes each new version beside its file and moves it into place, so a
reader finds the old file or the new one and never a part of either. A move that fails puts back
those made before it. The file policy decides about every target first, and a target keeps its
permissions.

Where the system can, a target's folder is held open and reached without following a link, as
:mod:`clio_agent.tools.fs_write` does, and every step is relative to it.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import plugin_places
from clio_agent.tools.file_policy import validate_write_path
from clio_agent.tools.fs_write import DESCRIPTOR_WRITES, open_parent

__all__ = ["Replacement", "replace_files"]

logger = logging.getLogger(__name__)

_MOVES = DESCRIPTOR_WRITES and {os.link, os.unlink, os.stat} <= os.supports_dir_fd
#: Windows links a name as it is; elsewhere that has to be said.
_AS_IT_IS: dict[str, Any] = {} if os.name == "nt" else {"follow_symlinks": False}
#: What a file system without hard links answers.
_NO_LINKS = frozenset({errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK})


@dataclass(frozen=True)
class Replacement:
    """One file and what it is to hold."""

    target: Path
    #: The file with the new contents. It is copied.
    source: Path
    #: ``target`` is not there and is made; one that has come since is left alone.
    creates: bool = False


class _Placed:
    """One target while it is replaced: its folder, and the two files beside it."""

    def __init__(self, row: Replacement) -> None:
        self.row = row
        target = validate_write_path(str(row.target), field="path")
        if target.is_symlink():  # the policy allows links: the file it names is replaced
            target = validate_write_path(str(target.resolve()), field="path")
        self.target = target
        mark = uuid4().hex[:12]
        self.staged = f".{self.target.name[:80]}.{mark}.new"
        self.earlier = f".{self.target.name[:80]}.{mark}.old"
        self.has_earlier = False
        self.moved = False
        self._folder = open_parent(self.target) if _MOVES else None

    def _at(self, name: str) -> tuple[str, dict[str, Any]]:
        if self._folder is not None:
            return name, {"dir_fd": self._folder}
        return win_extended_path(self.target.parent / name), {}

    def _pair(self, one: str, other: str) -> tuple[str, str, dict[str, Any]]:
        fds = (
            {} if self._folder is None else {"src_dir_fd": self._folder, "dst_dir_fd": self._folder}
        )
        return self._at(one)[0], self._at(other)[0], fds

    def _write(self, name: str, source: Path) -> None:
        path, at = self._at(name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        with (
            open(win_extended_path(source), "rb") as reader,
            os.fdopen(os.open(path, flags, 0o666, **at), "wb") as writer,
        ):
            self._like_the_target(writer.fileno())
            shutil.copyfileobj(reader, writer, 1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())

    def _like_the_target(self, descriptor: int) -> None:
        """Give a new file the owner and the permissions of the one it replaces."""

        if self.row.creates or not hasattr(os, "fchown"):
            return
        path, at = self._at(self.target.name)
        facts = os.stat(path, follow_symlinks=False, **at)
        with suppress(PermissionError):  # another's file, which the person may write: it is theirs
            os.fchown(descriptor, facts.st_uid, facts.st_gid)
        os.fchmod(descriptor, facts.st_mode & 0o7777)

    def stage(self) -> None:
        """Write the new contents beside the target."""

        self._write(self.staged, self.row.source)

    def keep_earlier(self) -> None:
        """Hold the file that is there, for a move that has to be taken back."""

        if self.row.creates:
            return
        old, name, fds = self._pair(self.target.name, self.earlier)
        try:
            os.link(old, name, **_AS_IT_IS, **fds)
        except OSError as exc:
            if exc.errno not in _NO_LINKS and os.name != "nt":
                raise
            self._write(self.earlier, self.target)
        self.has_earlier = True

    def move(self) -> None:
        """Put the new contents in place."""

        plugin_places.used(self.target)
        staged, target, fds = self._pair(self.staged, self.target.name)
        if self.row.creates:
            try:
                os.link(staged, target, **_AS_IT_IS, **fds)
            except OSError as exc:
                if exc.errno not in _NO_LINKS:
                    raise
                path, at = self._at(self.target.name)
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666, **at))
                os.replace(staged, target, **fds)
        else:
            os.replace(staged, target, **fds)
        self.moved = True

    def take_back(self) -> None:
        """Leave the target as it was."""

        if not self.moved:
            return
        if self.has_earlier:
            earlier, target, fds = self._pair(self.earlier, self.target.name)
            os.replace(earlier, target, **fds)
        else:
            path, at = self._at(self.target.name)
            os.unlink(path, **at)

    def close(self) -> None:
        """Remove what is beside the target."""

        for name in (self.staged, self.earlier):
            path, at = self._at(name)
            with suppress(FileNotFoundError):
                os.unlink(path, **at)
        if self._folder is not None:
            os.close(self._folder)


def replace_files(files: Sequence[Replacement], *, unchanged: Callable[[], bool]) -> bool:
    """Replace every file, or none of them.

    Args:
        files: What goes where. Each target is checked against the file policy.
        unchanged: Asked once all of it is written beside the targets, just before the first
            is replaced: whether they are still what the caller means to replace.

    Returns:
        ``False``: ``unchanged`` said no, and nothing was replaced.

    Raises:
        FilePolicyError: A target may not be written.
        OSError: A file could not be written, or one to be made is there. Every target is as it
            was.
    """

    placed: list[_Placed] = []
    try:
        for row in files:
            placed.append(_Placed(row))
            placed[-1].stage()
        if not unchanged():
            return False
        for one in placed:
            one.keep_earlier()
        try:
            for one in placed:
                one.move()
        except OSError:
            for one in reversed(placed):
                one.take_back()
            raise
        return True
    finally:
        for one in placed:
            try:
                one.close()
            except OSError:
                logger.warning("a file beside %s could not be removed", one.target, exc_info=True)
