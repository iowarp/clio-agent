"""File search and glob on ripgrep (the ``fs_search_text`` and ``fs_glob`` tools' bodies).

Both validate the requested path through the file policy (the same allowed roots,
no symlinks), then run :func:`clio_agent.runtime.ripgrep.ripgrep_executable` inside it.
ripgrep does not follow links, skips binary files, and honours ``.gitignore`` and
hidden-file rules, so dependency and Git folders stay out of results. Every result is
text for the model plus a structured value for programs, and states its truncation.

Search modes:

- ``files`` (the default): the files that match, newest first, with match counts;
- ``content``: matching lines with their numbers and ``context_lines`` around them;
- ``count``: total matches and files.

``files`` and ``content`` results continue: ``offset`` skips the files or matching lines
already seen. A content result holds up to ``limit`` matches that fit the room one result
has in the model's context window (:mod:`clio_agent.tools.result_room`); when matches
remain, its header names the offset to continue from, so no match is dropped unseen.

A path ripgrep cannot read (a locked file, a socket, a folder without access) does not
cost the rest: the result keeps what it found and quotes ripgrep's messages verbatim,
every one in the structured value (``rg_messages``) and in the text as many as fit the
room the results leave; when some do not, all are saved to the session's tool-output
folder and the text names the file and the line to read on from (``rg_messages_file``).
Only a search with nothing to show fails.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent

from clio.runtime import Runtime
from clio_agent import conf
from clio_agent.runtime import managed_runtimes, trace
from clio_agent.runtime.cancellation import cancellation_requested
from clio_agent.runtime.landlock_exec import readable_beside
from clio_agent.runtime.ripgrep import RipgrepMissing, ripgrep_executable
from clio_agent.tools.file_policy import FileAccessPolicy, validate_non_empty_string
from clio_agent.tools.result_room import ResultRoom, result_room

__all__ = ["SearchMode", "glob_files", "search_files"]

logger = logging.getLogger(__name__)

SearchMode = Literal["files", "content", "count"]

#: Seconds between checks for Stop while ripgrep runs.
_POLL_S = 0.25


def search_timeout_s() -> float | None:
    """An operator's limit on one ripgrep run, or ``None`` (the default): no limit.

    A search runs until it finishes or the turn is stopped. With a limit, a slower search
    returns what it found so far, marked partial.

    Raises:
        ValueError: The configured limit is negative.
    """
    value = conf.resolve(
        "fs.search_timeout_s", env="CLIO_FS_SEARCH_TIMEOUT_S", default=0.0, cast=conf.as_float
    )
    if value < 0:
        raise ValueError(f"fs.search_timeout_s must be 0 (no limit) or more, not {value}")
    return value or None


def search_line_chars() -> int:
    """Characters of one matching line a content search returns.

    Raises:
        ValueError: The configured length is below 1.
    """
    value = conf.resolve(
        "fs.search_line_chars", env="CLIO_FS_SEARCH_LINE_CHARS", default=500, cast=conf.as_int
    )
    if value < 1:
        raise ValueError(f"fs.search_line_chars must be at least 1, not {value}")
    return value


#: Characters kept for a content result's header.
_HEADER_RESERVE = 400


def _target(path: str) -> Path:
    validate_non_empty_string(path, field="path")
    policy = FileAccessPolicy.from_env()
    candidate = Path(path)
    if candidate.is_dir():
        return policy.validate_read_directory(path)
    return policy.validate_read(path, field="path")


def _closed_under(target: Path) -> list[Path]:
    """What the read rules close under ``target``, for a search to leave out.

    ripgrep runs in CLIO's own process tree, outside the sandbox, so a search over a folder
    that holds a closed one (the home folder, CLIO's own) must be told.
    """
    from clio_agent.runtime.read_rules import closed_paths  # noqa: PLC0415 - import cycle

    if not target.is_dir():
        return []
    closed, opened = closed_paths()
    inside = [str(path) for path in opened]
    return [
        Path(entry)
        for path in closed
        if path.is_relative_to(target)
        for entry in readable_beside(str(path), inside)
    ]


def _leave_out(path: Path, cwd: Path) -> str:
    """ripgrep's glob for leaving out exactly ``path``."""
    return "!/" + re.sub(r"([\[\]{}*?\\!])", r"\\\1", path.relative_to(cwd).as_posix())


def _run(arguments: list[str], cwd: Path, searched: Path) -> tuple[list[str], bool, list[str]]:
    """Run ripgrep on ``searched`` until it ends or the turn is stopped.

    Returns its output lines, whether its time limit cut it short, and its own messages
    (stderr lines, verbatim). ripgrep exits 2 on any error, also when it could not read
    some paths and searched the rest (a locked file, a socket, a folder without access:
    ``rg: <path>: <error> (os error N)`` on Windows, macOS and Linux alike); that result
    is kept, with those messages.

    Raises:
        ToolError: ripgrep is missing, the turn was stopped, or ripgrep failed with
            nothing to show (a bad pattern or glob, or an error that is not a path's).
    """
    if (answer := managed_runtimes.wait(Runtime.ripgrep)) is not None:
        raise ToolError(f"{answer['reason']}: {answer['message']}")
    try:
        executable = str(ripgrep_executable())
    except RipgrepMissing as exc:
        raise ToolError(str(exc)) from exc
    limit = search_timeout_s()
    process = subprocess.Popen(
        [executable, *arguments],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    started = time.monotonic()
    while True:
        try:
            stdout, stderr = process.communicate(timeout=_POLL_S)
            break
        except subprocess.TimeoutExpired:
            pass
        if cancellation_requested():
            process.kill()
            process.communicate()
            raise ToolError("fs_search_cancelled: the search was stopped")
        if limit is not None and time.monotonic() - started > limit:
            process.kill()
            stdout, stderr = process.communicate()
            return stdout.splitlines(), True, _messages(stderr)
    rows, messages = stdout.splitlines(), _messages(stderr)
    if process.returncode in (0, 1):  # 1 is "no match"
        return rows, False, messages
    if process.returncode == 2 and (rows or _only_paths(messages, searched)):
        return rows, False, messages
    raise ToolError(
        f"fs_search_failed: ripgrep exited {process.returncode}: {stderr.strip()[:500]}"
    )


def _messages(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.strip()]


def _only_paths(messages: list[str], searched: Path) -> bool:
    """Every message is about one path under ``searched``: the rest was searched.

    ripgrep 14 starts each with ``rg: <path>:``; a host ripgrep 13 writes ``<path>:``.
    """
    prefixes = (f"rg: {searched}", str(searched))
    return bool(messages) and all(line.startswith(prefixes) for line in messages)


#: Characters kept for the messages' header and the line naming the file with the rest.
_NOTE_RESERVE = 600
#: Traced: ripgrep's messages did not all fit the result; all of them were saved to a file.
RG_MESSAGES_SAVED = "rg_messages_saved"
#: Traced: saving them failed, so the result carries them all inline (and its own spill).
RG_MESSAGES_UNSAVED = "rg_messages_unsaved"


def _notes(
    messages: list[str], room_chars: int, head: dict[str, Any]
) -> tuple[list[str], dict[str, Any]]:
    """What the search left out because the read rules close it, then ripgrep's messages."""
    left_out = [str(path) for path in head.get("not_searched") or ()]
    if not left_out:
        return _messages_note(messages, room_chars)
    line = "Not searched, because the read rules close them: " + ", ".join(left_out[:20])
    if len(left_out) > 20:
        line += f" (+{len(left_out) - 20:,} more)"
    note, kept = _messages_note(messages, room_chars - len(line) - 1)
    return [line, *note], kept


def _messages_note(messages: list[str], room_chars: int) -> tuple[list[str], dict[str, Any]]:
    """ripgrep's messages, verbatim, in ``room_chars`` of the model's text, and the
    structured fields, which keep every one.

    None is dropped: when they do not all fit, all of them are saved to the session's
    tool-output folder (where an oversize result goes) and the note names the file and
    the line to read on from.
    """
    if not messages:
        return [], {}
    total = len(messages)
    fields: dict[str, Any] = {"rg_messages": messages, "rg_messages_total": total}
    noun = "message" if total == 1 else "messages"
    header = f"ripgrep reported {total:,} {noun} (the results cover what it could read):"
    left = room_chars - len(header) - 1
    if sum(len(m) + 1 for m in messages) <= left:
        return [header, *messages], fields
    shown, used = 0, 0
    for message in messages:
        if used + len(message) + 1 > left - _NOTE_RESERVE:
            break
        shown, used = shown + 1, used + len(message) + 1
    from clio_agent.tools.mcp_result_projection import save_tool_output  # noqa: PLC0415

    try:
        path = save_tool_output("\n".join(messages) + "\n")
    except OSError as exc:
        logger.warning("%s total=%d error=%r", RG_MESSAGES_UNSAVED, total, exc)
        trace.event("TOOLS", "%s total=%d error=%r", RG_MESSAGES_UNSAVED, total, exc)
        return [header, *messages], fields
    trace.event("TOOLS", "%s total=%d shown=%d path=%s", RG_MESSAGES_SAVED, total, shown, path)
    fields["rg_messages_file"] = str(path)
    rest = (
        f"(+{total - shown:,} more; all {total:,} are in {path}: read on from line {shown + 1:,})"
    )
    return [header, *messages[:shown], rest], fields


def _chars(lines: Sequence[str]) -> int:
    return sum(len(line) + 1 for line in lines)


def _result(text: str, structured: dict[str, Any]) -> ToolResult:
    return ToolResult(content=[TextContent(type="text", text=text)], structured_content=structured)


def _mtime(path: str) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def _query_arguments(query: str, regex: bool, case_sensitive: bool, file_glob: str) -> list[str]:
    arguments = [] if regex else ["--fixed-strings"]
    arguments.append("--case-sensitive" if case_sensitive else "--ignore-case")
    if file_glob and file_glob != "*":
        arguments += ["--glob", file_glob]
    return [*arguments, "--regexp", query]


def search_files(
    path: str,
    query: str,
    *,
    mode: SearchMode = "files",
    regex: bool = False,
    file_glob: str = "",
    context_lines: int = 0,
    case_sensitive: bool = True,
    limit: int = 100,
    offset: int = 0,
) -> ToolResult:
    """Search ``query`` under ``path``; see the module docstring for the modes."""
    validate_non_empty_string(query, field="query")
    offset = max(0, int(offset))
    target = _target(path)
    cwd = target if target.is_dir() else target.parent
    closed = _closed_under(target)
    # ripgrep lets the last glob that matches decide, so the closed paths come last.
    base = [
        *_query_arguments(query, regex, case_sensitive, file_glob),
        *(part for path in closed for part in ("--glob", _leave_out(path, cwd))),
    ]
    head = {"path": str(target), "query": query, "mode": mode, "regex": regex, "glob": file_glob}
    if closed:
        head["not_searched"] = [str(entry) for entry in closed]
    if mode in ("files", "count"):
        rows, timed_out, messages = _run(
            ["--count-matches", "--with-filename", *base, "--", str(target)], cwd, target
        )
        counts = []
        for row in rows:
            name, _, count = row.rpartition(":")
            if name and count.isdigit():
                counts.append((name, int(count)))
        total = sum(count for _, count in counts)
        if mode == "count":
            text = f"{total:,} {'match' if total == 1 else 'matches'} in {_files(len(counts))} under {target}"
            if not total:
                text += f". {SKIPPED_NOTE}"
            if timed_out:
                text += " (search stopped at its time limit; counts are partial)"
            note, kept = _notes(messages, result_room().chars - len(text) - 1, head)
            return _result(
                "\n".join([text, *note]),
                {
                    **head,
                    "total_matches": total,
                    "total_files": len(counts),
                    "truncated": timed_out,
                    **kept,
                },
            )
        counts.sort(key=lambda item: _mtime(item[0]), reverse=True)
        shown = counts[offset : offset + limit]
        following = offset + len(shown)
        truncated = timed_out or len(counts) > following
        lines = [f"{_files(len(counts), True)} under {cwd} (newest first; {RELATIVE_NOTE}):"]
        if not counts:
            lines = [f"0 files match under {target}. {SKIPPED_NOTE}"]
        elif offset:
            lines[0] = lines[0][:-1] + f"; from file {offset + 1:,}:"
        lines += [f"{_shown(name, cwd)}  ({count})" for name, count in shown]
        if truncated:
            lines.append(_more(len(counts) - following, "files", timed_out, following))
        note, kept = _notes(messages, result_room().chars - _chars(lines), head)
        lines += note
        files = [{"path": name, "matches": count} for name, count in shown]
        structured = {**head, "files": files, "total_files": len(counts), "truncated": truncated}
        structured |= kept
        return _result("\n".join(lines), {**structured, **_next(truncated, following)})
    context = max(0, min(int(context_lines), 50))
    rows, timed_out, messages = _run(
        ["--json", "--context", str(context), *base, "--", str(target)], cwd, target
    )
    return _content_result(rows, head, limit, timed_out, offset, messages)


#: Said once in a header: the paths below it are written relative to the searched folder.
RELATIVE_NOTE = "paths below are relative to it"


def _shown(name: str, base: Path) -> str:
    """``name`` relative to ``base`` for the model's text, where it lies under it.

    A listing repeated the searched folder's absolute path on every line: a glob of
    434 files under a deep workspace was 42k characters, 32k of them that prefix
    (X1, 2026-11). The structured result keeps absolute paths.
    """
    try:
        return str(Path(name).relative_to(base))
    except ValueError:
        return name


#: What an empty result cannot show: the files a search or glob skipped on purpose.
SKIPPED_NOTE = (
    "Ignored (.gitignore) and hidden files and folders are skipped; if what you want may be "
    "in one, search that folder directly, or use fs_list_directory."
)


def _files(count: int, match: bool = False) -> str:
    noun = f"{count:,} {'file' if count == 1 else 'files'}"
    return f"{noun} {'matches' if count == 1 else 'match'}" if match else noun


def _more(hidden: int, unit: str, timed_out: bool, following: int | None = None) -> str:
    if timed_out:
        return "(search stopped at its time limit; results are partial)"
    unit = unit.removesuffix("s") if hidden == 1 else unit
    if following is None:
        return f"(+{hidden:,} more {unit}; narrow the path or glob, or raise limit)"
    return f"(+{hidden:,} more {unit}; continue with offset={following}, or narrow the search)"


def _next(truncated: bool, following: int) -> dict[str, int | None]:
    return {"next_offset": following if truncated else None}


def _content_result(
    rows: list[str],
    head: dict[str, Any],
    limit: int,
    timed_out: bool,
    offset: int = 0,
    messages: list[str] | None = None,
) -> ToolResult:
    room = result_room()
    messages = messages or []
    searched = Path(head["path"])
    base = searched if searched.is_dir() else searched.parent
    found: list[tuple[dict[str, Any], list[str]]] = []
    pending_context: list[dict[str, Any]] = []
    line_chars, total = search_line_chars(), 0
    for row in rows:
        try:
            event = json.loads(row)
        except json.JSONDecodeError:
            continue
        kind, data = event.get("type"), event.get("data") or {}
        if kind not in ("match", "context"):
            continue
        name = (data.get("path") or {}).get("text", "")
        number = data.get("line_number")
        text = ((data.get("lines") or {}).get("text") or "").rstrip("\n")
        if len(text) > line_chars:
            text = f"{text[:line_chars]}… [line cut: {len(text):,} characters]"
        if kind == "context":
            pending_context.append({"path": name, "line": number, "text": text})
            continue
        total += 1
        if total > offset and len(found) < limit:
            rendered = [
                f"{_shown(c['path'], base)}-{c['line']}- {c['text']}" for c in pending_context
            ]
            rendered.append(f"{_shown(name, base)}:{number}: {text}")
            match = {"path": name, "line": number, "text": text, "context": pending_context}
            found.append((match, rendered))
        pending_context = []
    shown, used = 0, 0
    budget = room.chars - _HEADER_RESERVE - (_NOTE_RESERVE if messages else 0)
    for _, rendered in found:
        size = sum(len(r) + 1 for r in rendered)
        if shown and used + size > budget:
            break
        shown, used = shown + 1, used + size
    by_room = shown < len(found)
    # ripgrep's messages fill the room the matches leave; the rest go to a file.
    note, kept = _notes(messages, room.chars - _HEADER_RESERVE - used, head)
    text = _content_text(found, shown, head, total, offset, timed_out, room, by_room, note)
    # The model's tokenizer can count more than four characters a token: keep what fits.
    while shown > 1 and not room.fits(text):
        keep = shown * room.tokens // max(1, room.measure(text))
        shown, by_room = max(1, min(shown - 1, keep)), True
        text = _content_text(found, shown, head, total, offset, timed_out, room, by_room, note)
    matches = [match for match, _ in found[:shown]]
    truncated = timed_out or total > offset + shown
    structured = {**head, "matches": matches, "total_matches": total, "truncated": truncated}
    structured |= kept
    return _result(text, {**structured, **_next(total > offset + shown, offset + shown)})


def _content_text(
    found: list[tuple[dict[str, Any], list[str]]],
    shown: int,
    head: dict[str, Any],
    total: int,
    offset: int,
    timed_out: bool,
    room: ResultRoom,
    by_room: bool,
    note: Sequence[str] = (),
) -> str:
    searched = Path(head["path"])
    base = searched if searched.is_dir() else searched.parent
    header = f"{total:,} matching {'line' if total == 1 else 'lines'} under {base}"
    if total:
        header += f" ({RELATIVE_NOTE})"
    if not total:
        header += f". {SKIPPED_NOTE}"
    following = offset + shown
    if offset or following < total:
        header += f"; showing {offset + 1:,}-{following:,}" if shown else "; showing none"
    if following < total:
        header += f"; continue with offset={following}"
        if by_room:
            header += f" (one result holds about {room.tokens:,} tokens)"
    if timed_out:
        header += " (search stopped at its time limit; matches are partial)"
    matched = (line for _, rendered in found[:shown] for line in rendered)
    return "\n".join([header, *matched, *note])


def glob_files(pattern: str, path: str, limit: int = 200) -> ToolResult:
    """Files under ``path`` matching ``pattern`` (``**`` crosses folders), newest first."""
    validate_non_empty_string(pattern, field="pattern")
    root = FileAccessPolicy.from_env().validate_read_directory(path)
    rows, timed_out, messages = _run(["--files", "--glob", pattern, "--", str(root)], root, root)
    found = sorted(rows, key=_mtime, reverse=True)
    shown = found[:limit]
    truncated = timed_out or len(found) > len(shown)
    lines = [
        f"{_files(len(found), True)} {pattern} under {root} (newest first; {RELATIVE_NOTE}):",
        *(_shown(name, root) for name in shown),
    ]
    if not found:
        lines = [f"0 files match {pattern} under {root}. {SKIPPED_NOTE}"]
    if truncated:
        lines.append(_more(len(found) - len(shown), "files", timed_out))
    note, kept = _messages_note(messages, result_room().chars - _chars(lines))
    lines += note
    structured = {
        "path": str(root),
        "pattern": pattern,
        "files": shown,
        "total_files": len(found),
        "truncated": truncated,
        **kept,
    }
    return _result("\n".join(lines), structured)
