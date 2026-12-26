"""Agent filesystem roots: clio.filesystem/v1, contract 1.1.

Resolution is read-only. Role overrides outrank CLIO_AGENT_HOME and native
roots. CLIO_USER_DIR retains its old layout for one compatibility release.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Literal

logger = logging.getLogger(__name__)
Role = Literal["config", "data", "state", "cache", "runtime"]
Platform = Literal["linux", "macos", "windows"]
_APP = "clio-agent"
_EXPLICIT_HOME_ENV_KEYS = ("CLIO_AGENT_HOME", "CLIO_USER_DIR")


def has_explicit_root(role: Role | None = None, *, env: Mapping[str, str] | None = None) -> bool:
    """Whether an explicit CLIO home or role directory override is configured."""
    source = os.environ if env is None else env
    keys = (
        (*_EXPLICIT_HOME_ENV_KEYS, f"CLIO_AGENT_{role.upper()}_DIR")
        if role is not None
        else _EXPLICIT_HOME_ENV_KEYS
    )
    return any(source.get(key, "").strip() for key in keys)


def allow_legacy_store_fallback(role: Role, *, env: Mapping[str, str] | None = None) -> bool:
    """Whether transitional legacy stores (pre-XDG or cwd ``.clio/agent``) may shadow ``role``.

    Preserves the legacy fallback only when no explicit home or role override was configured.
    """
    return not has_explicit_root(role, env=env)


def allow_legacy_host_state(env: Mapping[str, str] | None = None) -> bool:
    """Whether legacy ``~/.clio/hosts/<host>`` supervision records may be adopted."""
    source = os.environ if env is None else env
    if source.get("CLIO_HOST_STATE_DIR", "").strip():
        return False
    if source.get("CLIO_RUNTIME_STATE_DIR", "").strip():
        return False
    return allow_legacy_store_fallback("state", env=source)


class HomeDirectoryUnavailable(RuntimeError):
    """Native roots cannot be resolved and no explicit role root was configured."""


def _plain_windows_path(raw: str) -> str:
    """Drop the ``\\\\?\\`` verbatim prefix a Windows caller may pass.

    Desktop derives its data root from Tauri's verbatim resource directory. The
    same folder spelled two ways reads as two homes (a relocation on every start),
    and the clio-core client crashes with an access violation on the verbatim form.
    """
    if raw.startswith(("\\\\?\\UNC\\", "//?/UNC/")):
        return "\\\\" + raw[8:]
    if raw.startswith(("\\\\?\\", "//?/")) and raw[5:6] == ":":
        return raw[4:]
    return raw


def resolve_root(
    role: Role, *, home: str | PurePath, env: Mapping[str, str], platform: Platform
) -> PurePath | None:
    """Resolve without filesystem access; absent runtime means private temp.

    This pure entry point supports cross-platform contract checks. Runtime has
    no HOME fallback: its caller must allocate a private instance directory.
    """
    pure = PureWindowsPath if platform == "windows" else PurePosixPath
    base = pure(home)

    def override(name: str) -> PurePath | None:
        raw = env.get(name, "").strip()
        if not raw:
            return None
        path = pure(_plain_windows_path(raw) if platform == "windows" else raw)
        if not path.is_absolute():
            raise ValueError(f"{name} must be an absolute path")
        return path

    direct = override(f"CLIO_AGENT_{role.upper()}_DIR")
    if direct is not None:
        return direct
    if role != "runtime":
        relocated = override("CLIO_AGENT_HOME")
        if relocated is not None:
            return relocated / role
        legacy = override("CLIO_USER_DIR")
        if legacy is not None:
            warnings.warn(
                "CLIO_USER_DIR is deprecated; migrate to CLIO_AGENT_HOME",
                FutureWarning,
                stacklevel=2,
            )
            return legacy if role == "config" else legacy / role
    if platform == "windows":
        if role == "runtime":
            return None
        name = "APPDATA" if role == "config" else "LOCALAPPDATA"
        fallback = base / "AppData" / ("Roaming" if role == "config" else "Local")
        return (override(name) or fallback) / _APP / role
    if platform == "macos":
        if role == "runtime":
            return None
        if role == "cache":
            return base / "Library" / "Caches" / _APP
        return base / "Library" / "Application Support" / _APP / role
    defaults = {
        "config": base / ".config",
        "data": base / ".local" / "share",
        "state": base / ".local" / "state",
        "cache": base / ".cache",
        "runtime": None,
    }
    name = "XDG_RUNTIME_DIR" if role == "runtime" else f"XDG_{role.upper()}_HOME"
    raw = env.get(name)
    selected = defaults[role]
    if raw is not None:
        if raw and pure(raw).is_absolute():
            selected = pure(raw)
        else:
            logger.warning("%s is empty or relative; using the native fallback", name)
    return selected / _APP if selected is not None else None


def _platform() -> Platform:
    return (
        "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
    )


def _root(
    role: Role,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    legacy: bool = True,
) -> Path:
    if home is None and env is None:  # the process's own folders: once per access decision
        from clio_agent.runtime.check_scope import once  # noqa: PLC0415 - leaf import

        return once(("paths.root", role, legacy), lambda: _resolved_root(role, None, None, legacy))
    return _resolved_root(role, home, env, legacy)


def _resolved_root(
    role: Role, home: Path | None, env: Mapping[str, str] | None, legacy: bool
) -> Path:
    source = os.environ if env is None else env
    override_names = (f"CLIO_AGENT_{role.upper()}_DIR", "CLIO_AGENT_HOME", "CLIO_USER_DIR")
    explicit = next((source[name] for name in override_names if source.get(name, "").strip()), "")
    # A fully relocated process need not have a resolvable OS home (service users).
    try:
        base_home = home if home is not None else Path(explicit) if explicit else Path.home()
    except RuntimeError as exc:
        raise HomeDirectoryUnavailable("Configure CLIO_AGENT_HOME for this service user") from exc
    root = resolve_root(role, home=base_home, env=source, platform=_platform())
    if root is None:
        raise ValueError("runtime requires a private instance directory")
    result = Path(root)
    if legacy and allow_legacy_store_fallback(role, env=source):
        # Continue an existing user store until the explicit migration retires it.
        # In particular Windows/macOS previously used the XDG spelling too.
        legacy_config = Path(source.get("XDG_CONFIG_HOME") or base_home / ".config")
        if not legacy_config.is_absolute():
            legacy_config = base_home / ".config"
        legacy_base = legacy_config / _APP
        legacy_path = legacy_base if role == "config" else legacy_base / role
        if legacy_path != result and legacy_path.is_dir() and not result.exists():
            logger.warning(
                "Using legacy Agent %s at %s; run migrate-paths to relocate it", role, legacy_path
            )
            return legacy_path
    return result


def canonical_root(role: Role) -> Path:
    """Return the configured root without the transitional existing-store fallback."""
    return _root(role, legacy=False)


def user_config_dir() -> Path:
    """Return the user-authored configuration root."""
    return _root("config")


def user_config_dir_for(home: Path, env: Mapping[str, str]) -> Path:
    """Resolve config using injected inputs and the same rules as production."""
    return _root("config", home=home, env=env)


def vault_path() -> Path:
    """Locate the home token vault without changing its permissions."""
    return user_config_dir() / "vault"


def site_vault_path() -> Path:
    """Locate the local site token vault without changing its permissions."""
    return user_config_dir() / "site-vault"


def _private_store_dir(target: Path, failure_reason: str) -> Path:
    """Harden an existing Windows store on access, never during policy discovery."""
    if os.name == "nt" and target.is_dir():
        from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

        try:
            restrict_to_current_user(target)
        except OSError as exc:
            logger.warning("reason=%s path=%s error=%s", failure_reason, target, exc)
    return target


def vault_dir() -> Path:
    """Return the home CLIO token vault directory for access."""
    return _private_store_dir(vault_path(), "vault_dir_acl_failed")


def site_vault_dir() -> Path:
    """Return the local site token vault directory for access."""
    return _private_store_dir(site_vault_path(), "site_vault_dir_acl_failed")


def active_vault_dir() -> Path:
    """Return ``CLIO_VAULT_DIR`` when set, else the home :func:`vault_dir`."""
    env_val = os.environ.get("CLIO_VAULT_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return vault_dir()


def secret_store_path() -> Path:
    """Locate the secret store without changing its permissions.

    ``CLIO_HOME_VAULT_DIR`` puts it elsewhere, for a home that uses another home's vault
    (:func:`clio_agent.vault.default_home_vault_dir` is the standalone twin).
    """
    shared = None
    if os.environ.get("CLIO_HOME_VAULT_DIR", "").strip():
        from clio_agent.vault.paths_internal import home_vault_override  # noqa: PLC0415

        shared = home_vault_override()
    return shared or user_config_dir() / "storage-auth"


def secret_store_dir() -> Path:
    """Return the folder for stored sign-in tokens and API keys (``storage-auth``) for access."""
    return _private_store_dir(secret_store_path(), "secret_dir_acl_failed")


def secret_file(name: str) -> Path:
    """Return the secret file ``name`` in :func:`secret_store_dir`, moving it there in place
    from the config root, where releases before the read rules kept it."""
    target = secret_store_dir() / name
    legacy = secret_store_dir().parent / name
    if not target.exists() and legacy.is_file():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                target.parent.chmod(0o700)
            else:
                from clio_agent.vault.store.windows_acl import (  # noqa: PLC0415
                    restrict_to_current_user,
                )

                restrict_to_current_user(target.parent)
            os.replace(legacy, target)
        except OSError as exc:
            # Another process moved it first, or the folder is unwritable. Keep using the
            # legacy file rather than reading a missing one, and say why.
            if not target.exists() and legacy.is_file():
                logger.warning(
                    "reason=secret_file_not_moved name=%s error=%s", name, type(exc).__name__
                )
                return legacy
    if os.name == "nt" and target.is_file():
        from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

        try:
            restrict_to_current_user(target)
        except OSError as exc:
            logger.warning("reason=secret_file_acl_failed path=%s error=%s", target, exc)
    return target


def user_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the durable Agent data root."""
    return _root("data", env=env)


