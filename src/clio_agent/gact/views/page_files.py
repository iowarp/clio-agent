"""The files of a page on their way to the browser: what each is, and compressed.

A page loads all of its files each time it opens: a browser keeps nothing for a document without
an origin (measured: Chromium asks again for every file, whatever ``Cache-Control`` says, and
WebKitGTK for every one that is not a script). So a file is sent as small as it goes, which is
what counts when the agent is on another computer. What was compressed once is kept in memory.
"""

from __future__ import annotations

import gzip
import mimetypes
from functools import lru_cache
from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import FileResponse

__all__ = ["content_response", "file_response", "media_type"]

#: What a browser checks before it runs or applies a file; the computer's own table may
#: call these something else.
_MEDIA_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}

#: What gets smaller. Pictures, fonts, sound and video are compressed as they are.
_COMPRESSED = frozenset({"application/json", "application/wasm", "image/svg+xml"})
#: Below this it is one packet either way, and above it, reading all of a file is not free.
_LEAST_BYTES, _MOST_BYTES = 1024, 32 * 1024 * 1024


def media_type(path: Path) -> str:
    """What a file of a page is served as."""

    return _MEDIA_TYPES.get(path.suffix.lower()) or (
        mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    )


# An editor's page is hundreds of files: fewer than that here, and each opening compresses anew.
@lru_cache(maxsize=1024)
def _compressed(path: Path, version: tuple[int, int]) -> bytes:
    """The file as gzip. ``version`` is its time and size, so an edited one is read again.

    OpenCASCADE's 7.6 MB take 0.4 s, once, and become 3.1 MB.
    """

    return gzip.compress(path.read_bytes(), 6, mtime=0)


def content_response(
    request: Request, content: bytes, kind: str, headers: dict[str, str]
) -> Response:
    """Answer with what was made for this request, compressed where the browser allows it."""

    if "gzip" in request.headers.get("accept-encoding", "") and len(content) >= _LEAST_BYTES:
        content = gzip.compress(content, 6, mtime=0)
        headers = {**headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
    return Response(content, media_type=kind, headers=headers)


def file_response(request: Request, target: Path, headers: dict[str, str]) -> Response:
    """Answer with a file of a page, compressed where the browser and the file allow it."""

    kind = media_type(target)
    facts = target.stat()
    if (
        "gzip" not in request.headers.get("accept-encoding", "")
        or not (kind.startswith("text/") or kind in _COMPRESSED)
        or "range" in request.headers
        or not _LEAST_BYTES <= facts.st_size <= _MOST_BYTES
    ):
        return FileResponse(target, media_type=kind, headers=headers)
    return Response(
        _compressed(target, (facts.st_mtime_ns, facts.st_size)),
        media_type=kind,
        headers={**headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
    )
