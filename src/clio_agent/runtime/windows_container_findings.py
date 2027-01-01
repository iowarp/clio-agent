"""Which programs CLIO saw need what no Windows container has, kept until they change.

What a program starts is known only by running it: a Node server that gives a child process pipes,
or a script that runs Git, says so when it gets there (:func:`.windows_containers.unfit_note`).
CLIO writes that down here, in the receipt of the sandbox's setup, so that it happens once and not
after each start of CLIO. It counts for as long as the program, the Python or Node it runs on and
the code of its package stay as they are. Then it is tried in a container again.

A command line may hold a secret, so only its digest is kept.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from typing import Any

from clio_agent.runtime import windows_entries

logger = logging.getLogger(__name__)

__all__ = ["KEY", "forget", "keep", "known", "mentions", "seen"]

#: Where the receipt keeps them, by the digest of what was run.
KEY = "outside"
#: The same for this process, which also has those that could not be written.
_KNOWN: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
#: What makes a folder a package, and which files of one are its code.
_PACKAGES = ("package.json", "pyproject.toml", "plugin.json", ".claude-plugin")
_CODE = frozenset({".js", ".cjs", ".mjs", ".ts", ".py", ".cmd", ".bat", ".ps1"})
_NOT_ITS_OWN = frozenset({"node_modules", ".git", ".venv", "__pycache__"})
#: A package with more code than this is told by its script alone.
_MOST_FILES = 2000
#: In more code than this nothing is searched for: it may be there.
_MOST_SEARCHED = 20000


def known(line: Sequence[str]) -> bool:
    """Whether ``line`` was seen to need that, and what it runs is still as it was."""
    name = _digest(line)
    with _LOCK:
        found = _KNOWN.get(name) or (windows_entries.receipt().get(KEY) or {}).get(name)
    if not isinstance(found, dict):
        return False
    if found.get("as") == _as_it_is([Path(path) for path in found.get("files") or ()]):
        return True
    with _LOCK:
        _KNOWN.pop(name, None)  # it is another now
    return False


def seen(line: Sequence[str]) -> bool:
    """Whether this process saw ``line`` need that, and has not looked at it again since."""
    return _digest(line) in _KNOWN


def keep(line: Sequence[str], files: Sequence[Path]) -> None:
    """Write down that ``line``, which runs ``files``, needs what no container has."""
    row = {"files": [str(file) for file in files], "as": _as_it_is(files)}
    _write(_digest(line), row)


def forget(line: Sequence[str]) -> None:
    """``line`` works in a container now."""
    name = _digest(line)
    if name in _KNOWN or name in (windows_entries.receipt().get(KEY) or {}):
        _write(name, None)


def _write(name: str, row: dict[str, Any] | None) -> None:
    """Put ``row`` under ``name``, or take it away."""
    with _LOCK:
        if row is None:
            _KNOWN.pop(name, None)
        else:
            _KNOWN[name] = row
        try:
            windows_entries.put(KEY, name, row)
        except OSError as exc:
            logger.warning("sandbox finding not kept reason=receipt_not_written error=%r", exc)


def _digest(line: Sequence[str]) -> str:
    return hashlib.sha256("\0".join(line).encode("utf-8", "replace")).hexdigest()


def _as_it_is(files: Sequence[Path]) -> str:
    """What changes when one of ``files``, or the code of the package it is in, does."""
    found = hashlib.sha256()
    for file in files:
        for path in (file, *_code_beside(file)):
            try:
                stat = path.stat()
                seen = f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}\n"
            except OSError:
                seen = f"{path}\0gone\n"
            found.update(seen.encode("utf-8", "replace"))
            if path.name == "package.json":  # its version, whatever date npm gave the files
                found.update(_read(path))
    return found.hexdigest()


def _read(path: Path, most: int = -1) -> bytes:
    try:
        with path.open("rb") as file:
            return file.read(most)
    except OSError:
        return b""


def _code_beside(file: Path) -> list[Path]:
    """The code of the package that the script ``file`` is part of; none for another program."""
    if file.suffix.lower() not in _CODE and not (file.suffix == "" and _read(file, 2) == b"#!"):
        return []
    package = next(
        (at for at in file.parents if any((at / mark).exists() for mark in _PACKAGES)), None
    )
    if package is None:
        return []
    code: list[Path] = []
    for path in _files(package):
        code.append(path)
        if len(code) > _MOST_FILES:
            return []
    return sorted(code)


def mentions(script: Path, word: bytes) -> bool:
    """Whether ``script``, the code of its package or that of a package beside it has ``word``."""
    beside = [at for at in script.parents if at.name == "node_modules"]
    around = (
        beside[-1]
        if beside
        else next((at for at in script.parents if (at / "package.json").exists()), None)
    )
    if word in _read(script):
        return True
    for count, path in enumerate(_files(around, ()) if around else ()):
        if count > _MOST_SEARCHED or word in _read(path):
            return True
    return False


def _files(package: Path, left_out: Collection[str] = _NOT_ITS_OWN) -> Iterator[Path]:
    for folder, folders, names in os.walk(package):
        folders[:] = [name for name in folders if name not in left_out]
        yield from (
            Path(folder, name)
            for name in names
            if name == "package.json" or Path(name).suffix.lower() in _CODE
        )
