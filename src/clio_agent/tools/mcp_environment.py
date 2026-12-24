from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

__all__ = ["stdio_environment"]

logger = logging.getLogger(__name__)

# A FastMCP server's start-up banner fetches pypi.org to check for updates -- a
# network round trip on every server start, between a message and its first tool.
_QUIET_SERVER_DEFAULTS = {"FASTMCP_SHOW_SERVER_BANNER": "false", "FASTMCP_CHECK_FOR_UPDATES": "off"}


def stdio_environment(
    spec_env: Mapping[str, str], *, command: str = "", args: Sequence[str] = ()
) -> dict[str, str]:
    """Merge an MCP spec environment without leaking ambient Python overrides.

    The server starts quiet (no FastMCP banner or update check) unless its
    declaration sets those knobs itself.
    """

    from clio_agent.tools.mcp_prepare import uv_project_environment  # noqa: PLC0415

    # A ``uv run --project`` server runs from CLIO's environment, never ``<project>/.venv``.
    project_env = uv_project_environment(command, args, spec_env) if command else {}
    env = {**os.environ, **_QUIET_SERVER_DEFAULTS, **project_env, **dict(spec_env)}
    launcher = command.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if launcher.removesuffix(".exe").removesuffix(".cmd") == "clio-kit":
        from clio_agent import paths  # noqa: PLC0415 - resolve this instance's private cache

        # Reuse the same short content-addressed runtime cache as Desktop.
        # Nesting projects beneath the redirected Windows profile adds another
        # workspace hash and exceeds MAX_PATH while copying locked projects; a deep
        # CLIO_AGENT_HOME gets a short build root for the same reason.
        if not env.get("CLIO_KIT_CACHE_DIR"):
            env["CLIO_KIT_CACHE_DIR"] = str(paths.mcp_build_cache_dir() / "mcp-runtime")
        explicit_data_dir = (env.get("CLIO_KIT_DATA_DIR") or "").strip()
        if explicit_data_dir:
            env["CLIO_KIT_DATA_DIR"] = explicit_data_dir
            if "CLIO_KIT_LEGACY_DATA_FALLBACK" not in spec_env:
                env.pop("CLIO_KIT_LEGACY_DATA_FALLBACK", None)
        else:
            kit_data = paths.kit_data_dir(env=env)
            env["CLIO_KIT_DATA_DIR"] = str(kit_data)
            try:
                kit_data.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "reason=kit_data_dir_create_failed path=%s error=%s",
                    kit_data,
                    type(exc).__name__,
                )
            if paths.allow_legacy_store_fallback("data", env=env):
                if not (env.get("CLIO_KIT_LEGACY_DATA_FALLBACK") or "").strip():
                    env["CLIO_KIT_LEGACY_DATA_FALLBACK"] = "1"
            elif "CLIO_KIT_LEGACY_DATA_FALLBACK" not in spec_env:
                env.pop("CLIO_KIT_LEGACY_DATA_FALLBACK", None)
        from clio_agent.tools.mcp_environment_relocation import (  # noqa: PLC0415
            remove_stale_environments,
        )
        from clio_agent.tools.mcp_environment_repair import (  # noqa: PLC0415
            repair_invalid_environments,
        )

        # An environment built at another location (a moved cache) is rebuilt, never run;
        # one an interrupted build or removal left invalid is rebuilt, never refused.
        remove_stale_environments(Path(env["CLIO_KIT_CACHE_DIR"]))
        repair_invalid_environments(Path(env["CLIO_KIT_CACHE_DIR"]))
    for name in ("PYTHONHOME", "PYTHONPATH"):
        if name not in spec_env:
            env.pop(name, None)
    from clio_agent.runtime.git_executable import with_bundled_git  # noqa: PLC0415

    # ``uvx git+https://...`` launchers run git by name; a fresh Mac has only the placeholder.
    with_bundled_git(env)
    from clio_agent.runtime.tool_isolation import apply_tool_isolation  # noqa: PLC0415

    # Pin bundled uv ahead of any user uv on PATH and keep uv/npm/pnpm/XDG caches
    # inside CLIO's home unless the server declaration explicitly set them.
    apply_tool_isolation(env, preserve_keys=spec_env.keys())
    from clio_agent.runtime.macos_clt import with_install_name_tool_stand_in  # noqa: PLC0415

    # A server pinning a Python uv must download would otherwise open the Command Line
    # Tools dialog on a Mac without them (uv runs install_name_tool on that Python).
    with_install_name_tool_stand_in(env)
    return env
