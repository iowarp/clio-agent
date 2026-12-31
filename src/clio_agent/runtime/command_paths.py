"""The paths a shell command names, as far as its text says so.

Used to ask the person before a command reads what a read rule asks about, and to tell what
a fenced command was kept from. It reads words, quotes, ``cd`` targets, ``~`` and ``$HOME``;
it runs nothing and expands no other variable, so a path built while the command runs is not
found here (the sandbox still holds, and the command's own errors are diagnosed after).
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

#: More words than this are data (a heredoc), not a command's arguments.
_MAX_WORDS = 2000
_HOME = re.compile(
    r"^(?:~(?=$|[\\/])|\$HOME\b|\$\{HOME\}|\$env:(?:USERPROFILE|HOME)\b)", re.IGNORECASE
)
#: A path inside a longer word: ``--file=/x``, a quoted script's ``open('/x')``.
_INSIDE = re.compile(
    r"(?:~|\$HOME|\$\{HOME\})?/[^\s'\"`;|&<>()=,]+"
    r"|(?:[A-Za-z]:[\\/]|\$env:(?:USERPROFILE|HOME)[\\/])[^\s'\"`;|&<>()=,]+",
    re.IGNORECASE,
)
_GLOB = re.compile(r"[*?\[{]")


def _words(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=os.name != "nt", punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:  # an unclosed quote: the shell will say so; take the plain words
        words = command.split()
    return [word.strip("'\"") for word in words[:_MAX_WORDS]]


def _placed(word: str, base: Path) -> Path | None:
    """``word`` as a path from ``base``, cut before its first wildcard."""
    home = _HOME.match(word)
    if home is not None:
        word = str(Path.home()) + word[home.end() :]
    if wild := _GLOB.search(word):
        word = word[: wild.start()]
        word = word[: max(word.rfind("/"), word.rfind(os.sep)) + 1]
    if not word or len(word) > 4096 or "\n" in word or "://" in word:
        return None
    return Path(os.path.normpath(base / word))


def _candidates(command: str, cwd: Path | str) -> list[tuple[str, Path]]:
    """``(text, path)`` of every part of ``command`` that could be a path."""
    base = Path(cwd)
    found: list[tuple[str, Path]] = []
    previous = ""
    for word in _words(command):
        placed = _placed(word, base)
        if previous in ("cd", "pushd", "Set-Location", "sl") and placed is not None:
            base = placed
        previous = word
        for text in dict.fromkeys((word, *(match.group() for match in _INSIDE.finditer(word)))):
            if (path := _placed(text, base)) is not None:
                found.append((text, path))
    return found


def placed_paths(command: str, cwd: Path | str) -> tuple[Path, ...]:
    """Every path ``command`` names, whether or not something is there."""
    return tuple(dict.fromkeys(path for _, path in _candidates(command, cwd)))


def named_paths(command: str, cwd: Path | str) -> tuple[Path, ...]:
    """Every existing path ``command`` names, resolved from ``cwd`` and each ``cd`` in it."""
    paths = dict.fromkeys(path for _, path in _candidates(command, cwd))
    return tuple(path for path in paths if os.path.lexists(path))


def unplaced_names(command: str, cwd: Path | str) -> frozenset[str]:
    """The file names ``command`` writes in a path that is not there as written.

    ``"$folder/config.yaml"`` gives ``config.yaml``: the only trace of a path the command puts
    together while it runs. A path that exists as written says what it is itself, so the
    folders on its way never count as names.
    """
    return frozenset(
        re.split(r"[\\/]", text)[-1]
        for text, path in _candidates(command, cwd)
        if _GLOB.search(text) or not os.path.lexists(path)
    )


__all__ = ["named_paths", "placed_paths", "unplaced_names"]
