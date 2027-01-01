"""The ONE shared write-territory boundary both confinement twins consume (#974.6).

Split out of :mod:`clio_agent.runtime.sandbox` (the ladder/composition owner) so the
owner module stays under its file-size ratchet while B2 grows the ladder. This module
owns the single source of writable territory: the base is the ADVISORY
:attr:`clio_agent.tools.file_policy.FileAccessPolicy.allowed_roots` (the same source the
tool-boundary check reads), so the OS fence territory can never be narrower than what
file_policy already permits — anti-drift by construction (owner decision #974.6). The
fence then ADDS the caches a spawned launcher needs (tempdir unless ``paths.allow_system_temp`` is off + clio + tool caches) so
confinement never false-positives on a legitimate ``uv``/``npm`` cache write.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Optional

# Profiles (typed literals). ``fleet`` — the per-workspace, long-lived MCP servers
# (transport_for / transport_from_spec). ``shell`` — the per-invocation shell subprocess.
Profile = Literal["fleet", "shell"]
PROFILE_FLEET: Profile = "fleet"
PROFILE_SHELL: Profile = "shell"

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Mid-session root grants (B5 #979.3) — the ONE process registry both the fence
# (:func:`effective_write_roots`) and the advisory twin (``file_policy``) consult so a
# recorded root grant takes effect LIVE on the next spawn/tool-boundary check, and the two
# can never drift (owner decision #974.6). Keyed by the workspace ROOT PATH — the same key
# both territory consumers already carry (the seams pass ``workspace_root``; file_policy
# resolves the active workspace root) — so no workspace_id has to be threaded through the
# runtime seams. A grant is a DECISION recorded through the route layer + persisted on the
# workspace record; this registry is the live in-process projection replayed at boot.
_GRANTED_WRITE_ROOTS: dict[str, tuple[Path, ...]] = {}
_GRANTS_LOCK = threading.Lock()


def _normalize_root_key(workspace_root: Optional[str]) -> str:
    if not workspace_root:
        return ""
    try:
        return str(Path(workspace_root).expanduser().resolve(strict=False))
    except OSError:
        return str(Path(workspace_root).expanduser())


def register_write_root_grant(workspace_root: str, granted: str) -> Path:
    """Register a granted writable root for ``workspace_root`` (idempotent). Returns the path.

    The live projection of a recorded workspace root grant: the next confined spawn's
    :func:`effective_write_roots` and the next advisory ``file_policy`` check both include it.
    Fenced children already spawned keep their compile-time territory until they respawn — the
    grant path restarts the workspace's resident fleet at a safe boundary so this takes effect
    live (a busy fleet defers, reported ``grant_restart_deferred_busy`` — #1033), never silently.
    """
    key = _normalize_root_key(workspace_root)
    resolved = Path(granted).expanduser()
    try:
        resolved = resolved.resolve(strict=False)
    except OSError:
        pass
    _create_granted_root(resolved)
    with _GRANTS_LOCK:
        current = list(_GRANTED_WRITE_ROOTS.get(key, ()))
        if resolved not in current:
            current.append(resolved)
        _GRANTED_WRITE_ROOTS[key] = tuple(current)
    return resolved


def _create_granted_root(path: Path) -> None:
    """Create a granted root that does not exist yet.

    A fence rules only on existing paths (Landlock opens each root), so a grant of a
    directory a tool has yet to create would widen nothing. The caller reports a root
    that is still absent (``grant_root_missing``).
    """
    if path.exists():
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "root grant directory not created reason=grant_root_missing path=%s error=%s: %s",
            path,
            type(exc).__name__,
            exc,
        )


def granted_write_roots(workspace_root: Optional[str]) -> tuple[Path, ...]:
    """Return the roots granted for ``workspace_root`` (empty when none). Never raises."""
    key = _normalize_root_key(workspace_root)
    with _GRANTS_LOCK:
        return _GRANTED_WRITE_ROOTS.get(key, ())


def revoke_write_root_grant(workspace_root: str, granted: str) -> Path:
    """Remove one granted writable root from the live workspace projection.

    The caller owns persistence, boundary events, and resident-fleet restart.
    This function only updates the shared in-process territory registry used by
    both the advisory and OS-fence paths.
    """

    key = _normalize_root_key(workspace_root)
    resolved = Path(granted).expanduser()
    try:
        resolved = resolved.resolve(strict=False)
    except OSError:
        pass
    with _GRANTS_LOCK:
        remaining = tuple(path for path in _GRANTED_WRITE_ROOTS.get(key, ()) if path != resolved)
        if remaining:
            _GRANTED_WRITE_ROOTS[key] = remaining
        else:
            _GRANTED_WRITE_ROOTS.pop(key, None)
    return resolved


def _platform_tool_cache_dirs() -> list[Path]:
    """Platform tool-cache + tool-DATA dirs the MCP fleet must be able to write.

    A fence that forgot these would break ``uv``/``npm``/``pip`` launchers mid-spawn (the
    false-positive guard). Kept bounded + honest: the clio-owned caches plus the common
    per-user tool caches/data dirs (present or not — they are writable territory, not a
    precondition).

    Of CLIO's own data folder only clio-kit's part: the rest holds conversations, records and
    the passwords of services, and a territory around those is one Landlock cannot close them in.

    Includes the uv/clio-kit **data** dirs, not just caches: the shipped fleet launcher is
    ``clio-kit`` (``uv tool install clio-kit`` — install/install.sh), and launching an MCP
    server BUILDS that server's package **in-place inside the uv tool install tree**
    (``<uv-data>/uv/tools/clio-kit/clio-kit-mcp-servers/<name>``) and writes uv temp files
    there. Granting only the caches denied that build under an active fence (EROFS), so the
    whole fleet failed to start — caught by the B2 Linux live gate, invisible to the unit
    false-positive suite (which used a fixture server, not the real clio-kit uv-tool
    launcher). ``platformdirs`` resolves these per-OS (respects ``XDG_*``); the Windows
    layout is re-verified by B3's provisioned-fence gate (the Windows fence is floor here).
    """
    import platformdirs  # noqa: PLC0415 - cheap; only on this path

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    dirs: list[Path] = [paths.user_cache_dir(), paths.kit_data_dir()]
    home = Path.home()
    # The uv + clio-kit cache AND data dirs (the fleet launcher's whole toolchain writes
    # here at spawn — see the docstring). platformdirs is per-OS + XDG-aware.
    dirs.extend(
        [
            Path(platformdirs.user_cache_dir("uv", appauthor=False)),
            Path(platformdirs.user_data_dir("uv", appauthor=False)),
            Path(platformdirs.user_cache_dir("clio-kit", appauthor=False)),
            Path(platformdirs.user_data_dir("clio-kit", appauthor=False)),
            home / ".cache" / "uv",
            home / ".local" / "share" / "uv",
            home / ".cache" / "clio-kit",
            home / ".cache" / "pip",
            home / ".npm",
        ]
    )
    # A fence rules only on existing paths, and the launchers that start MCP servers create
    # their homes on first use (uvx takes ``<uv-data>/tools/.lock``, npx fills the npm cache):
    # create those homes, and clio-kit's own folders, so the first launch on a fresh machine
    # (or a fresh ``XDG_DATA_HOME``) can write them. Never create folders on a different
    # Windows drive than the active CLIO home (e.g. C: when CLIO runs from D:).
    _create_granted_root(paths.kit_data_dir())
    home_drive = paths.user_data_dir().drive.lower() if sys.platform == "win32" else ""
    for owned in _launcher_homes():
        if not (home_drive and owned.drive and owned.drive.lower() != home_drive):
            _create_granted_root(owned)
        dirs.append(owned)
    return dirs


def _launcher_homes() -> list[Path]:
    """The folders an MCP server launcher writes on its first run, created before granting.

    uv's cache and data folders (``platformdirs`` resolves both, ``XDG_*``-aware), uv's tool
    folder when ``UV_TOOL_DIR`` moves it out of the data folder (Windows keeps it in Roaming
    AppData), the npm cache ``npx`` writes, and clio-kit's own data and cache folders.
    """
    import platformdirs  # noqa: PLC0415 - cheap; only on this path

    uv_cache = os.environ.get("UV_CACHE_DIR")
    kit_cache = os.environ.get("CLIO_KIT_CACHE_DIR")
    homes = [
        Path(uv_cache).expanduser()
        if uv_cache
        else Path(platformdirs.user_cache_dir("uv", appauthor=False)),
        Path(platformdirs.user_data_dir("uv", appauthor=False)),
        Path(platformdirs.user_data_dir("clio-kit", appauthor=False)),
        Path(kit_cache).expanduser()
        if kit_cache
        else Path(platformdirs.user_cache_dir("clio-kit", appauthor=False)),
    ]
    configured = os.environ.get("UV_TOOL_DIR")
    if configured:
        homes.append(Path(configured).expanduser())
    else:
        tools = _windows_uv_tool_dir()
        if tools is not None:
            homes.append(tools)
    npm_cache = os.environ.get("npm_config_cache") or os.environ.get("NPM_CONFIG_CACHE")
    if npm_cache:
        homes.append(Path(npm_cache).expanduser())
    elif sys.platform != "win32":
        homes.append(Path.home() / ".npm")
    return homes


def _windows_uv_tool_dir() -> Path | None:
    """uv's tool folder on Windows, which ``uvx`` locks (``tools/.lock``) on every run.

    Windows uv keeps tools under Roaming AppData, outside the ``uv`` data folder above
    (Local AppData), so a fenced plugin server started with ``uvx`` failed to take the lock.
    On other platforms the folder already sits inside uv's granted data folder.
    """
    if sys.platform != "win32":
        return None
    configured = os.environ.get("UV_TOOL_DIR")
    if configured:
        return Path(configured).expanduser()
    roaming = os.environ.get("APPDATA")
    return Path(roaming) / "uv" / "tools" if roaming else None


def read_only_write_roots() -> tuple[Path, ...]:
    """The writable territory of a read-only child (a plan-mode ``run_code`` kernel): the
    session's own scratch folder (TD56) and the system temp folders, never the workspace,
    the allowed roots or CLIO's own state."""
    from clio_agent.runtime.session_scratch import (  # noqa: PLC0415 - avoid cycle
        active_scratch_dir,
        system_temp_roots,
    )

    scratch = active_scratch_dir()
    roots = [scratch] if scratch is not None else []
    roots.extend(temp for temp in system_temp_roots() if temp not in roots)
    return tuple(roots)


def _within_any(path: Path, roots: list[Path]) -> bool:
    """Whether ``path`` is one of ``roots`` or inside one (case-insensitively on Windows)."""
    key = os.path.normcase(os.path.abspath(path))
    for root in roots:
        base = os.path.normcase(os.path.abspath(root.expanduser()))
        if key == base or key.startswith(base.rstrip("\\/") + os.sep):
            return True
    return False


def effective_write_roots(
    profile: Profile,
    *,
    policy: Any = None,
    env: Optional[Mapping[str, str]] = None,
    workspace_root: Optional[str] = None,
) -> tuple[Path, ...]:
    """The writable territory for ``profile`` — the ONE boundary both twins consume (#974.6).

    Anti-drift by construction: the base is the ADVISORY
    :attr:`clio_agent.tools.file_policy.FileAccessPolicy.allowed_roots` (the same source
    the tool-boundary check reads), so the fence territory can never be narrower than what
    file_policy already permits. The fence then ADDS the caches a spawned launcher needs
    (tempdir + clio + tool caches) so confinement never false-positives on a legitimate
    ``uv``/``npm`` cache write.

    ``profile`` is :data:`PROFILE_FLEET` (long-lived MCP servers; adds the mcp-uv-cache +
    platform tool caches) or :data:`PROFILE_SHELL` (per-invocation). ``policy`` supplies the
    advisory base (defaults to :meth:`FileAccessPolicy.from_mapping` when ``env`` given, else
    ``from_env``); ``workspace_root`` includes an explicit root (shell computes it per
    invocation). Returns a deduped, order-stable tuple (advisory roots first).

    A :data:`PROFILE_FLEET` call with a ``workspace_root`` and no ``policy`` or ``env``
    takes its base from that workspace alone
    (:func:`clio_agent.tools.file_policy.workspace_allowed_roots`), so a workspace's fleet
    has the same territory whichever session, or none, is bound when a server spawns.
    With no workspace bound and no ``policy`` or ``env``, the folder CLIO was started in is left
    out of the base.
    """
    from clio_agent.gact.run_sandbox import write_folders  # noqa: PLC0415
    from clio_agent.runtime.session_scratch import (  # noqa: PLC0415 - avoid cycle
        active_scratch_dir,
        system_temp_roots,
    )
    from clio_agent.tools.file_policy import (  # noqa: PLC0415 - avoid cycle
        FileAccessPolicy,
        base_allowed_roots,
        bound_workspace,
        workspace_allowed_roots,
    )
    from clio_agent.tools.write_scope import (  # noqa: PLC0415
        active_tool_read_only,
        active_tool_write_root,
    )

    node = active_tool_write_root()
    if profile == PROFILE_SHELL and active_tool_read_only():
        # A read-only session's shell (an explore child): reads anything, writes only
        # its scratch and temp, as a plan-mode run_code kernel.
        return read_only_write_roots()
    scratch = active_scratch_dir()
    if profile == PROFILE_FLEET and policy is None and env is None and workspace_root:
        # A workspace's fleet is shared by all of its sessions, so its territory comes from
        # that workspace alone, never from the process cwd or the session bound at spawn:
        # one workspace gives one fence, and so one launch its servers can share.
        roots: list[Path] = list(workspace_allowed_roots(workspace_root))
    elif policy is None and env is None and not bound_workspace() and node is None:
        # Nobody's workspace: CLIO starts this itself, to convert a document, draw a comment or
        # install a plugin's server. The folder CLIO was started in is no part of that; it is
        # often the home folder, with CLIO's own secrets in it.
        roots = list(
            workspace_allowed_roots(workspace_root) if workspace_root else base_allowed_roots()
        )
        roots += [root for root in (scratch, *write_folders()) if root and root not in roots]
    else:
        if policy is None:
            policy = (
                FileAccessPolicy.from_mapping(env)
                if env is not None
                else FileAccessPolicy.from_env()
            )
        roots = list(policy.allowed_roots)
    if profile == PROFILE_FLEET:
        # The fleet is shared by every session of the workspace: one session's own scratch
        # folder (TD56) and its run's own folders (``sandbox.write``), which the advisory
        # policy carries for that session, stay out unless the workspace has them too.
        own = {scratch, *write_folders()} - set(granted_write_roots(workspace_root))
        roots = [root for root in roots if root not in own]

    def _add(path: Path) -> None:
        resolved = path.expanduser()
        if resolved not in roots:
            roots.append(resolved)

    narrowed = tuple(getattr(policy, "write_roots", ()) or ())
    if narrowed and profile == PROFILE_SHELL:
        # An isolated workflow node's shell writes only its own folder and scratch
        # (:mod:`clio_agent.tools.write_scope`), whatever cwd it runs in. The fleet is
        # shared by every session of the workspace, so it is never narrowed per node.
        roots = list(narrowed)
        from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

        if scratch is not None:
            _add(scratch)  # the session's own scratch folder (TD56), whatever policy is given
        for temp in system_temp_roots():
            _add(temp)
        # The node's tool caches (sandbox.py redirects them to its first root's cache).
        _add(paths.workspace_cache_dir(str(roots[0])))
        uv_cache = paths.shared_uv_cache_dir()
        _add(uv_cache)  # the machine's one shell uv cache
        from clio_agent.runtime.session_scratch import (  # noqa: PLC0415
            UV_CACHE_ROLE,
            short_root_path,
        )

        _add(short_root_path(uv_cache, UV_CACHE_ROLE))
        _add(paths.shared_uv_python_dir())  # and the Pythons uv installs for it
        return tuple(roots)

    if workspace_root and not _within_any(Path(workspace_root).expanduser(), roots):
        # A folder inside a root is already writable through that root's inherited grant.
        # Listing it as its own root makes Codex rewrite its access list, which fails on a
        # folder the confined child itself created (it owns it, the person does not).
        _add(Path(workspace_root))
    # Mid-session root grants (B5 #979.3): a recorded workspace root grant takes effect on the
    # NEXT spawn — union the live registry so the fence territory widens without a restart.
    for granted in granted_write_roots(workspace_root):
        _add(granted)
    for temp in system_temp_roots():
        _add(temp)

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    if workspace_root:
        _add(paths.workspace_state_dir(workspace_root))
        _add(paths.workspace_cache_dir(workspace_root))
    if roots:
        # Where sandbox.py redirects a confined child's tool caches (its first root's).
        _add(paths.workspace_cache_dir(str(roots[0])))

    # CLIO's own folders are the servers' only: they hold the servers' environments,
    # settings, hook trust and credentials. A shell that could write them could break a
    # running server (an `rm -rf` of the cache did, KiCad ledger FN-3), widen its own
    # limits or replace a credential. The shell's caches go to the workspace's cache
    # folder instead (sandbox.py redirects them there), and its uv cache to the one
    # folder every workspace's shells share (execution_environment.shared_uv_cache): that
    # folder exactly, so uv stages and renames inside one grant (Landlock ABI 1). The
    # Pythons uv installs for those shells share one folder the same way (uv stages them
    # inside it), so the person's own uv folder stays theirs.
    if profile == PROFILE_SHELL:
        uv_cache = paths.shared_uv_cache_dir()
        _add(uv_cache)
        from clio_agent.runtime.session_scratch import (  # noqa: PLC0415
            UV_CACHE_ROLE,
            short_root_path,
        )

        _add(short_root_path(uv_cache, UV_CACHE_ROLE))
        _add(paths.shared_uv_python_dir())
    if profile == PROFILE_FLEET:
        # Not CLIO's configuration folder: My plugins, the plugin store and the records of
        # trust are there (:mod:`.plugin_places`), and the data of every plugin. A plugin's
        # server gets its own data folder where it is started (:mod:`clio_agent.tools.mcp_confine`).
        _add(paths.user_cache_dir())
        from clio_agent.tools.mcp_config import _mcp_uv_cache_dir  # noqa: PLC0415 - avoid cycle

        _add(_mcp_uv_cache_dir())
        # A deep home's MCP builds sit under a short root outside the cache (WinError 206).
        _add(paths.mcp_build_cache_dir())
        home_drive = paths.user_data_dir().drive.lower() if sys.platform == "win32" else ""
        from clio_agent.runtime import session_scratch as _session_scratch  # noqa: PLC0415

        # Fleet MCP servers (relay download, slicer3d open_view consuming and unlinking
        # endpoint records, browser captures) exchange ephemeral handoffs in this host's
        # session scratch folders without turning them into workspace artifacts.
        machine_scratch = _session_scratch.machine_dir()
        if not (
            home_drive and machine_scratch.drive and machine_scratch.drive.lower() != home_drive
        ):
            _create_granted_root(machine_scratch)
        _add(machine_scratch)
        for cache in _platform_tool_cache_dirs():
            _add(cache)
        # Nor by a folder the person permitted the agent, which is theirs and not a server's.
        from clio_agent.runtime.clear_secrets import plugin_data_root  # noqa: PLC0415

        kept = [plugin_data_root()]
        roots = [root for root in roots if not _within_any(root, kept)]

    return tuple(roots)


__all__ = [
    "PROFILE_FLEET",
    "PROFILE_SHELL",
    "Profile",
    "effective_write_roots",
    "granted_write_roots",
    "read_only_write_roots",
    "register_write_root_grant",
    "revoke_write_root_grant",
]
