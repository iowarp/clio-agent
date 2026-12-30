"""The environment a stdio MCP server starts with.

It does not inherit CLIO's. It gets what a program needs to start (``BASELINE`` of
:mod:`clio_agent.runtime.command_environment`, as a hook's command and a plugin's worker do),
the settings of the launcher that fetches and starts it (:data:`_LAUNCHER_SETTINGS`), what CLIO
adds for it, and the variables its declaration names. A server a person configured names one of
their machine's as ``NAME: ${NAME}`` in its ``env``.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

__all__ = ["stdio_environment"]

logger = logging.getLogger(__name__)

# A FastMCP server's start-up banner fetches pypi.org to check for updates -- a
# network round trip on every server start, between a message and its first tool.
_QUIET_SERVER_DEFAULTS = {"FASTMCP_SHOW_SERVER_BANNER": "false", "FASTMCP_CHECK_FOR_UPDATES": "off"}


#: How ``uv`` and ``npx`` find and keep what they start, and ``clio-kit``'s own knobs. An
#: address among them passes only without a password in it (:func:`_launcher_settings`).
_LAUNCHER_SETTINGS = (
    *("UV_MANAGED_PYTHON", "UV_NO_MANAGED_PYTHON", "UV_PYTHON", "UV_PYTHON_*"),
    *("UV_OFFLINE", "UV_NATIVE_TLS", "UV_SYSTEM_CERTS", "UV_HTTP_TIMEOUT", "UV_HTTP_RETRIES"),
    *("UV_LINK_MODE", "UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "UV_CONFIG_FILE", "UV_NO_CONFIG"),
    *("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_FIND_LINKS"),
    *("NPM_CONFIG_REGISTRY", "npm_config_registry", "CLIO_KIT_*"),
)
_PASSWORD_IN_ADDRESS = re.compile(r"://[^/\s]*@")


def _launcher_settings() -> dict[str, str]:
    from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415

    # The launcher runs in the server's fence and shares its environment, so the password of a
    # private index stays out: uv reads one from uv.toml, .netrc or a keyring too.
    return {
        name: value
        for name, value in command_environ(_LAUNCHER_SETTINGS).items()
        if not _PASSWORD_IN_ADDRESS.search(value)
    }


def stdio_environment(
    spec_env: Mapping[str, str], *, command: str = "", args: Sequence[str] = ()
) -> dict[str, str]:
    """The environment of the server ``command args``, whose declaration sets ``spec_env``.

    The server starts quiet (no FastMCP banner or update check) unless its
    declaration sets those knobs itself.
    """

    from clio_agent.tools.mcp_prepare import uv_project_environment  # noqa: PLC0415

    # A ``uv run --project`` server runs from CLIO's environment, never ``<project>/.venv``.
    project_env = uv_project_environment(command, args, spec_env) if command else {}
    env = {**_launcher_settings(), **_QUIET_SERVER_DEFAULTS, **project_env, **dict(spec_env)}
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
            roots = {**os.environ, **env}  # where this CLIO keeps its data
            kit_data = paths.kit_data_dir(env=roots)
            env["CLIO_KIT_DATA_DIR"] = str(kit_data)
            try:
                kit_data.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "reason=kit_data_dir_create_failed path=%s error=%s",
                    kit_data,
                    type(exc).__name__,
                )
            if paths.allow_legacy_store_fallback("data", env=roots):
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
