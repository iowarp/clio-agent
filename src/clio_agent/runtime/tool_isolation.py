"""Single-owner tool resolution and cache/data isolation for CLIO child processes.

Every ``uv``, ``npm``/``pnpm``, and ``claude`` child process CLIO spawns must:
1. Prefer CLIO's own bundled ``uv`` ahead of any user ``uv`` on ``PATH``.
2. Keep its caches, downloaded Pythons, tool installs, and temp/XDG state inside
   CLIO's home (or the workspace scratch root) — never writing into the user's
   ``C:\\Users\\<name>`` profile when CLIO is installed on another drive or home.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Collection, MutableMapping
from pathlib import Path

from clio_agent import paths

__all__ = [
    "apply_tool_isolation",
    "bundled_uv_dir",
    "claude_env_overrides",
    "claude_process_env",
    "prepend_bundled_tool_dirs",
    "uv_process_env",
]


def _prepend_path(env: MutableMapping[str, str], folder: Path) -> None:
    """Put ``folder`` at the front of ``env['PATH']`` without duplicating it."""
    target = str(folder)
    wanted = os.path.normcase(os.path.normpath(target))
    rest = [
        part
        for part in env.get("PATH", "").split(os.pathsep)
        if part and os.path.normcase(os.path.normpath(part)) != wanted
    ]
    env["PATH"] = os.pathsep.join([target, *rest])


def bundled_uv_dir(interpreter: str | None = None) -> Path | None:
    """Return the CLIO-owned directory containing CLIO's bundled ``uv``, else ``None``.

    Checks only CLIO-owned locations (never ``PATH`` or ``~/.local/bin``) so a
    user's own ``uv`` on ``PATH`` is never promoted ahead of CLIO's bundled copy.
    """
    from clio_agent.tools.desktop_mcp_runtime import (  # noqa: PLC0415
        resolve_bundled_runtime_root,
    )

    executable = "uv.exe" if os.name == "nt" else "uv"
    python = Path(interpreter or sys.executable).absolute()
    bundled_env = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip()
    bundled_root = resolve_bundled_runtime_root()
    candidates = [
        *([Path(bundled_env) / "bin" / executable] if bundled_env else []),
        *([bundled_root / "bin" / executable] if bundled_root is not None else []),
        python.parent / executable,
        *(parent / "bin" / executable for parent in python.parents[0:4]),
        *(
            [Path(os.environ["CLIO_BIN_DIR"]) / executable]
            if os.environ.get("CLIO_BIN_DIR")
            else []
        ),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.parent
    return None


def prepend_bundled_tool_dirs(
    env: MutableMapping[str, str], *, interpreter: str | None = None
) -> Path | None:
    """Prepend CLIO's bundled ``uv`` directory to ``env['PATH']`` when present."""
    uv_dir = bundled_uv_dir(interpreter)
    if uv_dir is not None:
        _prepend_path(env, uv_dir)
    return uv_dir


def _is_under(path_text: str, root: Path) -> bool:
    if not path_text:
        return False
    try:
        Path(path_text).resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def apply_tool_isolation(
    env: MutableMapping[str, str],
    *,
    cache_root: Path | None = None,
    uv_cache: Path | None = None,
    uv_python: Path | None = None,
    uv_tools: Path | None = None,
    npm_cache: Path | None = None,
    preserve_keys: Collection[str] = (),
    interpreter: str | None = None,
) -> None:
    """Pin ``uv``, ``npm``/``pnpm``, and XDG cache/data/state dirs inside a granted cache root.

    Prepends CLIO's bundled ``uv`` directory to ``PATH`` so bare ``uv``/``uvx``
    invocations never pick up a user's ``uv`` from ``PATH``. Keys in
    ``preserve_keys`` (for example explicit MCP server ``spec.env`` declarations)
    are left untouched. When ``cache_root`` is supplied (for example a confined
    shell's workspace or scratch cache), mutable tool/XDG dirs live under that
    root rather than CLIO's host-wide user cache.
    """
    preserved = set(preserve_keys)
    uv_dir = prepend_bundled_tool_dirs(env, interpreter=interpreter)
    if uv_dir is not None and "CLIO_UV" not in preserved:
        uv_name = "uv.exe" if os.name == "nt" else "uv"
        env["CLIO_UV"] = str(uv_dir / uv_name)

    resolved_cache_root = cache_root if cache_root is not None else paths.user_cache_dir()
    default_uv_cache = uv_cache or paths.shared_uv_cache_dir()
    default_uv_python = uv_python or paths.shared_uv_python_dir()
    default_uv_tools = uv_tools or (resolved_cache_root / "uv" / "tools")
    default_npm_cache = npm_cache or (resolved_cache_root / "nc")
    default_pnpm_home = resolved_cache_root / "pm"
    xdg_root = resolved_cache_root / "xdg"

    # Keep a scoped installation's own ``<prefix>/uv-tools`` only when using the
    # host-wide cache; confined callers pass ``cache_root`` so ``uvx`` lockfiles
    # under ``UV_TOOL_DIR`` stay inside granted write territory.
    from clio_agent.runtime.installation_tools import installation_prefix  # noqa: PLC0415

    prefix = installation_prefix()
    keep_scoped_tools = (
        cache_root is None
        and prefix is not None
        and _is_under(env.get("UV_TOOL_DIR", ""), prefix / "uv-tools")
    )

    assignments: dict[str, str] = {
        "UV_CACHE_DIR": str(default_uv_cache),
        "UV_PYTHON_INSTALL_DIR": str(default_uv_python),
        "UV_PYTHON_INSTALL_BIN": "0",
        "UV_PYTHON_INSTALL_REGISTRY": "0",
        "npm_config_cache": str(default_npm_cache),
        "PNPM_HOME": str(default_pnpm_home),
        "XDG_CACHE_HOME": str(xdg_root / "cache"),
        "XDG_DATA_HOME": str(xdg_root / "data"),
        "XDG_STATE_HOME": str(xdg_root / "state"),
    }
    if not keep_scoped_tools:
        assignments["UV_TOOL_DIR"] = str(default_uv_tools)
        assignments["UV_TOOL_BIN_DIR"] = str(default_uv_tools / "bin")

    for key, value in assignments.items():
        if key not in preserved:
            env[key] = value


def uv_process_env(*, interpreter: str | None = None) -> dict[str, str]:
    """Full child environment for internal ``uv`` / ``pip`` installer subprocesses."""
    env = dict(os.environ)
    apply_tool_isolation(env, interpreter=interpreter)
    return env


def claude_env_overrides() -> dict[str, str]:
    """CLIO-home cache/data/temp overrides for ``claude`` CLI subprocesses.

    Keeps Claude CLI's XDG caches, state, and temp files inside CLIO's home
    without overriding ``CLAUDE_CONFIG_DIR`` (which holds the user's OAuth
    credentials in ``~/.claude``).
    """
    base = paths.user_cache_dir() / "claude-code"
    tmp = base / "tmp"
    xdg_cache = base / "xdg" / "cache"
    xdg_data = base / "xdg" / "data"
    xdg_state = base / "xdg" / "state"
    for folder in (tmp, xdg_cache, xdg_data, xdg_state):
        folder.mkdir(parents=True, exist_ok=True)
    return {
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_DATA_HOME": str(xdg_data),
        "XDG_STATE_HOME": str(xdg_state),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "TMPDIR": str(tmp),
    }


def claude_process_env() -> dict[str, str]:
    """Full child environment for ``claude --version`` and CLI probes."""
    env = dict(os.environ)
    env.update(claude_env_overrides())
    return env