def kit_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the private durable clio-kit data root inside the Agent data directory."""
    return user_data_dir(env=env) / "clio-kit"


def user_state_dir() -> Path:
    """Return the generated Agent state root."""
    return _root("state")


def _dir_writable(path: Path) -> bool:
    """Return True if ``path`` exists or can be created and written to."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-probe-{os.getpid()}"
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def host_state_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return host-wide Agent coordination state, shared by managed installs.

    CLIO_AGENT_HOME/CLIO_USER_DIR isolate an instance's content, not the one
    Core daemon's fixed RPC endpoint. CLIO_RUNTIME_STATE_DIR remains the explicit
    complete isolation override at the runtime owner, and CLIO_HOST_STATE_DIR
    overrides this shared root directly.

    On Windows, when CLIO_AGENT_HOME/CLIO_USER_DIR lives on a different drive
    than the default profile state dir (e.g. an install on ``D:`` while
    ``LOCALAPPDATA`` is on ``C:``), keep the coordination state inside that
    CLIO home (``<home>\\state``) rather than writing to ``C:`` or the drive
    root (``<drive>\\.clio-agent``).
    """
    raw = os.environ if env is None else env
    explicit = raw.get("CLIO_HOST_STATE_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    source = dict(raw)
    home_override = (
        source.pop("CLIO_AGENT_HOME", "").strip()
        or source.pop("CLIO_USER_DIR", "").strip()
        or source.get("CLIO_AGENT_STATE_DIR", "").strip()
        or source.get("CLIO_AGENT_DATA_DIR", "").strip()
    )
    default = _root("state", env=source, legacy=False)
    if _platform() == "windows" and home_override:
        home_path = Path(home_override).expanduser()
        home_drive = home_path.drive
        if home_drive and home_drive.lower() != default.drive.lower():
            return home_path / "state"
    return default


def user_cache_dir() -> Path:
    """Return the disposable Agent cache root."""
    return _root("cache")


def runtime_prewarm_marker_path() -> Path:
    """Return the marker shared by the installer and server for this runtime revision."""
    prefix = os.path.normcase(os.path.realpath(sys.prefix))
    try:
        st = (Path(prefix).parent / "runtime.json").stat()
    except OSError:
        stamp = ""
    else:
        stamp = f":{st.st_mtime_ns}:{st.st_size}"
    digest = hashlib.sha256(f"{prefix}{stamp}".encode("utf-8")).hexdigest()[:16]
    return user_cache_dir() / f"prewarm-{digest}.done"


#: Longest cache root MCP environment builds may sit under on Windows. With short
#: ``mcp\<12-hex>`` and ``uv`` cache folders, deepest package files sit ~130 characters
#: below the cache root; longer roots redirect to ``%LOCALAPPDATA%\clio-m\<hash>`` so
#: builds stay under MAX_PATH (WinError 206) on hosts without long-path support.
WINDOWS_MCP_BUILD_ROOT_MAX = 95
_WINDOWS_MCP_BUILD_DIR = "clio-m"
#: Longest ``<config>\plugins`` kept in place on Windows: the deepest file of the shipped
#: marketplace sits about 140 characters below the store root (snapshot + digest + repo).
WINDOWS_PLUGIN_STORE_ROOT_MAX = 80
_WINDOWS_PLUGIN_STORE_DIR = "clio-p"
_WINDOWS_UV_CACHE_DIR = "clio-u"
#: The ``%LOCALAPPDATA%`` folders holding short roots, each ``<tag>\\<hash>\\owner.txt``.
WINDOWS_SHORT_ROOT_TAGS = ("clio-m", "clio-p", "clio-s", "clio-u")


def _windows_drive(path: Path) -> str:
    """Return normalized Windows drive like ``'D:'`` (stripping verbatim ``\\\\?\\``), or ``''``."""
    from pathlib import PureWindowsPath  # noqa: PLC0415

    drive = path.drive or PureWindowsPath(str(path)).drive
    for prefix in ("\\\\?\\", "\\??\\"):
        if drive.startswith(prefix):
            drive = drive[len(prefix) :]
    return drive if len(drive) == 2 and drive[1] == ":" else ""


def _windows_local_base(env: Mapping[str, str] | None) -> Path:
    source = os.environ if env is None else env
    local = source.get("LOCALAPPDATA", "").strip()
    return Path(local) if local else Path.home() / "AppData" / "Local"


def _windows_short_path(long_root: Path, tag: str, env: Mapping[str, str] | None) -> Path:
    """Short folder per long root, staying on ``long_root``'s drive when it differs from LOCALAPPDATA."""
    base = _windows_local_base(env)
    target_drive = _windows_drive(long_root)
    base_drive = _windows_drive(base)
    if target_drive and target_drive.lower() != base_drive.lower():
        base = Path(f"{target_drive}\\") / ".clio-s"
    digest = hashlib.sha256(os.path.normcase(str(long_root)).encode("utf-8")).hexdigest()[:10]
    return base / tag / digest


