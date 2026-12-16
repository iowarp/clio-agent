"""Child cache and container environment for a confined spawn (split from :mod:`sandbox`).

:func:`child_cache_env` points a fenced child's cache and temp variables into its own write
territory; :func:`mxc_container_env` and :func:`with_container_env` set the same variables
inside Codex's MXC container on Windows. :mod:`clio_agent.runtime.sandbox` re-exports
:data:`CHILD_CACHE_DIRNAME` and :data:`CHILD_CACHE_DIR_ENV_KEYS` for compatibility.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from clio_agent import paths
from clio_agent.runtime.fence_powershell import execution_policy_env
from clio_agent.runtime.sandbox_roots import PROFILE_FLEET, Profile

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import SandboxResult

logger = logging.getLogger(__name__)


#: Legacy workspace cache name still excluded from raw file serving.
CHILD_CACHE_DIRNAME = ".clio-child-cache"

#: The env keys whose value we point at the per-child cache dir under an active fence. General
#: (platformdirs/tempfile-based libs) PLUS the two fastmcp-specific vars: fastmcp writes
#: ``version_cache.json`` to ``settings.home`` via platformdirs' Windows API, which ``LOCALAPPDATA``
#: does NOT redirect — only ``FASTMCP_HOME`` does (proven live). ``FASTMCP_CHECK_FOR_UPDATES=off`` is
#: belt-and-suspenders (no update check → no cache write attempt at all). Set ONLY on an active
#: fence with write territory; NEVER on the floor (floor env_overlay stays byte-identical).
CHILD_CACHE_DIR_ENV_KEYS: tuple[str, ...] = (
    "LOCALAPPDATA",
    "APPDATA",
    "XDG_CACHE_HOME",
    "TEMP",
    "TMP",
    "FASTMCP_HOME",
)


def child_cache_env(
    write_roots: Sequence[Path] | Sequence[str],
    *,
    state: SandboxResult,
    profile: Profile,
) -> dict[str, str]:
    """Cache/temp env redirect for a confined child (active fence + write territory only).

    Points the child's profile-cache / temp env vars (:data:`CHILD_CACHE_DIR_ENV_KEYS`) at a
    workspace cache keyed by ``write_roots[0]``, plus ``FASTMCP_CHECK_FOR_UPDATES=off``.
    This adds no write grant. Without it a real python/fastmcp MCP server
    crashes ``PermissionError`` writing its profile cache under the read-only fence (proven live).

    Returns an empty overlay when there is no write territory. Dir creation is best-effort: an
    ``OSError`` is logged with a typed reason and the redirect is skipped (never breaks the spawn —
    the child may still crash, but loudly at its own layer, never silently swallowed here).
    """
    if not write_roots:
        return {}
    from clio_agent.runtime.sandbox import MECHANISM_LANDLOCK  # noqa: PLC0415

    # Landlock ABI 1 cannot grant REFER. Redirecting TMP/XDG_CACHE_HOME into one
    # synthetic child directory makes uv stage packages in one subdirectory and
    # atomically rename them into another; the kernel then rejects that legitimate
    # in-territory rename with EXDEV. This is the common Ubuntu 22.04 / HPC-kernel
    # case (including Ares). Fleet territory already grants /tmp, CLIO's cache,
    # and the uv/clio-kit platform cache directories, so keep their native paths
    # on ABI 1 and redirect only FastMCP's otherwise-uncovered home into CLIO's
    # granted cache. The write fence remains active; no new writable root is added.
    if (
        state.mechanism == MECHANISM_LANDLOCK
        and int(state.details.get("landlock_abi") or 0) < 2
        and profile == PROFILE_FLEET
    ):
        fastmcp_home = paths.user_cache_dir() / "fastmcp-child"
        try:
            fastmcp_home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "sandbox child-cache redirect skipped reason=child_cache_dir_create_failed "
                "dir=%s error=%s: %s",
                fastmcp_home,
                type(exc).__name__,
                exc,
            )
            return {"FASTMCP_CHECK_FOR_UPDATES": "off"}
        return {
            "FASTMCP_HOME": str(fastmcp_home),
            "FASTMCP_CHECK_FOR_UPDATES": "off",
        }
    cache_dir = paths.workspace_cache_dir(str(write_roots[0]))
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "sandbox child-cache redirect skipped reason=child_cache_dir_create_failed "
            "dir=%s error=%s: %s",
            cache_dir,
            type(exc).__name__,
            exc,
        )
        return {}
    target = str(cache_dir)
    redirected = CHILD_CACHE_DIR_ENV_KEYS
    if is_mxc(state):
        # MXC creates its own package profile and private TEMP. Repointing
        # LOCALAPPDATA before that bootstrap leaves Packages/.../AC/Temp absent,
        # breaking nested uv workers with Windows errors 3 and 267. They are set
        # inside the container instead (mxc_container_env).
        redirected = tuple(
            key for key in redirected if key not in {"LOCALAPPDATA", "APPDATA", "TEMP", "TMP"}
        )
    overlay: dict[str, str] = dict.fromkeys(redirected, target)
    overlay["FASTMCP_CHECK_FOR_UPDATES"] = "off"
    # A deep cache dir leaves no room for a unix socket under TEMP/TMP (ssh ControlMaster,
    # munge, multiprocessing); a short /tmp alias leads to the same folder.
    from clio_agent.runtime.session_scratch import socket_safe_temp  # noqa: PLC0415

    overlay.update(socket_safe_temp(overlay))
    # LibreOffice keeps its user profile under ~/.config (XDG_CONFIG_HOME alone is not
    # enough), which the fence makes read-only: a confined `soffice --convert-to` then
    # aborts with an uncaught DeploymentException. Its UserInstallation bootstrap
    # variable, read from the environment, puts the profile in this cache directory.
    overlay["UserInstallation"] = (cache_dir / "libreoffice").as_uri()
    return overlay


#: The variables Codex's MXC container replaces with its per-launch ``AC`` profile, which the
#: fence does not grant and which is discarded on the next launch. ``APPDATA`` is not among
#: them: MXC keeps the real roaming folder (uv's tools, Pythons and credentials, npm, pip and
#: gh settings), which a confined child reads but does not write, as ``~/.config`` elsewhere.
MXC_CONTAINER_ENV_KEYS: tuple[str, ...] = ("LOCALAPPDATA", "TEMP", "TMP")
_CONTAINER_ENV_SHIM = Path(__file__).with_name("fence_container_env.py")


def is_mxc(state: SandboxResult) -> bool:
    """Whether Codex runs the child in a Windows MXC container."""
    from clio_agent.runtime.sandbox import MECHANISM_CODEX  # noqa: PLC0415

    return (
        state.mechanism == MECHANISM_CODEX
        and state.details.get("codex", {}).get("implementation") == "mxc"
    )


def mxc_container_env(
    write_roots: Sequence[Path] | Sequence[str],
    *,
    state: SandboxResult,
    chosen: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """``LOCALAPPDATA``/``TEMP``/``TMP`` and the person's PowerShell policy
    (:mod:`fence_powershell`) for inside the MXC container, else empty.

    They point at the child's cache folder (``paths.workspace_cache_dir`` of its first root):
    granted, under ``CLIO_AGENT_HOME`` and the same on every launch. ``chosen`` carries values
    the caller picked in granted territory (the shell's session scratch ``TEMP``), which win.
    Empty when the cache folder is not in the child's write territory (MXC's profile stays).
    """

    if not write_roots or not is_mxc(state):
        return {}
    cache_dir = paths.workspace_cache_dir(str(write_roots[0]))

    def _key(path: Path | str) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    target = _key(cache_dir)
    granted = any(
        target == root or target.startswith(root.rstrip("\\/") + os.sep)
        for root in (_key(item) for item in write_roots)
    )
    if not granted:
        logger.warning(
            "sandbox container env skipped reason=cache_dir_not_granted dir=%s", cache_dir
        )
        return {}
    temp = cache_dir / "Temp"
    try:
        temp.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "sandbox container env skipped reason=child_cache_dir_create_failed "
            "dir=%s error=%s: %s",
            temp,
            type(exc).__name__,
            exc,
        )
        return {}
    environment = {"LOCALAPPDATA": str(cache_dir), "TEMP": str(temp), "TMP": str(temp)}
    environment.update(
        {key: value for key, value in (chosen or {}).items() if key in MXC_CONTAINER_ENV_KEYS}
    )
    return environment | execution_policy_env()


def with_container_env(
    command: str, args: Sequence[str], environment: Mapping[str, str]
) -> tuple[str, list[str]]:
    """``(command, args)`` run through :mod:`fence_container_env` with ``environment`` set.

    The child gets the command line ``subprocess`` would give it unfenced.
    """

    line = subprocess.list2cmdline([command, *args])
    return sys.executable, [
        "-I",
        "-S",
        "-B",
        str(_CONTAINER_ENV_SHIM),
        json.dumps(dict(environment), separators=(",", ":")),
        line,
    ]


__all__ = [
    "CHILD_CACHE_DIRNAME",
    "CHILD_CACHE_DIR_ENV_KEYS",
    "MXC_CONTAINER_ENV_KEYS",
    "child_cache_env",
    "is_mxc",
    "mxc_container_env",
    "with_container_env",
]
