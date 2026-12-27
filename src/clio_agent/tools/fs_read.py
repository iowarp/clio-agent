"""Ranged, line-numbered file reads (the ``fs_read_file`` tool's body).

A read returns a header line and the requested lines, each prefixed with its 1-based
number, as text content, plus a small structured result for programs (``run_code``
scripts, the UI): path, the line range, the file's line count and the next offset.

A read sizes itself to the room one result has in the model's context window
(:mod:`clio_agent.tools.result_room`). A page ends on a whole line where possible.
If a line does not fit, the header names the same line and the number of Unicode
characters to skip on that line. Continuation instructions never enter the file text.
Binary files are refused with a typed error naming the tool that can read them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from clio_agent import conf
from clio_agent.platform_paths import win_extended_path
from clio_agent.tools.file_policy import validate_non_empty_string, validate_read_path
from clio_agent.tools.result_room import result_room

__all__ = ["count_bytes", "read_line_chars", "read_lines", "read_text_range"]

_SNIFF_BYTES = 8192
_HEADER_RESERVE = 400

_READERS = {
    **dict.fromkeys(
        (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"), "view_image"
    ),
    ".pdf": "view_pdf",
}


def _at_least_one(key: str, env: str, default: int) -> int:
    value = conf.resolve(key, env=env, default=default, cast=conf.as_int)
    if value < 1:
        raise ValueError(f"{key} must be at least 1, not {value}")
    return value


def read_lines() -> int:
    """Lines a read returns at most when the bound allows (an upper bound, not a target)."""
    return _at_least_one("fs.read_lines", "CLIO_FS_READ_LINES", 2000)


def read_line_chars() -> int:
    """Maximum characters returned from any one line per read."""
    return _at_least_one("fs.read_line_chars", "CLIO_FS_READ_LINE_CHARS", 2000)


def count_bytes() -> int:
    """Above this file size a read stops counting lines once its range is filled."""
    return _at_least_one("fs.count_bytes", "CLIO_FS_COUNT_BYTES", 64 * 1024 * 1024)


def _binary_error(path: Path) -> ToolError:
    reader = _READERS.get(path.suffix.lower())
    hint = (
        f"read it with {reader}"
        if reader
        else "use a tool or skill for its format, or a script that parses it"
    )
    return ToolError(f"fs_read_binary_file: {path} is not a text file; {hint}.")


def read_text_range(
    target: str, offset: int = 1, limit: int = 0, char_offset: int = 0
) -> ToolResult:
    """Read up to ``limit`` lines from line ``offset`` (1-based), sized to the result's room.

    ``limit`` 0 reads up to :func:`read_lines` lines. ``char_offset`` skips Unicode
    characters on the first requested line only.
    """

    validate_non_empty_string(target, field="path")
    path = Path(validate_read_path(target))
    opened = Path(win_extended_path(path))  # a file under a deep home passes MAX_PATH
    if not opened.is_file():
        raise ToolError(f"fs_read_not_a_file: {path} is not a file.")
    with opened.open("rb") as handle:
        if b"\x00" in handle.read(_SNIFF_BYTES):
            raise _binary_error(path)
    size = opened.stat().st_size
    offset, limit = max(1, int(offset)), max(1, int(limit or read_lines()))
    line_chars, count_limit = read_line_chars(), count_bytes()
    room = result_room()
    budget = room.chars - _HEADER_RESERVE
    lines: list[str] = []
    used, total, full = 0, 0, False
    next_char: int | None = None
    counted_all = True
    with opened.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        for number, line in enumerate(handle, start=1):
            total = number
            if number < offset:
                continue
            if not full and len(lines) < limit:
                skip = char_offset if number == offset else 0
                value = line.rstrip("\r\n")
                if skip and not 0 < skip < len(value):
                    raise ToolError(
                        f"fs_read_invalid_char_offset: line {number} has {len(value)} characters."
                    )
                piece = value[skip : skip + line_chars]
                row = f"{number:>6}\t{piece}"
                if used + len(row) + 1 <= budget or not lines:
                    lines.append(row)
                    used += len(row) + 1
                    if skip + len(piece) < len(value):
                        next_char = skip + len(piece)
                        full = True
                    continue
                full = True
            if size > count_limit:
                counted_all = False
                break
    counted = total if counted_all else None
    while True:
        end = offset + len(lines) - 1
        more = next_char is not None or not counted_all or total > end
        following = end if next_char is not None else end + 1
        header = _header(path, size, offset, end, counted)
        if char_offset and lines:
            header += f"; line {offset} starts at char_offset={char_offset}"
        if more:
            header += f"; continue with offset={following}"
            if next_char is not None:
                header += f", char_offset={next_char}"
            elif len(lines) < limit:
                header += f" (one result holds about {room.tokens:,} tokens)"
        text = "\n".join([header, *lines])
        if room.fits(text):
            break
        # Tokenization can cost more than the character estimate. Only the last
        # row can be partial, so dropping it also drops its same-line cursor.
        if len(lines) > 1:
            keep = len(lines) * room.tokens // max(1, room.measure(text))
            del lines[max(1, min(len(lines) - 1, keep)) :]
            next_char = None
        else:
            prefix, _, piece = lines[0].partition("\t") if lines else ("", "", "")
            if len(piece) <= 1:
                raise ToolError("fs_read_result_too_small: no room for a file read and its header.")
            keep = len(piece) // 2
            lines[0] = f"{prefix}\t{piece[:keep]}"
            next_char = char_offset + keep
    structured: dict[str, Any] = {
        "path": str(path),
        "size_bytes": size,
        "start_line": offset if lines else None,
        "end_line": end if lines else None,
        "total_lines": counted,
        "truncated": more,
        "next_offset": following if more else None,
    }
    if char_offset:
        structured["char_offset"] = char_offset
    if next_char is not None:
        structured["next_char_offset"] = next_char
    return ToolResult(content=[TextContent(type="text", text=text)], structured_content=structured)


def _header(
    path: Path,
    size: int,
    offset: int,
    end: int,
    total: int | None,
) -> str:
    count = f"{total:,}" if total is not None else "an uncounted number of"
    if total == 0:
        return f"{path}  empty file ({size:,} bytes)"
    if end < offset:
        return f"{path}  offset {offset:,} is past the end; the file has {count} lines"
    return f"{path}  lines {offset:,}-{end:,} of {count}  ({size:,} bytes)"
