"""The one policy-checked text write behind the agent's file tools and Undo."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from pathlib import Path
from typing import Any

from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import plugin_places
from clio_agent.tools.file_policy import (
    FileAccessPolicy,
    FilePolicyError,
    validate_non_empty_string,
)

#: Opens that refuse to follow a symlink relative to a directory descriptor. Windows
#: has neither, and keeps the path-based write.
DESCRIPTOR_WRITES = hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd
#: ``O_PATH`` walks a directory the account may search but not list; elsewhere a
#: directory is opened for reading.
_WALK_FLAGS = (
    (getattr(os, "O_PATH", 0) or os.O_RDONLY)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def write_text_with_policy(path: str, new_content: str) -> dict[str, Any]:
    """Write text after enforcing CLIO's write file policy.

    This is the single implementation behind the agent's ``fs_write_file`` and
    ``fs_edit_file`` tools and the person's ``/diffs/revert`` (Undo). Callers
    may add their own permission prompts or audit records before invoking it.

    The bytes on disk are the author's bytes, verbatim: they are written in binary
    mode. Python's text-mode newline translation, under its default
    ``newline=None``, rewrites every ``\\n`` to ``os.linesep`` — i.e. to ``\\r\\n``
    on Windows. That translation is silent corruption for any consumer that is
    not Windows: observed live (p5run2) when a compute expert authored a POSIX
    shell script here, the file's bytes were staged to a Linux cluster, and
    the job died on ``hostname\\r: not found`` while the following ``echo`` line
    still printed, because a trailing CR is invisible. A caller that genuinely
    wants CRLF puts CRLF in ``new_content`` and now gets exactly that.

    The return dict carries ``sha256`` — the content hash of the bytes actually
    on disk after the write (mechanism ``harness``: the write is the evidence).
    The hash is taken of the on-disk bytes (not the pre-encode string) so it
    equals what a consumer re-hashing the file computes, which is the whole
    point of provenance (detection). The gact-side caller mints the
    ``artifact.created`` record from it (#966 S1 seam b).
    """

    body = new_content if isinstance(new_content, str) else str(new_content)
    return write_bytes_with_policy(path, body.encode("utf-8"))


def write_bytes_with_policy(path: str, data: bytes) -> dict[str, Any]:
    """Write ``data`` as it is, through the same policy and with the same result as
    :func:`write_text_with_policy`."""

    validate_non_empty_string(path, field="path")
    policy = FileAccessPolicy.from_env()
    target = policy.validate_write(path, field="path")
    if policy.allow_symlinks and target.is_symlink():
        # The policy checked the link's folder, not where the link points.
        target = policy.validate_write(str(target.resolve()), field="path")
    plugin_places.used(target)  # a person's yes to writing a plugin's file is for one write
    if DESCRIPTOR_WRITES:
        on_disk = _write_no_follow(target, data)
    else:
        # A validated parent directory can still be short enough to pass policy
        # while the full target path (parent + filename) exceeds Windows' 260-char
        # ``MAX_PATH`` -- win_extended_path is a no-op off win32.
        with open(win_extended_path(target), "wb") as handle:
            handle.write(data)
        with open(win_extended_path(target), "rb") as handle:
            on_disk = handle.read()
    return {
        "path": str(target),
        # #1247: the same value under the RECOGNIZED result-designation key.
        # The designation vocabulary deliberately excludes bare ``path`` (it
        # commonly echoes an INPUT). The writer KNOWS it wrote; declaring
        # ``written_path`` makes seam (a) mint the agent's writes, which is what
        # puts the generated edge on the transform record.
        "written_path": str(target),
        "size_bytes": len(on_disk),
        "sha256": hashlib.sha256(on_disk).hexdigest(),
        "ok": True,
    }


def _write_no_follow(target: Path, data: bytes) -> bytes:
    """Write ``data`` to the checked ``target`` and return the bytes read back.

    The policy checked ``target`` by path, and this process is not inside the OS
    fence that confines the agent's commands. A command running alongside can
    swap a checked name, or one of its folders, for a symlink between the check
    and the write; a write by path then follows it out of the allowed roots.

    So the write walks ``target`` one component at a time from the filesystem
    root, each step relative to the folder already open and none following a
    symlink, and writes and reads back through the one descriptor that walk ends
    on. ``target`` is resolved, so the walk meets a symlink only when the path
    changed after the check, and then it refuses.
    """

    parent_fd = open_parent(target)
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = _open_step(target.name, flags, parent_fd, target, mode=0o666)
    finally:
        os.close(parent_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise _changed(target, "is not a regular file")
    with os.fdopen(fd, "w+b") as handle:
        handle.truncate(0)
        handle.write(data)
        handle.flush()
        handle.seek(0)
        return handle.read()


def open_parent(target: Path) -> int:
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
