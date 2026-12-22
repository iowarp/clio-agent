"""Bounded file reads used by structured context-reference delivery."""

from __future__ import annotations

import hashlib
from pathlib import Path

from clio_agent.gact.context_reference_domain import BoundedFileSnapshot
from clio_agent.gact.resource_mime import detect_file_media_type, detect_media_type
from clio_agent.gact.runtime.constants import _CTX_MAX_BYTES

#: Streaming granularity, deliberately NOT configuration. It bounds nothing a
#: caller observes: the hash is over the whole file at any chunk size, and the
#: prefix a caller receives is bounded by ``_CTX_MAX_BYTES``, which IS
#: conf-resolved (``CLIO_CTX_MAX_BYTES``). Changing this changes only the peak
#: read buffer, so it is a constant rather than a knob nobody could tune with
#: intent.
_FILE_CHUNK_BYTES = 1024 * 1024


def sha256_file(path: Path) -> str:
    """Hash one file without retaining it in memory."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_FILE_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def read_bounded_file(path: Path) -> BoundedFileSnapshot:
    """Read at most the context limit while hashing the same file-handle stream."""

    digest = hashlib.sha256()
    prefix = bytearray()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_FILE_CHUNK_BYTES):
            digest.update(chunk)
            size += len(chunk)
            remaining = _CTX_MAX_BYTES - len(prefix)
            if remaining > 0:
                prefix.extend(chunk[:remaining])
    return BoundedFileSnapshot(
        data=bytes(prefix),
        sha256=digest.hexdigest(),
        size_bytes=size,
    )


def file_media_type(path: Path) -> str:
    """Return the best available media type for a workspace file."""

    try:
        return detect_file_media_type(path)[0]
    except OSError:
        return detect_media_type(path.name, b"")[0]
