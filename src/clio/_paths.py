"""Where a path written in a file starts from, and where something was written."""

from __future__ import annotations

import ast
import inspect
import os
import sys
import textwrap
from collections.abc import Callable
from dataclasses import field
from pathlib import Path
from typing import Any, NamedTuple


class Place(NamedTuple):
    """A line of a file."""

    #: Its absolute path; empty in a REPL or a notebook.
    file: str = ""
    #: From 1; 0 when it is not known.
    line: int = 0


def place() -> Place:
    """The line that is running outside ``clio``: the one that wrote what is being made."""

    depth = 1
    while True:
        try:
            frame = sys._getframe(depth)  # noqa: SLF001 - the only way to name the caller
        except ValueError:
            return Place()
        module = str(frame.f_globals.get("__name__") or "")
        if module != "clio" and not module.startswith("clio."):
            source = frame.f_globals.get("__file__")
            return Place(os.path.abspath(source), frame.f_lineno) if source else Place()
        depth += 1


def placed() -> Any:
    """A field of a frozen value that keeps where it was written. It is no part of the value."""

    return field(default_factory=place, init=False, repr=False, compare=False)


def place_of(function: Callable[..., Any]) -> Place:
    """Where ``function`` is defined: the line of its ``def``, not of a decorator above it."""

    code = getattr(inspect.unwrap(function), "__code__", None)
    if code is None or not os.path.isfile(code.co_filename):
        return Place()
    line = code.co_firstlineno
    try:
        body = ast.parse(textwrap.dedent(inspect.getsource(code))).body
    except (OSError, SyntaxError):  # a file that changed since, or a lambda in an expression
        body = []
    if body and isinstance(body[0], ast.FunctionDef | ast.AsyncFunctionDef):
        line += body[0].lineno - 1
    return Place(os.path.abspath(code.co_filename), line)


def beside_caller(path: str | os.PathLike[str]) -> Path:
    """``path`` made absolute: ``~`` is the home folder, and a relative path starts at the
    folder of the Python file that wrote it (the current folder in a REPL or notebook)."""

    given = Path(path).expanduser()
    if given.is_absolute():
        return Path(os.path.normpath(given))
    file = place().file
    return Path(os.path.normpath(Path(os.path.dirname(file) if file else os.getcwd()) / given))


__all__ = ["Place", "beside_caller", "place", "place_of", "placed"]
