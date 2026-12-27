"""The limits and path rules of plugin files that arrive over the API.

A plugin uploaded as a map of files (:mod:`clio_agent.plugins.local`) and what a script
sends with its agent (:mod:`clio_agent.plugins.script_content`) obey the same ones. The
Python client checks them before it sends, so this module imports nothing of the server.
"""

from __future__ import annotations

from pathlib import PurePosixPath

MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 128


def relative_path(value: str) -> str:
    """``value`` as a portable path inside the plugin's folder.

    Raises:
        ValueError: It leaves the folder, or some system cannot store it.
    """

    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in value
        or ":" in value
        or any(ord(char) < 32 or char in '<>"|?*' for char in value)
        or any(
            part.endswith((".", " "))
            or part.split(".")[0].upper()
            in {
                "CON",
                "PRN",
                "AUX",
                "NUL",
                *{f"COM{i}" for i in range(1, 10)},
                *{f"LPT{i}" for i in range(1, 10)},
            }
            for part in path.parts
        )
        or any(part in {".git", ".venv", "node_modules"} for part in path.parts)
    ):
        raise ValueError("Every extension file must stay inside its own folder")
    return path.as_posix()


__all__ = ["MAX_BYTES", "MAX_FILES", "relative_path"]
