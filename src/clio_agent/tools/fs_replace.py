"""Putting new contents in the place of files, all of them or none.

:func:`replace_files` writes each new version beside its file and moves it into place, so a
reader finds the old file or the new one and never a part of either. A move that fails puts back
those made before it. The file policy decides about every target first, and a target keeps its
permissions.

The policy checks a target by path, and this process is not inside the OS fence that confines the
agent's commands: a command running alongside can swap a checked name, or one of its folders, for a
symlink between the check and the write. So where the system can, a target's folder is held open
and reached without following a link (:func:`_open_parent`), and every step, the file beside the
target included, is relative to it. The target itself is never opened for writing: a link put in its
place is refused, and one put there after that is replaced, not followed.

On Windows a file another program holds open can often not be replaced. The move is tried again for
about five seconds (:func:`clio_agent.platform_paths.atomic_replace`), and then refused with the
file as it was.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_agent.platform_paths import ReplaceBlockedError, atomic_replace, win_extended_path
from clio_agent.runtime import plugin_places
from clio_agent.tools.file_policy import FilePolicyError, validate_write_path

__all__ = ["Replacement", "replace_file", "replace_files"]

logger = logging.getLogger(__name__)

#: Opens that refuse to follow a symlink relative to a directory descriptor. Windows
#: has neither, and works by path.
_MOVES = (
    hasattr(os, "O_NOFOLLOW")
    and {
        os.open,
        os.link,
        os.unlink,
        os.stat,
    }
    <= os.supports_dir_fd
)
#: ``O_PATH`` walks a directory the account may search but not list; elsewhere a
#: directory is opened for reading.
_WALK_FLAGS = (
    (getattr(os, "O_PATH", 0) or os.O_RDONLY)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
#: Windows links a name as it is; elsewhere that has to be said.
_AS_IT_IS: dict[str, Any] = {} if os.name == "nt" else {"follow_symlinks": False}
#: What a file system without hard links answers.
_NO_LINKS = frozenset({errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK})
#: What a folder answers that does not take a new file.
_CLOSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
#: Who may read and write a file beyond its mode, where a system keeps that as an attribute.
_POSIX_ACL = "system.posix_acl_access"
_ACLS = (_POSIX_ACL, "system.nfs4_acl")


@dataclass(frozen=True)
class Replacement:
    """One file and what it is to hold."""

    target: Path
    #: The new contents, or the file with them, which is copied.
    source: Path | bytes
    #: ``target`` is not there and is made; one that has come since is left alone.
    creates: bool = False
    #: ``source`` is what ``target`` held before, which Undo puts back in whatever format it is.
    restores: bool = False


class _Placed:
    """One target while it is replaced: its folder, and the two files beside it."""

    def __init__(self, row: Replacement) -> None:
        self.row = row
        target = validate_write_path(str(row.target), field="path", restores=row.restores)
        if target.is_symlink():  # the policy allows links: the file it names is replaced
            target = validate_write_path(str(target.resolve()), field="path", restores=row.restores)
        self.target = target
        mark = uuid4().hex[:12]
        self.staged = f".{self.target.name[:80]}.{mark}.new"
        self.earlier = f".{self.target.name[:80]}.{mark}.old"
        self.has_earlier = False
        self.moved = False
        self._folder = _open_parent(self.target) if _MOVES else None

    def _at(self, name: str) -> tuple[str, dict[str, Any]]:
        if self._folder is not None:
            return name, {"dir_fd": self._folder}
        return win_extended_path(self.target.parent / name), {}

    def _pair(self, one: str, other: str) -> tuple[str, str, dict[str, Any]]:
        fds = (
            {} if self._folder is None else {"src_dir_fd": self._folder, "dst_dir_fd": self._folder}
        )
        return self._at(one)[0], self._at(other)[0], fds

    def _write(self, name: str, source: Path | bytes) -> None:
        path, at = self._at(name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(path, flags, 0o666, **at)
        except OSError as exc:
            if exc.errno not in _CLOSED:
                raise
            raise self._refused(
                "folder_not_writable",
                f"The folder of {self.target} does not take a new file from this account. A file "
                "is replaced by putting its new version beside it, so nothing was written and "
                "what was there is unchanged.",
                "Write to a folder this account may write in, or ask the person to allow it.",
            ) from exc
        with os.fdopen(descriptor, "wb") as writer:
            self._like_the_target(writer.fileno())
            if isinstance(source, bytes):
                writer.write(source)
            else:
                with open(win_extended_path(source), "rb") as reader:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            writer.flush()
            os.fsync(writer.fileno())

    def _like_the_target(self, descriptor: int) -> None:
        """Give a new file the owner and the permissions of the one it replaces.

        Raises:
            FilePolicyError: What is there is no file, or may not be written. A file could be
                replaced although it is read-only, so that is asked here.
        """

        if self.row.creates:
            return
        path, at = self._at(self.target.name)
        try:
            facts = os.stat(path, follow_symlinks=False, **at)
        except FileNotFoundError:
            return  # it is made, or the caller sees that it has gone
        if not stat.S_ISREG(facts.st_mode):
            raise _changed(self.target, "is not a regular file")
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            there = os.open(path, flags | getattr(os, "O_NONBLOCK", 0), **at)
        except PermissionError as exc:
            held = os.name == "nt" and facts.st_mode & stat.S_IWRITE
            raise self._refused(
                "file_not_writable",
                f"{self.target} may not be written: "
                + (
                    "another program has it open and lets no other write it, or this account "
                    "has no permission to. "
                    if held
                    else "it is read-only, or this account has no permission to. "
                )
                + "It is unchanged.",
                "Close the file in the other program, or ask the person to allow writing it."
                if held
                else "Write to another file, or ask the person to allow writing this one.",
            ) from exc
        try:
            if hasattr(os, "fchown"):
                _keep_owner(descriptor, facts)
                _keep_attributes(there, descriptor, self.target)
                os.fchmod(descriptor, facts.st_mode & 0o7777)
        finally:
            os.close(there)

    def _refused(self, code: str, message: str, next_action: str) -> FilePolicyError:
        return FilePolicyError(
            code=code,
            message=message,
            field="path",
            path=str(self.target),
            next_action=next_action,
        )

    def _replace(self, one: str, other: str) -> None:
        """Move ``one`` onto ``other``, both in the target's folder."""

        source, target, fds = self._pair(one, other)
        if fds:
            os.replace(source, target, **fds)
            return
        try:
            atomic_replace(source, target)
        except ReplaceBlockedError as exc:
            raise self._refused(
                "file_in_use",
                f"Windows did not let CLIO replace {self.target}: another program has it open, or "
                "its folder does not allow deleting it. CLIO tried for about five seconds, and "
                "the file is unchanged.",
                "Close the file in the other program, then write it again.",
            ) from exc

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

        plugin_places.used(self.target)  # a person's yes to a plugin's file is for one write
        if self.row.creates:
            staged, target, fds = self._pair(self.staged, self.target.name)
            try:
                os.link(staged, target, **_AS_IT_IS, **fds)
            except OSError as exc:
                if exc.errno not in _NO_LINKS:
                    raise
                path, at = self._at(self.target.name)
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666, **at))
                try:
                    self._replace(self.staged, self.target.name)
                except (OSError, FilePolicyError):
                    os.unlink(path, **at)  # the empty file that held the name
                    raise
        else:
            self._replace(self.staged, self.target.name)
        self.moved = True

    def take_back(self) -> None:
        """Leave the target as it was."""

        if not self.moved:
            return
        if self.has_earlier:
            self._replace(self.earlier, self.target.name)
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