def _windows_short_root(
    long_root: Path, tag: str, env: Mapping[str, str] | None = None, *, provision: bool
) -> Path | None:
    """The short folder standing in for ``long_root``, or ``None`` when it is not shorter.

    Only provision the folder and its ``owner.txt`` on use, not for read-rule discovery.
    """
    short = _windows_short_path(long_root, tag, env)
    if len(str(short)) >= len(str(long_root)):
        return None
    if not provision:
        return short
    owner = short / "owner.txt"
    if not owner.is_file():
        try:
            short.mkdir(parents=True, exist_ok=True)
            owner.write_text(f"{long_root}\n", encoding="utf-8")
            logger.info("windows_short_root long=%s short=%s", long_root, short)
        except OSError as exc:  # its users create the folder themselves
            logger.debug("short root owner record not written at %s: %r", owner, exc)
    return short


def mcp_build_cache_dir(env: Mapping[str, str] | None = None, *, provision: bool = True) -> Path:
    """Return the root MCP server environments are built under (uv caches, venvs).

    This is :func:`user_cache_dir` except on Windows when that root is longer than
    :data:`WINDOWS_MCP_BUILD_ROOT_MAX`: then a short root keyed by the cache root,
    ``%LOCALAPPDATA%\\clio-m\\<hash>``, keeps each instance's builds separate and
    within MAX_PATH. An ``owner.txt`` inside it names the cache root it serves.
    """
    cache = _root("cache", env=env) if env is not None else user_cache_dir()
    if _platform() != "windows" or len(str(cache)) <= WINDOWS_MCP_BUILD_ROOT_MAX:
        return cache
    return _windows_short_root(cache, _WINDOWS_MCP_BUILD_DIR, env, provision=provision) or cache


