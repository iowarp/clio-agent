"""Where a path written in a script starts from."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def beside_caller(path: str | os.PathLike[str]) -> Path:
    """``path`` made absolute: ``~`` is the home folder, and a relative path starts at the
    folder of the Python file that wrote it (the current folder in a REPL or notebook)."""

    given = Path(path).expanduser()
    if given.is_absolute():
        return Path(os.path.normpath(given))
    here = os.getcwd()
    depth = 1
    while True:
        try:
            frame = sys._getframe(depth)  # noqa: SLF001 - the only way to name the caller
        except ValueError:
            break
        module = str(frame.f_globals.get("__name__") or "")
        if module != "clio" and not module.startswith("clio."):
            source = frame.f_globals.get("__file__")
            here = os.path.dirname(os.path.abspath(source)) if source else here
            break
        depth += 1
    return Path(os.path.normpath(Path(here) / given))


__all__ = ["beside_caller"]