def replace_file(path: str, data: bytes, *, restores: bool = False) -> Path:
    """Make the file at ``path``, or replace what it holds, in one step.

    ``restores`` is :attr:`Replacement.restores`.

    Returns:
        The file that was written: the checked path, and where the policy allows a link, the
        file it names.

    Raises:
        FilePolicyError: It may not be written, its folder takes no new file, or another program
            holds it open (Windows). Nothing was written.
        OSError: The disk did not take it. Nothing was written.
    """

    placed = _Placed(Replacement(Path(path), data, restores=restores))
    try:
        placed.stage()
        placed.move()
    finally:
        placed.close()
    return placed.target


def replace_files(files: Sequence[Replacement], *, unchanged: Callable[[], bool]) -> bool:
    """Replace every file, or none of them.

    Args:
        files: What goes where. Each target is checked against the file policy.
        unchanged: Asked once all of it is written beside the targets, just before the first
            is replaced: whether they are still what the caller means to replace.

    Returns:
        ``False``: ``unchanged`` said no, and nothing was replaced.

    Raises:
        FilePolicyError: A target may not be written, or another program holds it open
            (Windows). Every target is as it was.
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
        except (OSError, FilePolicyError):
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


def _keep_owner(descriptor: int, facts: os.stat_result) -> None:
    """Give a file another's owner and group, or as much of it as this account may."""

    try:
        os.fchown(descriptor, facts.st_uid, facts.st_gid)
    except PermissionError:  # another's file, which the person may write: it becomes theirs
        with suppress(PermissionError):
            os.fchown(descriptor, -1, facts.st_gid)


def _keep_attributes(there: int, descriptor: int, target: Path) -> None:
    """Carry over who may use the file beyond its mode, and the attributes people set on it."""

    if not hasattr(os, "listxattr"):  # not Linux
        return
    try:
        kept = [name for name in os.listxattr(there) if name in _ACLS or name.startswith("user.")]
        for name in kept:
            os.setxattr(descriptor, name, os.getxattr(there, name))
        if _POSIX_ACL not in kept and _POSIX_ACL in os.listxattr(descriptor):
            os.removexattr(descriptor, _POSIX_ACL)  # the folder's default, not this file's
    except OSError as exc:
        if exc.errno not in _NO_LINKS:  # else: it keeps none
            logger.warning("an attribute of %s was not carried over: %s", target, exc)


def _open_parent(target: Path) -> int:
    """A descriptor of the folder of the checked ``target``, reached without following a link.

    The caller closes it.

    Raises:
        FilePolicyError: ``symlink_denied``: a part of the path changed since the check.
    """

    folder = os.open(target.anchor, _WALK_FLAGS & ~getattr(os, "O_NOFOLLOW", 0))
    try:
        for part in target.parent.parts[1:]:
            inner = _open_step(part, _WALK_FLAGS, folder, target)
            os.close(folder)
            folder = inner
    except BaseException:
        os.close(folder)
        raise
    return folder


def _open_step(name: str, flags: int, dir_fd: int, target: Path, *, mode: int = 0o777) -> int:
    try:
        return os.open(name, flags, mode, dir_fd=dir_fd)
    except OSError as exc:
        # A symlink met without following it: ELOOP for the file, ENOTDIR for a
        # folder (O_DIRECTORY), EMLINK on FreeBSD.
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise _changed(target, "became a symlink or stopped being a folder") from exc
        raise


def _changed(target: Path, what: str) -> FilePolicyError:
    return FilePolicyError(
        code="symlink_denied",
        message=f"The path changed after the file policy checked it; a part of it {what}: {target}",
        field="path",
        path=str(target),
        next_action="Write to a real file inside an allowed root.",
    )
