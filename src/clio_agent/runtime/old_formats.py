"""The old Microsoft formats, which CLIO reads and never writes, and what a modern copy becomes.

Two things are said here. :data:`OLD_SUFFIXES` is the rule: the binary formats of before Office 2007,
with their templates and shows. The write policy
(:meth:`clio_agent.tools.file_policy.FileAccessPolicy.validate_write`), ``create_artifact`` and what a
command left behind (:mod:`clio_agent.gact.artifacts.call_changes`) keep to it. :data:`MODERN_SUFFIXES`
is what a modern copy (:mod:`clio_agent.gact.documents.modern_copy`) can be made of: those, and the
OpenDocument and rich text files that CLIO writes too and its editor does not open. The documents
helper has the same table in ``tools/document-helper/src/request.mjs``.
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any

__all__ = [
    "MODERN_SUFFIXES",
    "OLD_SUFFIXES",
    "REASON",
    "has_modern_copy",
    "is_old_format",
    "modern_name",
    "rule",
    "written_old",
]

#: The typed reason of every refusal and notice about an old format.
REASON = "old_format"

#: The formats CLIO only reads.
OLD_SUFFIXES = frozenset({".doc", ".dot", ".xls", ".xlt", ".ppt", ".pot", ".pps"})

#: What the modern copy of each format is. Templates and shows are the same files by another name,
#: and become the document, workbook or deck a person edits.
MODERN_SUFFIXES = MappingProxyType(
    {
        **dict.fromkeys((".doc", ".dot", ".rtf", ".odt"), ".docx"),
        **dict.fromkeys((".xls", ".xlt", ".ods"), ".xlsx"),
        **dict.fromkeys((".ppt", ".pot", ".pps", ".odp"), ".pptx"),
    }
)


def has_modern_copy(path: str | Path) -> bool:
    """Whether a modern copy can be made of ``path``."""
    return Path(path).suffix.lower() in MODERN_SUFFIXES


def is_old_format(path: str | Path) -> bool:
    """Whether ``path`` names a file of a format CLIO only reads."""
    return Path(path).suffix.lower() in OLD_SUFFIXES


def modern_name(path: str | Path) -> Path:
    """``path`` with the suffix CLIO writes in the place of its old one."""
    path = Path(path)
    return path.with_suffix(MODERN_SUFFIXES[path.suffix.lower()])


def rule(path: str | Path) -> str:
    """The rule as a sentence about the format of ``path``."""
    suffix = Path(path).suffix.lower()
    return f"CLIO reads {suffix} files and writes {MODERN_SUFFIXES[suffix]}"


def written_old(path: Path) -> dict[str, Any]:
    """What is said of a file a command wrote in an old format, which stays where it is."""
    return {
        "path": str(path),
        "reason": REASON,
        "message": f"{rule(path)}.",
        "next_action": (
            f"Write {modern_name(path).name} in its place if this call made the document. A copy "
            "or a download of a file that was there already can stay."
        ),
    }
