"""Desktop-only stdio MCP launch adaptations."""

from __future__ import annotations

import importlib.util
import os
import sys
import weakref
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_agent import paths

#: The ``-c`` entry that runs the bundled clio-kit CLI through the runtime interpreter.
CLIO_KIT_ENTRY = "from clio_kit import cli; cli()"


def desktop_mcp_log_file(namespace: str) -> Path:
    """Return the per-run stderr log file for a stdio MCP child."""

    from clio_agent.tools.mcp_stderr import mcp_log_file  # noqa: PLC0415

    return mcp_log_file(namespace)


def resolve_bundled_runtime_root() -> Path | None:
    """Resolve the desktop bundle's runtime root (the dir holding ``runtime.json``), if any.

    Walks up from ``sys.executable`` looking for the marker file the desktop installer writes
    beside the relocatable python interpreter + its bundled ``bin``/``python`` trees. Returns
    ``None`` outside the bundled desktop runtime (e.g. a dev checkout's venv, or a plain ``pip``
    install) -- callers must treat that as "not bundled", never raise. Shared by
    :func:`bundled_module_launcher` (the clio-kit MCP launcher) and
    :func:`clio_agent.runtime.sandbox_codex.detect_codex` (the bundled ``codex.exe`` lookup) so
    the ancestor walk exists in exactly one place.
    """

    executable = Path(sys.executable).resolve()
    return next(
        (parent for parent in executable.parents if (parent / "runtime.json").is_file()),
        None,
    )


def bundled_module_launcher(
    command: str, args: Sequence[str]
) -> tuple[str, list[str], dict[str, str]] | None:
    """Resolve bundled clio-kit through the relocatable runtime interpreter."""

    resolved_args = [str(value) for value in args]
    modules = {"clio-kit": ("clio_kit", CLIO_KIT_ENTRY)}
    selected = modules.get(command)
    if selected is None or importlib.util.find_spec(selected[0]) is None:
        return None

    runtime_root = resolve_bundled_runtime_root()
    if runtime_root is None:
        return None

    env: dict[str, str] = {}
    bundled_bin = runtime_root / "bin"
    if bundled_bin.is_dir():
        from clio_agent.runtime.macos_clt import with_install_name_tool_stand_in  # noqa: PLC0415

        # This PATH replaces the one stdio_environment prepared: keep its stand-in.
        ambient_path = with_install_name_tool_stand_in({"PATH": os.environ.get("PATH", "")})
        env["PATH"] = os.pathsep.join(
            part for part in (str(bundled_bin), ambient_path["PATH"]) if part
        )
    env["CLIO_KIT_CACHE_DIR"] = os.environ.get(
        "CLIO_KIT_CACHE_DIR", str(paths.mcp_build_cache_dir() / "mcp-runtime")
    )
    executable = Path(sys.executable).resolve()
    return str(executable), ["-c", selected[1], *resolved_args], env


def prepare_desktop_stdio(
    command: str,
    args: Sequence[str],
    env: Mapping[str, str] | None,
) -> tuple[str, list[str], dict[str, str]]:
    """Resolve a saved stdio declaration against the relocatable desktop runtime."""

    from clio_agent.tools.mcp_environment import stdio_environment

    raw_command = command
    raw_args = [str(value) for value in args]
    resolved_args = list(raw_args)
    launcher = bundled_module_launcher(command, raw_args)
    launcher_env: dict[str, str] = {}
    if launcher is not None:
        command, resolved_args, launcher_env = launcher
    child_env = stdio_environment(dict(env) if env else {}, command=raw_command, args=raw_args)
    child_env.update(launcher_env)
    if "CLIO_KIT_CACHE_DIR" in launcher_env:
        from clio_agent.tools.mcp_environment_relocation import (  # noqa: PLC0415
            remove_stale_environments,
        )
        from clio_agent.tools.mcp_environment_repair import (  # noqa: PLC0415
            repair_invalid_environments,
        )

        remove_stale_environments(Path(launcher_env["CLIO_KIT_CACHE_DIR"]))
        repair_invalid_environments(Path(launcher_env["CLIO_KIT_CACHE_DIR"]))
    return command, resolved_args, child_env


def attach_desktop_log(transport: Any, namespace: str, *, spec: Any = None) -> Any:
    """Attach the shared per-run stderr sink when the transport supports one."""

    from clio_agent.tools.mcp_stderr import attach_mcp_stderr_sink  # noqa: PLC0415

    return attach_mcp_stderr_sink(transport, namespace, spec=spec)


def build_confined_stdio_transport(
    confined: Any, env: dict[str, str], namespace: str, *, spec: Any = None
) -> Any:
    """Build a confined FastMCP stdio transport with shared stderr capture attached."""

    from clio_agent.tools.mcp_launch_job import install_launch_breakaway  # noqa: PLC0415
    from clio_agent.tools.spawn_diet_transport import RootedStdioTransport  # noqa: PLC0415

    install_launch_breakaway()
    transport = RootedStdioTransport(
        command=confined.command,
        args=confined.args,
        env=env,
        **confined.popen_kwargs,
    )
    # The transport respawns its child on reconnect with the same proxy port, so the
    # per-child egress channel lives exactly as long as the transport does.
    weakref.finalize(transport, confined.release)
    return attach_desktop_log(transport, namespace, spec=spec)
