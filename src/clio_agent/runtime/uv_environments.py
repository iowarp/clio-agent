"""Environments CLIO lays out with ``uv``: what every kind of them shares.

The document packages (:mod:`clio_agent.runtime.document_runtime`) and a plugin's own
packages (:mod:`clio_agent.plugins.environments`) each live in a virtual environment built on
the Python that runs CLIO, and are installed from wheels whose hashes are pinned.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

__all__ = [
    "built_for_this_interpreter",
    "clio_uv",
    "environment_python",
    "no_window",
    "pinned_install_command",
    "venv_command",
]


def clio_uv() -> str | None:
    """CLIO's ``uv``: the one its bundle carries, then the installation's, then ``PATH``'s."""

    from clio_agent.providers.dependencies import _uv_executable  # noqa: PLC0415
    from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

    name = "uv.exe" if os.name == "nt" else "uv"
    bundled = bundled_root()
    if bundled is not None and (carried := bundled / "bin" / name).is_file():
        return str(carried)
    return _uv_executable(sys.executable)


def no_window() -> dict[str, Any]:
    """The ``Popen`` options that keep a console window from opening on Windows."""

    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}


def environment_python(environment: Path) -> Path:
    """The interpreter of a virtual environment."""

    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def built_for_this_interpreter(environment: Path) -> bool:
    """Whether a kept environment still derives from the interpreter running CLIO.

    What an environment is kept under does not name the installation's path. A macOS app
    first opened translocated (from the DMG, Downloads or a quarantined copy), then moved to
    /Applications, leaves an environment whose ``home`` no longer exists, or one that silently
    keeps using an older copy of the app that still exists.
    """
    try:
        lines = (environment / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except OSError:
        return True  # Nothing recorded to compare; the import probe still verifies it.
    recorded = next(
        (
            value.strip()
            for key, _, value in (line.partition("=") for line in lines)
            if key.strip() == "home"
        ),
        "",
    )
    if not recorded:
        return True
    try:
        home = Path(recorded).resolve(strict=True)
    except OSError:
        return False
    base = Path(sys.base_prefix)
    current = {
        Path(sys.executable).resolve().parent,
        Path(getattr(sys, "_base_executable", sys.executable)).resolve().parent,
        base.resolve(),
        (base / "bin").resolve(),
    }
    return home in current


def venv_command(uv: str, environment: Path, *flags: str) -> list[str]:
    """The command that makes ``environment`` on the Python that runs CLIO."""

    base = [uv, "venv", "--no-managed-python", "--python", sys.executable]
    return [*base, *flags, str(environment)]


def pinned_install_command(uv: str, environment: Path, packages: Path, *flags: str) -> list[str]:
    """The command that gives ``environment`` exactly what ``packages`` pins.

    Only wheels are installed, because building a source package runs its code, and each must
    have the hash ``packages`` (requirements with hashes, or a ``pylock.toml``) gives.
    """

    python = str(environment_python(environment))
    pinned = ["--require-hashes", "--only-binary=:all:"]
    return [uv, "pip", "sync", "--python", python, str(packages), *pinned, *flags]
