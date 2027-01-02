#!/usr/bin/env python3
"""Nothing in the repository names the document converter that the documents helper replaced.

CLIO once downloaded, unpacked and ran a private LibreOffice. The documents helper
(``tools/document-helper``) took its place, and no code, installer, workflow or page may bring
the old one back. Text files under version control are searched for its names; the files that
may have them are listed below with the reason, and an entry whose file no longer needs it is
an error too.

    python scripts/check_no_libreoffice.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = re.compile(
    r"libreoffice|soffice|prepare-office|lay_office|document_office"
    r"|office_(?:userland|tree|bootstrap|convert|fetch|prune|deb|profiles|root)|office-(?:tree|plan)",
    re.IGNORECASE,
)
#: Folders of records: what was decided, measured, released or accepted at the time.
RECORDS = ("docs/design/", "docs/releases/", "docs/handoffs/")
#: Every other file that may name it, and why.
ALLOWED = {
    "CHANGELOG.md": "what past releases did, and its removal",
    "acceptance/document-artifacts/acceptance-report.json": "the record of an acceptance run",
    "scripts/check_no_libreoffice.py": "this check",
    "src/clio_agent/runtime/legacy_cache_cleanup.py": "deletes the old private copy at start",
    "tools/document-helper/fonts.json": "the address the Liberation fonts are published at",
    "tools/document-helper/patches/12-worksheet-print-metrics.patch": (
        "a workbook names the program that saved it"
    ),
    "tools/document-helper/test/files/everything.rtf": "a test file it saved names it",
    "tools/document-helper/test/files/layouts.py": "makes test files; CI never runs it",
    "tools/document-helper/test/files/make.py": "makes test files; CI never runs it",
    "tools/document-helper/test/files/old.py": "makes old-format test files; CI never runs it",
    "tools/document-helper/test/files/report.rtf": "a test file it saved names it",
    "tools/document-helper/upstream-issues/08-legacy-and-opendocument/ISSUE.md": (
        "an issue for the engine's author says which program wrote the example"
    ),
    "tools/document-helper/upstream-issues/08-legacy-and-opendocument/section.rtf": (
        "an example file it saved names it"
    ),
    "tools/document-helper/upstream-issues/12-worksheet-print-metrics/suggestion.diff": (
        "the suggested fix is patch 12, where a workbook names the program that saved it"
    ),
    "tools/document-helper/upstream-issues/25-legacy-charts-of-newer-excel/ISSUE.md": (
        "an issue for the engine's author says which program wrote the example"
    ),
    "tools/document-helper/upstream-issues/36-legacy-drawings-in-a-copy/ISSUE.md": (
        "an issue for the engine's author says which program wrote the example"
    ),
}


def found() -> dict[str, list[str]]:
    """The lines that have one of its names, by file."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    hits: dict[str, list[str]] = {}
    for name in filter(None, listed.split("\0")):
        path = ROOT / name
        if name.startswith(RECORDS) or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192] or data.startswith(b"%PDF"):
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            # The workflow that runs this check has to name it.
            if NAMES.search(line.replace(Path(__file__).name, "")):
                hits.setdefault(name, []).append(f"{name}:{number}: {line.strip()[:160]}")
    return hits


def main() -> int:
    """Print what may not be there; exit 1 when there is anything."""
    hits = found()
    new = [line for name, lines in hits.items() if name not in ALLOWED for line in lines]
    stale = sorted(set(ALLOWED) - set(hits))
    if new:
        print("LibreOffice was replaced by tools/document-helper. Remove what names it:")
        print("\n".join(new))
    for name in stale:
        print(f"{name} no longer names it: remove its entry from ALLOWED in {Path(__file__).name}")
    if not new and not stale:
        print(f"Nothing names it outside {len(ALLOWED)} listed files and the records.")
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main())
