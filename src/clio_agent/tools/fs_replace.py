"""Putting new contents in the place of files, all of them or none.

:func:`replace_files` writes each new version beside its file and moves it into place, so a
reader finds the old file or the new one and never a part of either. A move that fails puts back
those made before it. The file policy decides about every target first, and a target keeps its
permissions.

The policy checks a target by path, and this process is not inside the OS fence that confines the
agent's commands: a command running alongside can swap a checked name, or one of its folders, for a
symlink between the check and the write. So where the system can, a target's folder is held open
and reached without following a link (:func:`_open_parent`), and every step, the file beside the
target included, is relative to it. A link put in the target's place is refused, and one put there
after that is replaced, not followed.

One file cannot be replaced this way: one the account may write in a folder that takes no new file
from it, or does not let the file go. It is written in place, as an editor would, and that is said
(:attr:`WriteNote.written_in_place`). The new bytes are laid over the old and the rest is cut off,
so the file is never empty, but a reader in that moment can find the start of the new with the end
of the old, and so can whoever opens it after a crash. It is the only such case.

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
import tempfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO, Any

from clio_agent.platform_paths import ReplaceBlockedError, atomic_replace, win_extended_path
from clio_agent.runtime import plugin_places
from clio_agent.staged_files import remove_leftovers, staged_name
from clio_agent.tools.file_policy import FilePolicyError, validate_write_path

__all__ = ["Replacement", "WriteNote", "Written", "replace_file", "replace_files"]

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
#: What a folder answers that does not take a new file, and a file that may not be written.
_CLOSED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})
#: What is answered for a file that may be written and not replaced: a folder where only a file's
#: owner may move it, or a file mounted by itself.
_HELD = _CLOSED | {errno.EBUSY}
#: Who may read and write a file beyond its mode, where a system keeps that as an attribute.
_POSIX_ACL = "system.posix_acl_access"
_ACLS = (_POSIX_ACL, "system.nfs4_acl")


class WriteNote(StrEnum):
    """What is worth knowing of a write that went through."""

    #: The folder let no new version take the file's place.
    written_in_place = "written_in_place"
    #: The file had other names (hard links), which still hold what it held.
    other_names_unchanged = "other_names_unchanged"


@dataclass(frozen=True)
class Written:
    """A file that was written, and what is worth knowing of it."""

    target: Path
    notes: tuple[tuple[WriteNote, str], ...] = ()

    def notes_to_wire(self) -> list[dict[str, str]]:
        """The notes as a tool's result and a change's record hold them."""

        return [{"reason": note.value, "message": message} for note, message in self.notes]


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
        self.staged = staged_name(target.name, ".new")
        self.earlier = staged_name(target.name, ".old")
        self.has_earlier = False
        self.moved = False
        self.names = 1
        #: The target held open, and what it held, when it is written in place.
        self.there: int | None = None
        self.held: IO[bytes] | None = None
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
                f"The folder of {self.target} does not take a new file from this account. Nothing "
                "was written.",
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
        try:
            there, facts = self._open_target()
        except FileNotFoundError:
            return  # it is made, or the caller sees that it has gone
        self.names = facts.st_nlink
        try:
            if hasattr(os, "fchown"):
                _keep_owner(descriptor, facts)
                _keep_attributes(there, descriptor, self.target)
                os.fchmod(descriptor, facts.st_mode & 0o7777)
        finally:
            os.close(there)

    def _open_target(self) -> tuple[int, os.stat_result]:
        """The file that is there, held open for writing, and its facts.

        Raises:
            FilePolicyError: It is no file, or may not be written.
            FileNotFoundError: There is none.
        """

        path, at = self._at(self.target.name)
        facts = os.stat(path, follow_symlinks=False, **at)
        if not stat.S_ISREG(facts.st_mode):
            raise _changed(self.target, "is not a regular file")
        flags = (
            os.O_RDWR
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        try:
            return os.open(path, flags | getattr(os, "O_NONBLOCK", 0), **at), facts
        except OSError as exc:
            if exc.errno not in _CLOSED:
                raise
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

    def _hold_in_place(self) -> None:
        """Hold the target open to be written in place, with a copy of what it holds.

        Raises:
            FilePolicyError: It may not be written.
            FileNotFoundError: It is not there.
        """

        self.there, _facts = self._open_target()
        held = tempfile.TemporaryFile()  # noqa: SIM115 - it lives until close()
        self.held = held
        with os.fdopen(os.dup(self.there), "rb") as reader:
            shutil.copyfileobj(reader, held, 1024 * 1024)

    def _write_in_place(self, source: Path | bytes | IO[bytes]) -> None:
        """Lay ``source`` over the target, then cut off what is left of it."""

        assert self.there is not None
        os.lseek(self.there, 0, os.SEEK_SET)
        with os.fdopen(os.dup(self.there), "r+b") as writer:
            if isinstance(source, bytes):
                writer.write(source)
            elif isinstance(source, Path):
                with open(win_extended_path(source), "rb") as reader:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
            else:
                source.seek(0)
                shutil.copyfileobj(source, writer, 1024 * 1024)
            writer.truncate()
            writer.flush()
            os.fsync(writer.fileno())

    def _overwrite(self) -> None:
        try:
            self._write_in_place(self.row.source)
        except OSError:
            assert self.held is not None
            self._write_in_place(self.held)  # what was there
            raise

    @property
    def written(self) -> Written:
        """What was written, and what is worth knowing of it."""

        if self.there is not None:
            message = (
                f"{self.target.name} was written in place: its folder does not let this account "
                "put a new version in the file's place. A program that read it in that moment may "
                "have found a part of both versions."
            )
            logger.warning("%s: %s", WriteNote.written_in_place, self.target)
            return Written(self.target, ((WriteNote.written_in_place, message),))
        if self.names > 1:
            others = self.names - 1
            message = (
                f"{self.target.name} had {others} other name{'s' if others > 1 else ''} (hard "
                f"links), which still hold{'' if others > 1 else 's'} what it held before."
            )
            logger.info("%s: %s", WriteNote.other_names_unchanged, self.target)
            return Written(self.target, ((WriteNote.other_names_unchanged, message),))
        return Written(self.target)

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
        """Write the new contents beside the target, or hold it open where that cannot be."""

        remove_leftovers(
            win_extended_path(self.target.parent), self.target.name, folder_fd=self._folder
        )
        try:
            self._write(self.staged, self.row.source)
        except FilePolicyError as exc:
            if exc.code != "folder_not_writable" or self.row.creates:
                raise
            try:
                self._hold_in_place()
            except FileNotFoundError:
                raise exc from None

    def keep_earlier(self) -> None:
        """Hold the file that is there, for a move that has to be taken back."""

        if self.row.creates or self.there is not None:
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
        if self.there is not None:
            self._overwrite()
        elif self.row.creates:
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
            try:
                self._replace(self.staged, self.target.name)
            except OSError as exc:
                if exc.errno not in _HELD:
                    raise
                self._hold_in_place()
                self._overwrite()
        self.moved = True

    def take_back(self) -> None:
        """Leave the target as it was."""

        if not self.moved:
            return
        if self.held is not None:
            self._write_in_place(self.held)
        elif self.has_earlier:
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
        if self.there is not None:
            os.close(self.there)
        if self.held is not None:
            self.held.close()
        if self._folder is not None:
            os.close(self._folder)


def replace_file(path: str, data: bytes, *, restores: bool = False) -> Written:
    """Make the file at ``path``, or replace what it holds, in one step.

    ``restores`` is :attr:`Replacement.restores`.

    Returns:
        The file that was written (the checked path, and where the policy allows a link, the
        file it names), and what is worth knowing of the write.

    Raises:
        FilePolicyError: It may not be written, its folder takes no new file and has none of
            that name, or another program
            holds it open (Windows). Nothing was written.
        OSError: The disk did not take it. Nothing was written.
    """

    placed = _Placed(Replacement(Path(path), data, restores=restores))
    try:
        placed.stage()
        placed.move()
        written = placed.written
    finally:
        placed.close()
    return written


def replace_files(
    files: Sequence[Replacement], *, unchanged: Callable[[], bool]
) -> tuple[Written, ...] | None:
    """Replace every file, or none of them.

    Args:
        files: What goes where. Each target is checked against the file policy.
        unchanged: Asked once all of it is written beside the targets, just before the first
            is replaced: whether they are still what the caller means to replace.

    Returns:
        What was written, in the order given. ``None``: ``unchanged`` said no, and nothing was
        replaced.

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
            return None
        for one in placed:
            one.keep_earlier()
        try:
            for one in placed:
                one.move()
        except (OSError, FilePolicyError):
            for one in reversed(placed):
                one.take_back()
            raise
        return tuple(one.written for one in placed)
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
