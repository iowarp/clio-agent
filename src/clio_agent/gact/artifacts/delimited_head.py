"""Where the table of a delimited text file (CSV) begins, and how it is separated.

Data archives and instruments write comment lines before the table, and separate it with
semicolons or tabs as often as with commas. The app reads the same files by the same rules
(gact-tui ``packages/view-kit/src/a2ui/delimited-text.ts``), so a table names the same
columns in the file viewer, in a surface that names the file and in a plugin's page.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path

from clio_agent.platform_paths import win_extended_path

#: What starts a comment line: ``#`` (data archives, NumPy, R), ``%`` (MATLAB, Octave, ARFF)
#: and ``//`` (instrument and simulation output). Only lines before the table are comments.
_COMMENT = re.compile(r"\s*(#|%|//)")
_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?", re.IGNORECASE)
_ZERO_LED = re.compile(r"[+-]?0\d+(?:\.\d*)?")
#: The separators looked for. Of two that fit as well, the earlier: text and decimals hold
#: commas.
_DELIMITERS = ("\t", ";", "|", ",")
#: Rows looked at to find the separator, and how much of the file they are looked for in.
_SAMPLE_ROWS = 20
_SAMPLE_BYTES = 64 * 1024
_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class DelimitedHead:
    """How to read the table of one file."""

    #: The byte the table starts at: its header line, or its first row with ``names``.
    offset: int = 0
    delimiter: str = ","
    #: The column names, where the last comment line held them; otherwise the table does.
    names: tuple[str, ...] | None = None
    #: Columns whose first rows hold digits with a zero in front (a station ``007``, a
    #: postcode): names, which a number would change.
    texts: tuple[str, ...] = ()


def _rows(text: str, delimiter: str, limit: int = 0) -> list[list[str]]:
    rows: list[list[str]] = []
    try:
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter):
            if row:
                rows.append(row)
            if limit and len(rows) == limit:
                break
    except csv.Error:  # a cell too long for the sample: what was read before it decides
        pass
    return rows


def _find_delimiter(sample: str) -> str:
    """The separator that cuts the most rows into as many cells as the first one."""

    best, fits_best, cells_best = ",", 0, 1
    for delimiter in _DELIMITERS:
        rows = _rows(sample, delimiter, _SAMPLE_ROWS)
        cells = len(rows[0]) if rows else 0
        if cells < 2:
            continue
        fits = sum(len(row) == cells for row in rows)
        if fits > fits_best or (fits == fits_best and cells > cells_best):
            best, fits_best, cells_best = delimiter, fits, cells
    return best


def _texts(rows: list[list[str]], names: list[str]) -> tuple[str, ...]:
    return tuple(
        name
        for index, name in enumerate(names)
        if any(len(row) > index and _ZERO_LED.fullmatch(row[index].strip()) for row in rows)
    )


def _is_number(cell: str) -> bool:
    return _NUMBER.fullmatch(cell.strip()) is not None


def _names_in_comment(line: str, first: list[str], delimiter: str) -> tuple[str, ...] | None:
    """The column names a comment line holds, as VCF (``#CHROM``) and NumPy write them.

    It has as many cells as the first row, and names rather than a row that was commented
    out. ``None`` when the line is only a comment.
    """

    found = _COMMENT.match(line)
    if found is None or len(first) < 2:
        return None
    marker, text = found.group(1), line[found.end() :]
    cells = next(iter(_rows(text, delimiter, 1)), [])
    if len(cells) != len(first) or _is_number(cells[0]):
        return None
    joined = text.startswith(delimiter) or not text[:1].isspace()
    if not joined and (any(map(_is_number, cells)) or not any(map(_is_number, first))):
        return None
    # A first column called `#` is the marker itself; `%` may be part of a name.
    if cells[0] == "" or marker == "%":
        cells[0] = marker + cells[0]
    return tuple(cell.strip() for cell in cells)


def read_delimited_head(source: Path) -> DelimitedHead:
    """Read the lines before the table of ``source`` and enough of it to tell how it is cut."""

    last: tuple[str, int] | None = None
    with open(win_extended_path(source), "rb") as handle:
        offset = len(_BOM) if handle.read(len(_BOM)) == _BOM else 0
        handle.seek(offset)
        for raw in handle:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if _COMMENT.match(line):
                last = (line, offset + len(raw))
            elif line.strip():
                break
            offset += len(raw)
        else:
            # Nothing but comments: there is no table to tell them from.
            return DelimitedHead()
        handle.seek(offset)
        raw_sample = handle.read(_SAMPLE_BYTES)
    sample = raw_sample.decode("utf-8", "replace")
    delimiter = _find_delimiter(sample)
    rows = _rows(sample, delimiter)
    first = rows[0] if rows else []
    names = None
    if last is not None and last[1] == offset:
        names = _names_in_comment(last[0], first, delimiter)
    texts = _texts(rows, list(names)) if names is not None else _texts(rows[1:], first)
    return DelimitedHead(offset, delimiter, names, texts)


__all__ = ["DelimitedHead", "read_delimited_head"]
