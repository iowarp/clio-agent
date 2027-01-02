"""What a printed document read beside itself, and whether it still is what it was.

A Markdown or HTML file names its pictures, styles, fonts and scripts, so its own bytes do not say
what its PDF shows. Each print records the files it asked for, those that were not there too, and a
kept PDF is used again only while all of them are as they were. What draws a Markdown file is one of
them, so a PDF is made again when CLIO draws it another way.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from clio_agent.platform_paths import win_extended_path

__all__ = ["READ_FILES", "ReadFile", "unchanged"]

#: Where a render's manifest and a rendition's producer keep them.
READ_FILES = "read_files"


@dataclass(frozen=True)
class ReadFile:
    """One file a print asked for.

    Attributes:
        path: Where it lies.
        sha256: Its bytes; empty when the print did not get them.
        size: Their number; ``-1``: there was no such file.
        mtime_ns: When it was changed.
    """

    path: str
    sha256: str = ""
    size: int = -1
    mtime_ns: int = 0

    @classmethod
    def at(cls, path: Path, data: bytes | None = None) -> ReadFile:
        """The file at ``path`` now; ``data``: what the print got of it."""
        try:
            stat = os.stat(win_extended_path(path))
        except OSError:
            return cls(str(path))
        digest = "" if data is None else hashlib.sha256(data).hexdigest()
        return cls(str(path), digest, stat.st_size, stat.st_mtime_ns)

    def to_json(self) -> dict[str, Any]:
        """As a manifest and a producer keep it."""
        return asdict(self)


def _as_it_was(kept: ReadFile) -> bool:
    now = ReadFile.at(Path(kept.path))
    if (now.size, now.mtime_ns) == (kept.size, kept.mtime_ns):
        return True
    if now.size != kept.size or not kept.sha256:
        return False
    # Written again with the same bytes, as a checkout does.
    with open(win_extended_path(Path(kept.path)), "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == kept.sha256


def unchanged(record: Mapping[str, Any]) -> bool:
    """Whether every file the print of ``record`` read is as it was.

    One that does not say what it read is not taken for current.
    """
    rows = record.get(READ_FILES)
    if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes, Mapping)):
        return False
    try:
        return all(_as_it_was(ReadFile(**row)) for row in rows)
    except (OSError, TypeError):
        return False
