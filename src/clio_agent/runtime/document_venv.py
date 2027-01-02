"""Where the document environment's venv and uv cache live, relative to this interpreter."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

from clio_agent.runtime.uv_environments import environment_python, no_window

#: Left in an environment whose every package was imported once: :func:`_installed` of it.
_CHECKED_STAMP = "clio-checked.txt"


def _installed(environment: Path) -> str:
    """What is installed in ``environment``, as an installer leaves it.

    Installing, upgrading, repairing or removing a package changes the folder that records it,
    and a new interpreter the link to it. What using the packages writes (bytecode) does not.

    Raises:
        OSError: It is not there, or not whole.
    """
    base = str(environment)
    packages = Path(sysconfig.get_path("purelib", "venv", vars={"base": base, "platbase": base}))
    rows = [sys.version]
    for path in (environment / "pyvenv.cfg", environment_python(environment)):
        found = path.stat()
        rows.append(f"{path.name} {found.st_ino} {found.st_size} {found.st_mtime_ns}")
    with os.scandir(packages) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            if entry.name == "__pycache__":
                continue
            row = entry.name
            if row.endswith(".dist-info"):
                found = entry.stat()
                row += f" {found.st_ino} {found.st_mtime_ns}"
            rows.append(row)
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def was_checked(environment: Path) -> bool:
    """Whether every package of ``environment`` was imported since it was last changed."""
    try:
        stamp = (environment / _CHECKED_STAMP).read_text(encoding="utf-8")
        return stamp == _installed(environment)
    except OSError:
        return False


def mark_checked(environment: Path) -> None:
    """Record that every package of ``environment`` was imported just now."""
    (environment / _CHECKED_STAMP).write_text(_installed(environment), encoding="utf-8")


def _set_environment_home(environment: Path) -> None:
    """Point a relocated venv at this interpreter; Windows launchers need an absolute home.

    Run from a virtualenv, that is the virtualenv's base interpreter: a venv whose home
    is another venv's launcher directory runs as that other venv, not as itself.
    """
    config = environment / "pyvenv.cfg"
    home = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve().parent)
    lines = config.read_text(encoding="utf-8").splitlines()
    config.write_text(
        "\n".join(
            f"home = {home}" if line.partition("=")[0].strip() == "home" else line for line in lines
        )
        + "\n",
        encoding="utf-8",
    )


def _uv_cache_dir(uv: str) -> Path | None:
    """The cache ``uv`` uses by default here (``uv cache dir``), or None if it cannot say."""
    try:
        process = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [uv, "cache", "dir"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            **no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path(process.stdout.strip()) if process.returncode == 0 else None
    return path if path is not None and path.is_absolute() else None


def _filesystem(path: Path) -> int | None:
    """The device holding ``path``'s nearest existing ancestor, if it is writable."""
    for candidate in (path, *path.parents):
        if os.path.exists(candidate):
            return os.stat(candidate).st_dev if os.access(candidate, os.W_OK) else None
    return None


def _document_uv_cache(uv: str, home: Path, *, bundled: bool) -> Path:
    """The uv cache for the document environment beside ``home``.

    A release lays the environment out from the runtime's bundled wheels, so its cache is
    CLIO's own: the ~500 MB it fills go with ``uninstall --purge-caches`` instead of
    staying in ``~/.cache/uv`` after CLIO is gone. A source install reuses uv's own cache
    when it is on the same filesystem: the agent's ``uv sync`` already downloaded numpy,
    matplotlib, lxml and the rest there, so they are linked rather than downloaded again.
    A cache on another drive would copy every file instead, so that keeps the private one.
    """
    private = home / "uv"
    if bundled:
        return private
    shared = _uv_cache_dir(uv)
    if shared is None:
        return private
    device = _filesystem(shared)
    return shared if device is not None and device == _filesystem(home) else private
