"""Launchers that run a server from uv's tool environments: ``uvx`` and ``uv tool run``.

:mod:`clio_agent.tools.mcp_prepare` provisions a server's environment before it starts. For
these launchers it needs the interpreter a ``uv tool install`` console script runs
(:func:`launcher_interpreter`) and, where builds run outside the fence, the argv that builds
a ``uvx`` server's ephemeral environment without starting the server (:func:`uvx_warm_argv`),
or the environment of a script that names its own packages (:func:`uv_script_sync_argv`).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path


def _uv_tool_python(launcher: Path) -> Path | None:
    """The interpreter of a ``uv tool install`` console script in uv's tool bin folder."""

    bin_dirs = [os.environ.get("UV_TOOL_BIN_DIR", ""), str(Path.home() / ".local" / "bin")]
    parent = os.path.normcase(str(launcher.parent))
    if not any(value and os.path.normcase(str(Path(value))) == parent for value in bin_dirs):
        return None
    tools = os.environ.get("UV_TOOL_DIR") or ""
    if not tools:
        roaming = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        tools = str(Path(roaming) / "uv" / "tools") if os.name == "nt" else ""
    if not tools:
        data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        tools = str(Path(data) / "uv" / "tools")
    scripts = "Scripts" if os.name == "nt" else "bin"
    python = Path(tools) / launcher.stem / scripts / ("python.exe" if os.name == "nt" else "python")
    return python if python.is_file() else None


def launcher_interpreter(resolved_command: str) -> str | None:
    """The Python interpreter that runs the ``clio-kit`` console script ``resolved_command``.

    A script in a virtual environment sits beside its interpreter; a ``uv tool``
    script runs its tool environment's interpreter. Anything else is unknown (``None``).
    """

    launcher = Path(resolved_command)
    sibling = launcher.with_name("python.exe" if os.name == "nt" else "python")
    if sibling.is_file() and (launcher.parent.parent / "pyvenv.cfg").is_file():
        return str(sibling)
    tool = _uv_tool_python(launcher)
    return str(tool) if tool is not None else None


def _uvx_parts(command: str, args: Sequence[str]) -> tuple[list[str], list[str], list[str]] | None:
    """``(launcher's words, its options, the server's command line)`` of a ``uvx`` / ``uv tool
    run`` declaration, the options with ``--from``. ``None`` for another launcher, or when an
    option this module does not model makes the server's command impossible to locate safely."""

    from clio_agent.tools.launcher_cache_lock import _launcher_name  # noqa: PLC0415
    from clio_agent.tools.uv_launcher import _BOOL_FLAGS, _VALUE_FLAGS, _is_uv  # noqa: PLC0415

    tokens = [str(arg) for arg in args]
    if _launcher_name(command) == "uvx":
        prefix: list[str] = []
    elif _is_uv(command) and tokens[:2] == ["tool", "run"]:
        prefix, tokens = ["tool", "run"], tokens[2:]
    else:
        return None
    options: list[str] = []
    has_source = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.startswith("-") or token == "-":
            break
        flag, _, inline = token.partition("=")
        if flag == "--from" or flag in _VALUE_FLAGS:
            width = 1 if inline else 2
            if index + width > len(tokens):
                return None
            has_source = has_source or flag == "--from"
            options.extend(tokens[index : index + width])
            index += width
            continue
        if flag in _BOOL_FLAGS and not inline:
            options.append(token)
            index += 1
            continue
        return None
    if index >= len(tokens):
        return None
    if not has_source:
        options.extend(["--from", tokens[index]])
    return prefix, options, tokens[index:]


def uvx_warm_argv(command: str, args: Sequence[str], resolved: str) -> tuple[str, ...] | None:
    """The argv that builds a ``uvx`` / ``uv tool run`` server's environment without starting it.

    The declared options are kept and the server command is replaced by the environment's
    Python, which prints where it is (:data:`.prepared_launch.WARM`). uv keys the ephemeral
    environment on the requirements, not on the command, so this is the server's. ``None``
    where :func:`_uvx_parts` is.
    """
    from clio_agent.tools.prepared_launch import WARM  # noqa: PLC0415 - it imports this module

    if (parts := _uvx_parts(command, args)) is None:
        return None
    prefix, options, _ = parts
    return (resolved, *prefix, *options, "python", "-c", WARM)


def uvx_server(command: str, args: Sequence[str]) -> list[str] | None:
    """The server's own command line in a ``uvx`` declaration; ``None`` for anything else."""
    parts = _uvx_parts(command, args)
    return parts[2] if parts is not None else None


def _script_parts(command: str, args: Sequence[str]) -> tuple[list[str], list[str]] | None:
    """``(options, the script with its arguments)`` of ``uv run --script server.py``. ``None``
    when ``command`` is not that launcher, or has an option before the script that ``uv sync``
    is not known to take alike."""

    from clio_agent.tools.mcp_prepare import (  # noqa: PLC0415 - it imports this module
        _SYNC_BOOL_FLAGS,
        _SYNC_VALUE_FLAGS,
    )
    from clio_agent.tools.uv_launcher import _is_uv  # noqa: PLC0415

    tokens = [str(arg) for arg in args]
    if not _is_uv(command) or tokens[:1] != ["run"]:
        return None
    options: list[str] = []
    is_script, index = False, 1
    while index < len(tokens) and tokens[index].startswith("-"):
        flag, _, inline = tokens[index].partition("=")
        width = 2 if flag in _SYNC_VALUE_FLAGS and not inline else 1
        if flag in ("--script", "-s"):
            is_script = True
        elif flag in _SYNC_VALUE_FLAGS or flag in _SYNC_BOOL_FLAGS or flag in ("--quiet", "-q"):
            options.extend(tokens[index : index + width])
        else:
            return None
        index += width
    if not is_script or index >= len(tokens):
        return None
    return options, tokens[index:]


def uv_script_sync_argv(command: str, args: Sequence[str], resolved: str) -> tuple[str, ...] | None:
    """The argv that builds the environment of ``uv run --script server.py``, and no more.

    ``uv sync --script`` makes the environment ``uv run`` then finds: uv keys it on the
    script's path. ``None`` where :func:`_script_parts` is.
    """
    if (parts := _script_parts(command, args)) is None:
        return None
    options, script = parts
    return (resolved, "sync", *options, "--script", script[0])


def script_of(command: str, args: Sequence[str]) -> list[str] | None:
    """The script with its arguments in a ``uv run --script`` declaration, else ``None``."""
    parts = _script_parts(command, args)
    return parts[1] if parts is not None else None
