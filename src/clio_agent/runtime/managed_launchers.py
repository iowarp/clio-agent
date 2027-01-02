"""Resolve the launchers CLIO ships from CLIO's own environment, never from PATH.

CLIO pins clio-kit, and every console script its environment's packages declare, as a
dependency: readiness, provisioning and the connector catalogue all read that pinned
copy. Looking a launcher up on PATH instead ran whatever the person installed under the
same name (a global ``uv tool``, an editable checkout of another branch), a different
version with different servers, so a run depended on the person's PATH.
:func:`resolve_launcher` looks in CLIO's own places first, the same way on every OS:

1. a scoped installation's own tool folder (``<prefix>/uv-tools/bin``,
   :mod:`clio_agent.runtime.installation_tools`);
2. the scripts folder of the environment running CLIO, for a launcher one of its
   installed distributions provides: a console script it declares, or a file its wheel
   installs straight into that folder (``uv`` ships ``uv`` and ``uvx`` so).

A launcher CLIO's environment declares but whose script is missing is not looked up on
PATH (``None``: the caller reports it missing). Only a command CLIO does not ship is
looked up on PATH.
"""

from __future__ import annotations

import os
import sys
import sysconfig
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace

__all__ = ["managed_launcher", "resolve_launcher", "ships_launcher"]


@lru_cache(maxsize=1)
def _declared_scripts() -> frozenset[str]:
    """The launchers the distributions of CLIO's environment install.

    Console-script entry points, plus the files a wheel installs straight into the
    environment's scripts folder (its ``.data/scripts``): ``uv`` ships ``uv`` and ``uvx``
    that way, with no entry point.
    """

    from importlib import metadata  # noqa: PLC0415

    try:
        names = {point.name for point in metadata.entry_points(group="console_scripts")}
        names.update(_installed_script_names(metadata.distributions()))
        return frozenset(names)
    except (OSError, ValueError) as exc:  # a broken distribution must not stop spawns
        trace.event("TOOLS", "managed_launchers_unreadable error=%s", exc)
        return frozenset()


def _installed_script_names(distributions: Iterable[Any]) -> set[str]:
    """The command names of files the distributions recorded in a scripts folder."""

    folders = {folder.resolve() for folder in _environment_script_dirs()}
    names: set[str] = set()
    for distribution in distributions:
        for record in distribution.files or ():
            if ".." not in record.parts:
                continue  # inside site-packages: not a script
            located = Path(distribution.locate_file(record)).resolve()
            if located.parent not in folders:
                continue
            name = located.name
            if os.name == "nt" and name.lower().endswith(".exe"):
                name = name[:-4]
            names.add(name)
    return names


def _script_names(command: str) -> tuple[str, ...]:
    return (f"{command}.exe", command) if os.name == "nt" else (command,)


def _first_script(folder: Path, command: str) -> str | None:
    for name in _script_names(command):
        candidate = folder / name
        if candidate.is_file():
            return str(candidate)
    return None


def _environment_script_dirs() -> list[Path]:
    """The folders the environment running CLIO installs console scripts into."""

    folders: list[Path] = []
    for value in (sysconfig.get_path("scripts"), str(Path(sys.executable).parent)):
        if value and Path(value) not in folders:
            folders.append(Path(value))
    return folders


def ships_launcher(command: str) -> bool:
    """Whether ``command`` is a console script CLIO's environment ships."""

    return bool(command) and not os.path.dirname(command) and command in _declared_scripts()


def _bundled_bin_dirs() -> list[Path]:
    """The ``bin`` folders of CLIO's bundled runtime (where ``uv`` / ``uvx`` live)."""

    from clio_agent.tools.desktop_mcp_runtime import (  # noqa: PLC0415
        resolve_bundled_runtime_root,
    )

    folders: list[Path] = []
    env_root = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip()
    if env_root:
        candidate = Path(env_root) / "bin"
        if candidate.is_dir():
            folders.append(candidate)
    detected = resolve_bundled_runtime_root()
    if detected is not None:
        candidate = detected / "bin"
        if candidate.is_dir() and candidate not in folders:
            folders.append(candidate)
    return folders


def _console_script_entry(command: str) -> tuple[str, str] | None:
    """Return ``(module, attr)`` for a shipped ``console_scripts`` entry point."""

    from importlib.metadata import entry_points  # noqa: PLC0415

    try:
        eps = entry_points(group="console_scripts")
    except Exception:  # noqa: BLE001
        return None
    for ep in eps:
        if ep.name == command and ":" in ep.value:
            module, attr = ep.value.split(":", 1)
            return module.strip(), attr.strip()
    return None