def plugin_store_dir(env: Mapping[str, str] | None = None, *, provision: bool = True) -> Path:
    """Return the default plugin store, ``<config>/plugins``, kept within MAX_PATH on Windows.

    On Windows a ``<config>\\plugins`` longer than :data:`WINDOWS_PLUGIN_STORE_ROOT_MAX`
    cannot hold a marketplace checkout (WinError 206), so a new store goes to
    a short root on the config drive. A store already at ``<config>\\plugins`` stays
    there. Preserve an older off-drive short store before starting a fresh one.
    """
    store = (_root("config", env=env) if env is not None else user_config_dir()) / "plugins"
    if _platform() != "windows" or len(str(store)) <= WINDOWS_PLUGIN_STORE_ROOT_MAX:
        return store
    short = _windows_short_path(store, _WINDOWS_PLUGIN_STORE_DIR, env)
    if not (short / "state.json").is_file():
        if (store / "state.json").is_file():
            return store
        previous = _windows_local_base(env) / _WINDOWS_PLUGIN_STORE_DIR / short.name
        if provision and previous != short and (previous / "state.json").is_file():
            from clio_agent.plugins.store_relocation import adopt_short_store  # noqa: PLC0415

            adopt_short_store(previous, short, store)
    return _windows_short_root(store, _WINDOWS_PLUGIN_STORE_DIR, env, provision=provision) or store


