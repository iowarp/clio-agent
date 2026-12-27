"""The files a shell call's command line names, as candidates for its ``used`` edges.

The used-edge scan (:func:`~clio_agent.gact.artifacts.transform_edges.detect_used_edges`)
reads path strings from a call's arguments. A shell call has one argument, the command
line (``cd runs/x && python3 fit.py measurements.csv``), which is not itself a path, so
the analysis a study cites recorded neither its script nor the exported file it read.

:func:`command_path_args` splits the command with :mod:`shlex`, follows its ``cd``
prefixes, and returns the tokens that look like paths, made absolute against the
directory each one is used in. They join the scan as one extra argument, so the scan's
own rules still decide: a candidate becomes an edge only when it is an existing file in
the workspace that the call did not write. :func:`command_named_paths` names the files a
command may create, change or delete, for the before-and-after check of
:mod:`~clio_agent.gact.artifacts.change_tracking`. A command that does not split (an unbalanced
quote) yields no candidates and a logged reason, never a guess.
"""

from __future__ import annotations

import glob
import logging
import os
import re
import shlex
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The extra argument the scan reads the candidates from.
COMMAND_PATHS_ARG = "command_paths"
#: Short names of the shell tools whose ``command`` argument is a command line.
SHELL_TOOL_NAMES = frozenset({"shell_bash", "bash"})
_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")"})
_ASSIGNMENT = re.compile(r"^(?:--)?[A-Za-z_][\w-]*=")
_MAX_CANDIDATES = 64
_MAX_TOKEN = 1024
#: The most paths one command's before-and-after check looks at.
_MAX_NAMED = 256


def _short(tool_name: str) -> str:
    return tool_name.rsplit(".", 1)[-1].rsplit("/", 1)[-1]


def _path_like(token: str) -> bool:
    return "/" in token or bool(Path(token).suffix)


def _command_words(command: str, base: Path) -> list[tuple[str, Path]]:
    """``command``'s words other than operators and ``cd``, each with the folder it runs in."""

    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        logger.info("shell command paths skipped reason=command_not_split detail=%s", exc)
        return []
    here = base
    found: list[tuple[str, Path]] = []
    segment_start = True
    after_cd = False
    for token in tokens:
        if token in _OPERATORS or set(token) <= set("&|;()"):
            segment_start, after_cd = True, False
            continue
        if after_cd:
            here = here / token
            after_cd = False
            continue
        if segment_start and token == "cd":
            after_cd, segment_start = True, False
            continue
        segment_start = False
        found.append((token, here))
    return found


def _start_folder(args: Mapping[str, Any], base: Path) -> Path:
    cwd = str(args.get("cwd") or "").strip()
    return (base / cwd) if cwd else base


def command_path_args(tool_name: str, args: dict[str, Any], base: Path) -> dict[str, list[str]]:
    """``{COMMAND_PATHS_ARG: [absolute candidates]}`` for a shell call, else ``{}``.

    ``base`` is the directory the command starts in when ``args`` names no ``cwd``
    (the session's node folder, else the workspace root).
    """

    command = args.get("command") if isinstance(args, dict) else None
    if _short(tool_name) not in SHELL_TOOL_NAMES or not isinstance(command, str):
        return {}
    found: list[str] = []
    for token, here in _command_words(command, _start_folder(args, base)):
        value = _ASSIGNMENT.sub("", token, count=1)
        if not value or value.startswith("-") or len(value) > _MAX_TOKEN or "\n" in value:
            continue
        if _path_like(value):
            found.append(str((here / value).resolve(strict=False)))
            if len(found) >= _MAX_CANDIDATES:
                break
    return {COMMAND_PATHS_ARG: list(dict.fromkeys(found))} if found else {}


def is_shell_tool(tool_name: str) -> bool:
    """Whether ``tool_name`` is a shell tool, whose ``command`` is a command line."""

    return _short(tool_name) in SHELL_TOOL_NAMES


def command_named_paths(args: Mapping[str, Any], base: Path) -> list[Path]:
    """Every path the command's words could name, existing or not (at most
    ``_MAX_NAMED``), for a check of which of them the command changed.

    Any word counts, because only a file that differs before and after is ever reported:
    a bare name (``rm notes``), a pattern (``rm *.tmp``, expanded in its own folder), a
    word of an inner ``sh -c`` command, and a named file inside a named folder
    (``mv a.csv done/``).
    """

    command = args.get("command")
    if not isinstance(command, str):
        return []
    found: dict[Path, None] = {}
    folders: list[Path] = []
    names: list[str] = []
    pending = [(command, _start_folder(args, base), 0)]
    while pending:
        text, start, depth = pending.pop()
        previous = ""
        for token, here in _command_words(text, start):
            inner = previous.startswith("-") and previous.endswith("c") and depth < 2
            previous = token
            if inner and any(char.isspace() for char in token):
                pending.append((token, here, depth + 1))
                continue
            value = _ASSIGNMENT.sub("", token, count=1)
            if not value or value.startswith("-") or len(value) > _MAX_TOKEN or "\n" in value:
                continue
            path = Path(os.path.normpath(here / Path(value).expanduser()))
            matched = [path]
            if any(char in value for char in "*?["):
                matched = [Path(p) for p in islice(glob.iglob(str(path)), _MAX_NAMED)]
            for each in matched:
                found[each] = None
                names.append(each.name)
                if each.is_dir():
                    folders.append(each)
    for folder in dict.fromkeys(folders):
        found.update(dict.fromkeys(folder / name for name in names if folder.name != name))
        if len(found) > _MAX_NAMED:
            break
    if len(found) > _MAX_NAMED:
        logger.info("shell command paths cut reason=too_many_named_paths kept=%d", _MAX_NAMED)
    return list(found)[:_MAX_NAMED]


def shell_start_folder(app: Any, sid: str, workspace_id: str) -> str:
    """Where the session's shell starts: its node folder, else the workspace root."""

    from clio_agent.gact.node_folders import session_node_folder  # noqa: PLC0415

    base = session_node_folder(app, sid)
    if not base:
        store = getattr(getattr(app, "state", None), "workspaces", None)
        workspace = store.get(workspace_id) if store is not None and workspace_id else None
        base = str(getattr(workspace, "root_path", "") or "")
    return base


def shell_scan_args(
    app: Any, sid: str, tool_name: str, args: dict[str, Any], workspace_id: str
) -> dict[str, Any]:
    """``args`` plus a shell call's command-line paths, resolved where its shell starts."""

    if _short(tool_name) not in SHELL_TOOL_NAMES:
        return args
    base = shell_start_folder(app, sid, workspace_id)
    if not base:
        return args
    return {**args, **command_path_args(tool_name, args, Path(base).expanduser())}


__all__ = [
    "COMMAND_PATHS_ARG",
    "SHELL_TOOL_NAMES",
    "command_named_paths",
    "command_path_args",
    "is_shell_tool",
    "shell_scan_args",
    "shell_start_folder",
]
