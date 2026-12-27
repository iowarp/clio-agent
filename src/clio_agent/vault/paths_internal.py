"""Stdlib-only path resolution and crash-safe atomic file I/O for the token vault.

Mirrors ``clio_agent.paths`` and ``clio_agent.platform_paths`` without importing
any module outside ``clio_agent.vault``, so ``python -m clio_agent.vault`` stays
strictly standalone on remote sites.
"""

from __future__ import annotations

import logging
import os
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Literal

logger = logging.getLogger(__name__)

__all__ = [
    "Platform",
    "ReplaceBlockedError",
    "atomic_replace",
    "atomic_write_text",
    "default_home_vault_dir",
    "default_site_vault_dir",
    "default_user_config_dir",
    "home_vault_override",
    "local_site_vault_dir",
    "short_stage_name",
    "win_extended_path",
]

Platform = Literal["linux", "macos", "windows"]
_APP = "clio-agent"
_EXTENDED_PREFIX = "\\\\?\\"
_UNC_PREFIX = "\\\\?\\UNC\\"
_RETRYABLE_WINERRORS = (5, 32)
_MAX_RETRY_DELAY_S = 0.5


class ReplaceBlockedError(PermissionError):
    """A staged temp-file replace kept failing because another process held the target open."""

    reason = "replace_blocked_by_open_handle"

    def __init__(self, target: str, attempts: int, cause: OSError) -> None:
        super().__init__(
            f"{self.reason}: {target} stayed open in another process for {attempts} attempts "
            f"({cause}); it still holds its previous contents"
        )
        self.target = target


def _plain_windows_path(raw: str) -> str:
    """Drop the ``\\\\?\\`` verbatim prefix a Windows caller may pass."""
    if raw.startswith(("\\\\?\\UNC\\", "//?/UNC/")):
        return "\\\\" + raw[8:]
    if raw.startswith(("\\\\?\\", "//?/")) and raw[5:6] == ":":
        return raw[4:]
    return raw


def win_extended_path(path: str | Path) -> str:
    """Return the win32 extended-length form of ``path`` for an OS-level syscall."""
    text = str(path)
    if sys.platform != "win32":
        return text
    if text.startswith(_EXTENDED_PREFIX):
        return text
    normalized = text.replace("/", "\\")
    if normalized.startswith("\\\\"):
        return _UNC_PREFIX + normalized[2:]
    if len(normalized) >= 3 and normalized[0].isalpha() and normalized[1:3] == ":\\":
        return _EXTENDED_PREFIX + normalized
    return text


def short_stage_name(*, prefix: str = "part", suffix: str = ".tmp") -> str:
    """Return a short same-directory staging filename for an atomic write."""
    return f".{prefix}-{uuid.uuid4().hex[:8]}{suffix}"


def _is_retryable_replace_error(exc: OSError) -> bool:
    if sys.platform != "win32" or not isinstance(exc, PermissionError):
        return False
    winerror = getattr(exc, "winerror", None)
    return winerror in _RETRYABLE_WINERRORS


def atomic_replace(
    source: str | Path,
    target: str | Path,
    *,
    retries: int = 14,
    initial_delay_s: float = 0.02,
) -> None:
    """``os.replace(source, target)`` with retry on transient Windows sharing races."""
    source_text = win_extended_path(source)
    target_text = win_extended_path(target)
    delay = initial_delay_s
    last_exc: OSError | None = None
    for attempt in range(max(1, retries)):
        try:
            os.replace(source_text, target_text)
            return
        except OSError as exc:
            last_exc = exc
            if not _is_retryable_replace_error(exc):
                raise
            if attempt == retries - 1:
                logger.warning(
                    "atomic replace: reason=%s target=%s attempts=%d: %s",
                    ReplaceBlockedError.reason,
                    target,
                    retries,
                    exc,
                )
                raise ReplaceBlockedError(str(target), retries, exc) from exc
            time.sleep(delay)
            delay = min(delay * 2, _MAX_RETRY_DELAY_S)
    if last_exc is not None:  # pragma: no cover
        raise last_exc