#: Longest data root that keeps local managed services (``services\<host>\<name>``) in place
#: on Windows: a SearXNG install's deepest file sits about 175 characters below it.
WINDOWS_SERVICE_DATA_ROOT_MAX = 72
_WINDOWS_SERVICE_DATA_DIR = "clio-s"


def service_data_root(env: Mapping[str, str] | None = None, *, provision: bool = True) -> Path:
    """Return the root this machine's managed services install under (``services\\...``).

    This is :func:`user_data_dir` except on Windows when that root is longer than
    :data:`WINDOWS_SERVICE_DATA_ROOT_MAX` (their environments pass MAX_PATH there): a
    first install then goes to ``%LOCALAPPDATA%\\clio-s\\<hash>``, whose ``owner.txt``
    names the data root. Services already installed under the data root stay there.
    """
    data = _root("data", env=env) if env is not None else user_data_dir()
    if _platform() != "windows" or len(str(data)) <= WINDOWS_SERVICE_DATA_ROOT_MAX:
        return data
    short = _windows_short_path(data, _WINDOWS_SERVICE_DATA_DIR, env)
    if not (short / "services").is_dir() and (data / "services").is_dir():
        return data
    return _windows_short_root(data, _WINDOWS_SERVICE_DATA_DIR, env, provision=provision) or data


def server_state_dir() -> Path:
    """Return persistent server state, never a directory inside the install."""
    return user_state_dir() / "server"


def mcp_logs_dir() -> Path:
    """Return the per-home directory holding MCP server stderr logs."""
    return user_state_dir() / "logs" / "mcp"


