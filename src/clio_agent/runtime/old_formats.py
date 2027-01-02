"""The old document formats: CLIO reads them and writes the modern one.

The table is the one place that says which formats are old and what each becomes. The write policy
(:meth:`clio_agent.tools.file_policy.FileAccessPolicy.validate_write`), the copy of an old file
(:mod:`clio_agent.gact.documents.modern_copy`) and what a command left behind
(:mod:`clio_agent.gact.artifacts.call_changes`) all read it. The documents helper has the same table
in ``tools/document-helper/src/request.mjs``.
"""

from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any

__all__ = ["MODERN_SUFFIXES", "REASON", "is_old_format", "modern_name", "rule", "written_old"]

#: The typed reason of every refusal and notice about an old format.
REASON = "old_format"

#: What each old format becomes. Templates and shows are the same files by another name, and become
#: the document, workbook or deck a person edits.
MODERN_SUFFIXES = MappingProxyType(
    {
        **dict.fromkeys((".doc", ".dot", ".rtf", ".odt"), ".docx"),
        **dict.fromkeys((".xls", ".xlt", ".ods"), ".xlsx"),
        **dict.fromkeys((".ppt", ".pot", ".pps", ".odp"), ".pptx"),
    }
)


def is_old_format(path: str | Path) -> bool:
    """Whether ``path`` names a file of a format CLIO only reads."""
    return Path(path).suffix.lower() in MODERN_SUFFIXES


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