def _materialize_bundled_shim(command: str) -> str | None:
    """Write a relocatable launcher shim in CLIO's cache for bundled runtimes.

    ``install/build-gact-runtime.ps1`` deletes ``python/Scripts/*.exe`` because
    pip-generated launchers embed the CI build path. Materializing a tiny shim
    under CLIO's own cache directory gives every ``resolve_launcher`` caller a
    real executable without modifying the sealed runtime or falling back to PATH.
    """

    from clio_agent import paths  # noqa: PLC0415
    from clio_agent.tools.desktop_mcp_runtime import (  # noqa: PLC0415
        resolve_bundled_runtime_root,
    )

    if resolve_bundled_runtime_root() is None:
        return None
    entry = _console_script_entry(command)
    if entry is None:
        return None
    module, attr = entry
    python_exe = str(Path(sys.executable).resolve())
    code = f"from {module} import {attr}; raise SystemExit({attr}())"
    folder = paths.user_cache_dir() / "launchers"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            shim = folder / f"{command}.cmd"
            content = f'@echo off\r\n"{python_exe}" -c "{code}" %*\r\n'
        else:
            shim = folder / command
            content = f'#!/bin/sh\nexec "{python_exe}" -c "{code}" "$@"\n'
        if not shim.is_file() or shim.read_text(encoding="utf-8", errors="ignore") != content:
            tmp = folder / f".{shim.name}.{os.getpid()}.tmp"
            tmp.write_text(content, encoding="utf-8")
            if os.name != "nt":
                tmp.chmod(0o755)
            os.replace(tmp, shim)
        return str(shim)
    except OSError as exc:
        trace.event("TOOLS", "managed_launcher_shim_failed command=%s error=%s", command, exc)
        return None


def managed_launcher(command: str) -> str | None:
    """The copy of ``command`` CLIO ships, else ``None``.

    A scoped installation's ``uv-tools/bin`` comes first (its CLI launchers run that
    copy), then the bundled runtime's ``bin`` folder (``uv``, ``uvx``), then the
    scripts folder of CLIO's own environment, and finally a relocatable shim when
    the bundled runtime stripped ``python/Scripts/*.exe``.
    """

    if not command or os.path.dirname(command):
        return None
    from clio_agent.runtime.installation_tools import installation_prefix  # noqa: PLC0415
    from clio_agent.tools.desktop_mcp_runtime import (  # noqa: PLC0415
        resolve_bundled_runtime_root,
    )

    bundled_root = resolve_bundled_runtime_root()
    if bundled_root is not None:
        # An installed/bundled Desktop always uses its own bundled bin/ tools
        # (e.g. bundled uv/uvx) and never falls back to a dev venv or PATH.
        for folder in _bundled_bin_dirs():
            found = _first_script(folder, command)
            if found is not None:
                return found
    prefix = installation_prefix()
    if prefix is not None:
        found = _first_script(prefix / "uv-tools" / "bin", command)
        if found is not None:
            return found
    if bundled_root is None:
        for folder in _bundled_bin_dirs():
            found = _first_script(folder, command)
            if found is not None:
                return found
    if not ships_launcher(command):
        return None
    if bundled_root is not None:
        # Keep bundled runtimes isolated from ambient dev venv script dirs.
        resolved_root = bundled_root.resolve()
        for folder in _environment_script_dirs():
            try:
                folder.resolve().relative_to(resolved_root)
            except ValueError:
                continue
            found = _first_script(folder, command)
            if found is not None:
                return found
        return _materialize_bundled_shim(command)
    for folder in _environment_script_dirs():
        found = _first_script(folder, command)
        if found is not None:
            return found
    return _materialize_bundled_shim(command)


def resolve_launcher(command: str, path: str | None = None) -> str | None:
    """The executable ``command`` runs: CLIO's own copy, else (unshipped) PATH's.

    Args:
        command: The declared launcher (a bare name or a path).
        path: The PATH to search for a command CLIO does not ship (the process's own
            when ``None``).
    """

    from clio_agent.runtime.macos_clt import real_which  # noqa: PLC0415

    found = managed_launcher(command)
    if found is not None:
        return found
    if ships_launcher(command):
        trace.event("TOOLS", "managed_launcher_missing command=%s", command)
        return None
    found = real_which(command) if path is None else real_which(command, path)
    if found is None and command == "node":
        # The one `Runtime.documents` brings, on a computer without Node.js of its own.
        from clio_agent.runtime.document_helper_install import installed_node  # noqa: PLC0415

        node = installed_node()
        return str(node) if node is not None else None
    return found