def arc_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Keep an existing working-directory ARC active until explicit migration.

    An explicit home or data-root override isolates the instance from any
    unrelated working-directory ``.clio/agent/arc`` store.
    """
    if allow_legacy_store_fallback("data", env=env):
        legacy = Path.cwd() / ".clio" / "agent" / "arc"
        if legacy.is_dir():
            logger.warning("Using legacy ARC at %s; migrate-paths relocates this store", legacy)
            return legacy
    return user_data_dir(env=env) / "arc"


def workspace_key(root: str | Path) -> str:
    """Return a stable identity shared by writers that know the workspace path."""
    normalized = os.path.normcase(str(Path(root).expanduser().resolve()))
    return hashlib.sha256(normalized.encode()).hexdigest()[:24]


def workspace_state_dir(root: str | Path) -> Path:
    """Return generated workspace storage without creating project directories."""
    return user_state_dir() / "workspaces" / workspace_key(root)


def workspace_cache_dir(root: str | Path) -> Path:
    """Return the workspace's disposable sandbox cache."""
    return user_cache_dir() / "sandbox" / workspace_key(root)


def shared_uv_cache_dir(*, provision: bool = True) -> Path:
    """Return the one uv cache every workspace's shells share.

    A sibling of the per-workspace ``sandbox`` caches, never the cache root itself: a
    shell's write fence grants this folder alone, so CLIO's own caches stay out of reach.
    On Windows a ``<cache>\\uv-shared`` deeper than :data:`WINDOWS_MCP_BUILD_ROOT_MAX` is
    ``%LOCALAPPDATA%\\clio-u\\<hash>`` instead: its packages' DLLs load by real path, so a
    link cannot shorten it. ``owner.txt`` there names the home's folder, and the home's
    cleanup (``runtime.short_root_sweep``) removes it once that home is gone.
    """
    shared = user_cache_dir() / "uv-shared"
    if _platform() != "windows" or len(str(shared)) <= WINDOWS_MCP_BUILD_ROOT_MAX:
        return shared
    return _windows_short_root(shared, _WINDOWS_UV_CACHE_DIR, provision=provision) or shared


def shared_uv_python_dir() -> Path:
    """Return the folder holding the Pythons uv installs for every workspace's shells.

    A sibling of :func:`shared_uv_cache_dir`, granted to the shell fence by itself, so a
    Python one session installs serves every later one and the person's own uv folder
    stays theirs.
    """
    return user_cache_dir() / "uv-python"


def workspace_shared_dir(root: str | Path) -> Path:
    """Return the explicit, authored project configuration location."""
    return Path(root) / ".clio-agent" / "shared"


def workspace_config_path(root: str | Path, name: str) -> Path:
    """Read authored configuration from the new location, then the legacy one.

    Writers must use workspace_shared_dir. The fallback is read-only and lasts
    until an explicit migration; an upgrade must not hide existing settings.
    """
    current = workspace_shared_dir(root) / name
    legacy = Path(root) / ".clio" / name
    if not current.exists() and legacy.exists():
        logger.warning(
            "Legacy workspace configuration at %s; migrate to .clio-agent/shared", legacy
        )
        return legacy
    return current


def initialize_workspace(root: Path) -> Path:
    """Explicitly initialize a project, installing self-ignore before any payload."""
    if not root.is_dir():
        raise ValueError("workspace must already exist")
    project = root / ".clio-agent"
    local = project / "local"
    if project.is_symlink() or local.is_symlink():
        raise ValueError("workspace initialization refuses symlinks")
    local.mkdir(parents=True, exist_ok=True)
    marker = local / ".gitignore"
    try:
        with marker.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write("*\n")
    except FileExistsError:
        if marker.is_symlink() or marker.read_text(encoding="utf-8") != "*\n":
            raise ValueError(
                "existing local/.gitignore must contain exactly '*' and a newline"
            ) from None
    (project / "shared").mkdir(exist_ok=True)
    return project


def workspace_clio(cwd: str | Path | None = None) -> Path:
    """Compatibility helper for generated state; no project-root writes."""
    return workspace_state_dir(cwd) if cwd is not None else server_state_dir()


def workspace_agent_dir(cwd: str | Path | None = None) -> Path:
    """Return workspace state or, without a workspace, server state."""
    return workspace_clio(cwd)


def workspace_core_dir(cwd: str | Path | None = None) -> Path:
    """Return the authored workspace CTE configuration lookup location."""
    return workspace_config_path(cwd if cwd is not None else Path.cwd(), "core")
