"""Importing a plugin's file, the same way in the server and in a plugin's own process.

The folder a plugin's Python is in becomes a private package, so its files can import each
other relatively. Only the standard library is needed here: the plugin's process loads this
module too.
"""

from __future__ import annotations

import hashlib
import importlib
import sys
import traceback
import types
from pathlib import Path

from clio_agent.platform_paths import win_extended_path


def import_under(folder: Path, parts: tuple[str, ...]) -> types.ModuleType:
    """The module ``parts`` of the package that ``folder`` is, imported once.

    Imports are kept for each folder, and an installed plugin's folder changes with its
    version.
    """

    digest = hashlib.sha256(str(folder.resolve()).encode("utf-8")).hexdigest()[:16]
    package = f"_clio_plugin_{digest}"
    for depth in range(len(parts)):
        name = ".".join((package, *parts[:depth]))
        if name not in sys.modules:
            made = types.ModuleType(name)
            made.__path__ = [win_extended_path(folder.joinpath(*parts[:depth]).absolute())]
            made.__package__ = name
            sys.modules[name] = made
    return importlib.import_module(".".join((package, *parts)))


def raised_at(root: Path, exc: BaseException) -> tuple[Path, int] | None:
    """The file under ``root``, and the line in it, that ``exc`` came through last."""

    if isinstance(exc, SyntaxError) and exc.filename:
        frames = [(exc.filename, exc.lineno or 0)]
    else:
        frames = [
            (row.filename, row.lineno or 0) for row in traceback.extract_tb(exc.__traceback__)
        ]
    found = [(Path(name), line) for name, line in frames if Path(name).is_relative_to(root)]
    return found[-1] if found else None


__all__ = ["import_under", "raised_at"]