def atomic_write_text(
    path: str | Path,
    text: str,
    *,
    encoding: str = "utf-8",
    file_mode: int | None = None,
) -> None:
    """Write ``text`` to ``path`` crash-safely via same-directory staging, fsync, and replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.parent / short_stage_name(prefix=target.name[:24] or "part")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(win_extended_path(staged), flags, 0o666 if file_mode is None else file_mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode(encoding))
            stream.flush()
            os.fsync(stream.fileno())
        atomic_replace(staged, target)
    except BaseException:
        try:
            os.unlink(win_extended_path(staged))
        except FileNotFoundError:
            pass
        raise


def _current_platform() -> Platform:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _resolve_config_pure(
    *, home: str | PurePath, env: Mapping[str, str], platform: Platform
) -> PurePath:
    pure = PureWindowsPath if platform == "windows" else PurePosixPath
    base = pure(home)

    def _override(name: str) -> PurePath | None:
        raw = env.get(name, "").strip()
        if not raw:
            return None
        path = pure(_plain_windows_path(raw) if platform == "windows" else raw)
        if not path.is_absolute():
            raise ValueError(f"{name} must be an absolute path")
        return path

    direct = _override("CLIO_AGENT_CONFIG_DIR")
    if direct is not None:
        return direct
    relocated = _override("CLIO_AGENT_HOME")
    if relocated is not None:
        return relocated / "config"
    legacy = _override("CLIO_USER_DIR")
    if legacy is not None:
        return legacy

    if platform == "windows":
        fallback = base / "AppData" / "Roaming"
        return (_override("APPDATA") or fallback) / _APP / "config"
    if platform == "macos":
        return base / "Library" / "Application Support" / _APP / "config"

    raw_xdg = env.get("XDG_CONFIG_HOME")
    selected = base / ".config"
    if raw_xdg is not None and raw_xdg and pure(raw_xdg).is_absolute():
        selected = pure(raw_xdg)
    return selected / _APP


def default_user_config_dir(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    *,
    platform: Platform | None = None,
) -> Path:
    """Resolve the CLIO user config directory identically to ``clio_agent.paths.user_config_dir``."""
    source = os.environ if env is None else env
    plat = platform or _current_platform()

    explicit_config = source.get("CLIO_AGENT_CONFIG_DIR", "").strip()
    explicit_home = source.get("CLIO_AGENT_HOME", "").strip()
    explicit_user = source.get("CLIO_USER_DIR", "").strip()
    explicit = explicit_config or explicit_home or explicit_user

    if home is not None:
        base_home = home
    elif explicit:
        base_home = Path(_plain_windows_path(explicit) if plat == "windows" else explicit)
    else:
        base_home = Path.home()

    result = Path(_resolve_config_pure(home=base_home, env=source, platform=plat))
    if not explicit:
        raw_xdg = source.get("XDG_CONFIG_HOME", "").strip()
        legacy_root = (
            Path(raw_xdg) if raw_xdg and Path(raw_xdg).is_absolute() else base_home / ".config"
        )
        legacy_path = legacy_root / _APP
        if legacy_path != result and legacy_path.is_dir() and not result.exists():
            return legacy_path
    return result


def home_vault_override(
    env: Mapping[str, str] | None = None, *, platform: Platform | None = None
) -> Path | None:
    """The folder ``CLIO_HOME_VAULT_DIR`` names, or ``None`` when it is unset.

    It lets a CLIO with a home of its own (``CLIO_AGENT_HOME``) use the vault of another
    home, normally the person's. Only the location changes: it stays a home vault, unlike
    ``CLIO_VAULT_DIR``, which names a site's.
    """
    source = os.environ if env is None else env
    raw = source.get("CLIO_HOME_VAULT_DIR", "").strip()
    if not raw:
        return None
    windows = (platform or _current_platform()) == "windows"
    path = Path(_plain_windows_path(raw) if windows else raw).expanduser()
    if not path.is_absolute():
        raise ValueError("CLIO_HOME_VAULT_DIR must be an absolute path")
    return path


def default_home_vault_dir(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    *,
    platform: Platform | None = None,
) -> Path:
    """Return the home vault directory.

    ``CLIO_HOME_VAULT_DIR`` when set, else ``<user_config_dir>/storage-auth``.
    """
    shared = home_vault_override(env, platform=platform)
    if shared is not None:
        return shared
    return default_user_config_dir(env=env, home=home, platform=platform) / "storage-auth"


def default_site_vault_dir(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the site vault directory (``CLIO_VAULT_DIR`` or ``~/.config/clio/vault``)."""
    source = os.environ if env is None else env
    raw = source.get("CLIO_VAULT_DIR", "").strip()
    if raw:
        cleaned = _plain_windows_path(raw) if sys.platform == "win32" else raw
        return Path(cleaned).expanduser()
    base_home = home if home is not None else Path.home()
    return base_home / ".config" / "clio" / "vault"


def local_site_vault_dir(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    *,
    platform: Platform | None = None,
) -> Path:
    """Return the local site-vault directory beside ``storage-auth`` for local swarm sites."""
    return default_user_config_dir(env=env, home=home, platform=platform) / "site-vault"
