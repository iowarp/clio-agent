"""The one policy-checked text write behind the agent's file tools and Undo."""

from __future__ import annotations

import hashlib
from typing import Any

from clio_agent.tools.file_policy import validate_non_empty_string
from clio_agent.tools.fs_replace import replace_file


def write_text_with_policy(
    path: str, new_content: str, *, restores: bool = False
) -> dict[str, Any]:
    """Write text after enforcing CLIO's write file policy.

    This is the single implementation behind the agent's ``fs_write_file`` and
    ``fs_edit_file`` tools and the person's ``/diffs/revert`` (Undo). Callers
    may add their own permission prompts or audit records before invoking it. ``restores``
    says that the file held this text before (Undo), so its format is not judged.

    The bytes on disk are the author's bytes, verbatim: they are written in binary
    mode. Python's text-mode newline translation, under its default
    ``newline=None``, rewrites every ``\\n`` to ``os.linesep`` — i.e. to ``\\r\\n``
    on Windows. That translation is silent corruption for any consumer that is
    not Windows: observed live (p5run2) when a compute expert authored a POSIX
    shell script here, the file's bytes were staged to a Linux cluster, and
    the job died on ``hostname\\r: not found`` while the following ``echo`` line
    still printed, because a trailing CR is invisible. A caller that genuinely
    wants CRLF puts CRLF in ``new_content`` and now gets exactly that.

    The return dict carries ``sha256`` — the content hash of the bytes the file now
    holds (mechanism ``harness``: the write is the evidence). It is the hash of the
    encoded bytes, so it equals what a consumer re-hashing the file computes, which is
    the whole point of provenance (detection). The gact-side caller mints the
    ``artifact.created`` record from it (#966 S1 seam b).
    """

    body = new_content if isinstance(new_content, str) else str(new_content)
    return write_bytes_with_policy(path, body.encode("utf-8"), restores=restores)


def write_bytes_with_policy(path: str, data: bytes, *, restores: bool = False) -> dict[str, Any]:
    """Write ``data`` as it is, through the same policy and with the same result as
    :func:`write_text_with_policy`.

    A reader finds the file as it was or as ``data``, never empty and never a part: the
    file is replaced, not written in place (:func:`clio_agent.tools.fs_replace.replace_file`,
    which says what it raises).
    """

    validate_non_empty_string(path, field="path")
    written = replace_file(path, data, restores=restores)
    target, notes = written.target, written.notes_to_wire()
    return {
        "path": str(target),
        # #1247: the same value under the RECOGNIZED result-designation key.
        # The designation vocabulary deliberately excludes bare ``path`` (it
        # commonly echoes an INPUT). The writer KNOWS it wrote; declaring
        # ``written_path`` makes seam (a) mint the agent's writes, which is what
        # puts the generated edge on the transform record.
        "written_path": str(target),
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "ok": True,
        # What is worth knowing of the write, as ``{"reason", "message"}``.
        **({"notes": notes} if notes else {}),
    }
