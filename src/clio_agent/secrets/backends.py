"""Deterministic secret storage backends and strict OS keyring allowlist.

Backend selection uses zero heuristics:
- Native OS stores are accepted ONLY when the active ``keyring`` backend class is
  explicitly on the per-OS allowlist (``WinVaultKeyring``, ``macOS.Keyring``, or
  unlocked ``SecretService.Keyring`` / ``kwallet.DBusKeyring``).
- ``fail``, ``null``, and ``keyrings.alt.*`` backends are explicitly rejected.
- ``ChainerBackend`` is unwrapped deterministically to its first allowlisted child.
- On headless Linux (SSH without ``DISPLAY``/``WAYLAND_DISPLAY``), a locked Secret
  Service collection is treated as unavailable rather than hanging on a GUI prompt.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from clio_schemas.secret_storage import (
    SecretBackendKind,
    SecretStorageMode,
    SecretStoragePolicy,
)
from filelock import FileLock

from clio_agent.secrets.chunking import (
    delete_chunked,
    read_chunked,
    write_chunked,
)
from clio_agent.secrets.encrypted_vault import EncryptedVault
from clio_agent.secrets.scoping import HomeScope
from clio_agent.secrets.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ENCRYPTED_FILE_LABEL",
    "MEMORY_LABEL",
    "OWNER_FILE_FILENAME",
    "OWNER_FILE_LABEL",
    "OWNER_FILE_SCHEMA",
    "POLICY_BLOCKED_LABEL",
    "STORE_PREFERENCE_FILENAME",
    "STORE_PREFERENCE_SCHEMA",
    "BackendProbeResult",
    "EncryptedFileBackend",
    "MemorySecretBackend",
    "OSKeyringBackend",
    "OwnerFileBackend",
    "PolicyBlockedBackend",
    "SecretBackend",
    "SecretStoreBlockedError",
    "delete_store_preference",
    "effective_policy_mode",
    "probe_os_keyring",
    "read_store_preference",
    "resolve_backend",
    "write_store_preference",
]

STORE_PREFERENCE_FILENAME = "store_preference.json"
STORE_PREFERENCE_SCHEMA = "clio.secret_store_preference/v1"


def read_store_preference(secret_dir: Path) -> Literal["encrypted_file"] | None:
    """Read this CLIO home's persisted secret-store preference, if any."""
    pref_path = secret_dir / STORE_PREFERENCE_FILENAME
    if not pref_path.exists():
        return None
    try:
        raw = json.loads(read_private_text(pref_path))
    except (OSError, ValueError) as exc:
        logger.warning("secret_store_preference_unreadable path=%s error=%s", pref_path, exc)
        return None
    if not isinstance(raw, dict) or raw.get("schema") != STORE_PREFERENCE_SCHEMA:
        return None
    backend = str(raw.get("backend") or "").strip().lower()
    if backend == "encrypted_file":
        return "encrypted_file"
    return None


def write_store_preference(secret_dir: Path, backend: Literal["encrypted_file"]) -> None:
    """Persist this CLIO home's secret-store preference with owner-only permissions."""
    pref_path = secret_dir / STORE_PREFERENCE_FILENAME
    payload = {
        "schema": STORE_PREFERENCE_SCHEMA,
        "backend": backend,
    }
    write_private_text(pref_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def delete_store_preference(secret_dir: Path) -> bool:
    """Remove this CLIO home's persisted secret-store preference, if present."""
    pref_path = secret_dir / STORE_PREFERENCE_FILENAME
    existed = pref_path.exists()
    pref_path.unlink(missing_ok=True)
    return existed


OWNER_FILE_FILENAME = "vault.v2.json"
OWNER_FILE_SCHEMA = "clio.secret_vault.owner/v2"

OWNER_FILE_LABEL = "Owner-Only File"
ENCRYPTED_FILE_LABEL = "Encrypted Vault"
MEMORY_LABEL = "Memory Only"
POLICY_BLOCKED_LABEL = "Blocked by Organization Policy"

_ALLOWED_OS_BACKENDS: dict[str, dict[tuple[str, str], str]] = {
    "win32": {
        ("keyring.backends.Windows", "WinVaultKeyring"): "Windows Credential Manager",
    },
    "darwin": {
        ("keyring.backends.macOS", "Keyring"): "macOS Keychain",
    },
    "linux": {
        ("keyring.backends.SecretService", "Keyring"): "Linux Secret Service",
        ("keyring.backends.kwallet", "DBusKeyring"): "KDE Wallet",
    },
}

_REJECTED_BACKEND_PREFIXES = (
    "keyring.backends.fail",
    "keyring.backends.null",
    "keyrings.alt",
)


class SecretStoreBlockedError(RuntimeError):
    """Raised when managed policy blocks all available secret storage backends."""

    def __init__(self, reason: str, *, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(
            message
            or f"Secret storage blocked by organization policy ({reason}). "
            "An unlocked OS credential store is required on this host."
        )


class SecretBackend(Protocol):
    """Internal storage backend contract wrapped by :class:`SecretStore`."""

    @property
    def backend_kind(self) -> SecretBackendKind: ...

    @property
    def store_label(self) -> str: ...

    @property
    def is_locked(self) -> bool: ...

    @property
    def host_reason(self) -> str: ...

    def get(self, scope_key: str) -> str | None: ...
    def set(self, scope_key: str, value: str) -> int: ...
    def delete(self, scope_key: str) -> bool: ...
    def unlock(self, passphrase: str) -> None: ...
    def lock(self) -> None: ...
    def stored_keys(self) -> list[str]: ...


@dataclass(frozen=True)
class BackendProbeResult:
    """Result of probing whether an allowlisted native OS credential store is usable."""

    available: bool
    backend: Any | None = None
    label: str = ""
    reason: str = ""


def _platform_key(platform: str | None = None) -> str:
    plat = platform or sys.platform
    if plat.startswith("linux"):
        return "linux"
    return plat


def _backend_class_id(backend: Any) -> tuple[str, str]:
    cls = type(backend)
    return (cls.__module__, cls.__name__)


def _is_rejected_backend(backend: Any) -> bool:
    module, _ = _backend_class_id(backend)
    return any(module.startswith(prefix) for prefix in _REJECTED_BACKEND_PREFIXES)


def _unwrap_allowlisted_backend(
    candidate: Any, *, platform: str | None = None
) -> tuple[Any, str] | None:
    """Return ``(backend, label)`` if ``candidate`` (or a chainer child) is on the OS allowlist."""
    if candidate is None or _is_rejected_backend(candidate):
        return None

    allowed = _ALLOWED_OS_BACKENDS.get(_platform_key(platform), {})
    class_id = _backend_class_id(candidate)
    if class_id in allowed:
        return candidate, allowed[class_id]

    if class_id == ("keyring.backends.chainer", "ChainerBackend"):
        for child in getattr(candidate, "backends", ()):
            found = _unwrap_allowlisted_backend(child, platform=platform)
            if found is not None:
                return found
    return None


def _check_linux_os_keyring_ready(backend: Any, env: Mapping[str, str]) -> str | None:
    """Verify Linux Secret Service / KWallet is reachable and unlocked without GUI hangs.

    Returns ``None`` when ready, or a structured reason string when unavailable.
    """
    module, name = _backend_class_id(backend)
    has_gui = bool(env.get("DISPLAY", "").strip() or env.get("WAYLAND_DISPLAY", "").strip())
    has_dbus_env = bool(env.get("DBUS_SESSION_BUS_ADDRESS", "").strip())
    uid = getattr(os, "getuid", lambda: -1)()
    has_user_bus = uid >= 0 and Path(f"/run/user/{uid}/bus").exists()

    if not has_dbus_env and not has_user_bus:
        return "linux_dbus_unavailable"

    if (module, name) == ("keyring.backends.SecretService", "Keyring"):
        try:
            import secretstorage  # type: ignore[import-not-found]  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            return f"linux_secretstorage_missing:{type(exc).__name__}"
        bus = None
        try:
            bus = secretstorage.dbus_init()
            collection = secretstorage.get_default_collection(bus)
            if collection.is_locked() and not has_gui:
                return "linux_keyring_locked_headless"
            return None
        except Exception as exc:  # noqa: BLE001
            return f"linux_secret_service_unavailable:{type(exc).__name__}"
        finally:
            if bus is not None:
                try:
                    bus.close()
                except Exception:  # noqa: BLE001
                    pass

    if (module, name) == ("keyring.backends.kwallet", "DBusKeyring"):
        if not has_gui:
            return "linux_kwallet_headless"
        return None

    return None


def probe_os_keyring(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    keyring_override: Any | None = None,
) -> BackendProbeResult:
    """Deterministically probe whether a real, allowlisted OS credential store is active."""
    source_env = os.environ if env is None else env
    plat_key = _platform_key(platform)
    if plat_key not in _ALLOWED_OS_BACKENDS:
        return BackendProbeResult(
            available=False,
            reason=f"unsupported_platform:{plat_key}",
        )

    candidate = keyring_override
    if candidate is None:
        try:
            import keyring  # noqa: PLC0415

            candidate = keyring.get_keyring()
        except Exception as exc:  # noqa: BLE001
            return BackendProbeResult(
                available=False,
                reason=f"keyring_import_failed:{type(exc).__name__}",
            )

    matched = _unwrap_allowlisted_backend(candidate, platform=plat_key)
    if matched is None:
        mod, cls_name = _backend_class_id(candidate)
        return BackendProbeResult(
            available=False,
            reason=f"rejected_keyring_backend:{mod}.{cls_name}",
        )

    backend, label = matched
    if plat_key == "linux" and keyring_override is None:
        linux_problem = _check_linux_os_keyring_ready(backend, source_env)
        if linux_problem is not None:
            return BackendProbeResult(
                available=False,
                reason=linux_problem,
            )

    return BackendProbeResult(
        available=True,
        backend=backend,
        label=label,
        reason="",
    )


def _is_winvault_backend(backend: Any) -> bool:
    """Return True when ``backend`` is keyring's Windows Credential Manager backend."""
    mod, cls_name = _backend_class_id(backend)
    return mod == "keyring.backends.Windows" and cls_name == "WinVaultKeyring"


class _KeyringRawAdapter:
    """Adapts a ``keyring`` backend + ``service_name`` to :class:`RawKVBackend`.

    On Windows Credential Manager (``WinVaultKeyring``), python-keyring's default
    ``set_password(service, key, value)`` writes the most recently saved entry onto
    bare ``TargetName = service`` and shifts only colliding prior entries onto
    ``<key>@<service>``. To keep every credential (model OAuth like ALCF, API keys,
    storage OAuth, MCP) on one deterministic ``<key>@<service>`` naming while
    preserving existing bare-target sign-ins without re-login, WinVault reads/writes
    go straight to ``<key>@<service>`` and migrate any bare ``<service>`` entry in
    place (verified copy, then delete).
    """

    def __init__(self, backend: Any, service_name: str) -> None:
        self._backend = backend
        self._service_name = service_name
        self._winvault = _is_winvault_backend(backend) and all(
            callable(getattr(backend, attr, None))
            for attr in ("_read_credential", "_set_password", "_delete_password")
        )

    def _compound_target(self, key: str) -> str:
        return f"{key}@{self._service_name}"

    def _migrate_bare_target(self, expected_key: str | None = None) -> tuple[str, str] | None:
        """Move a legacy bare ``<service_name>`` WinVault entry to ``<key>@<service_name>``.

        Returns ``(username, value)`` when migrated, or ``None`` if no matching bare
        entry exists. Byte-verifies the compound write before deleting the bare target.
        """
        if not self._winvault:
            return None
        bare = self._backend._read_credential(self._service_name)
        if not bare:
            return None
        username = str(bare.get("UserName") or "")
        if not username:
            return None
        if expected_key is not None and username != expected_key:
            return None
        value = str(bare.value)
        compound = self._compound_target(username)
        self._backend._set_password(compound, username, value)
        verify = self._backend._read_credential(compound)
        if not verify or str(verify.value) != value:
            raise RuntimeError(
                f"WinVault compound migration verification failed for key {username!r}"
            )
        self._backend._delete_password(self._service_name)
        return username, value

    def migrate_bare_entry(self) -> str | None:
        """Migrate any bare ``<service_name>`` WinVault entry in place; returns migrated key."""
        migrated = self._migrate_bare_target(expected_key=None)
        return migrated[0] if migrated is not None else None

    def get_raw(self, key: str) -> str | None:
        if self._winvault:
            compound = self._compound_target(key)
            res = self._backend._read_credential(compound)
            if res is not None:
                return str(res.value)
            migrated = self._migrate_bare_target(expected_key=key)
            if migrated is not None:
                return migrated[1]
            return None
        value = self._backend.get_password(self._service_name, key)
        return str(value) if value is not None else None

    def set_raw(self, key: str, value: str) -> None:
        if self._winvault:
            text = str(value)
            compound = self._compound_target(key)
            self._backend._set_password(compound, key, text)
            bare = self._backend._read_credential(self._service_name)
            if bare and str(bare.get("UserName") or "") == key:
                verify = self._backend._read_credential(compound)
                if verify is not None and str(verify.value) == text:
                    self._backend._delete_password(self._service_name)
            return
        self._backend.set_password(self._service_name, key, value)

    def delete_raw(self, key: str) -> bool:
        if self._winvault:
            compound = self._compound_target(key)
            deleted = False
            if self._backend._read_credential(compound) is not None:
                self._backend._delete_password(compound)
                deleted = True
            bare = self._backend._read_credential(self._service_name)
            if bare and str(bare.get("UserName") or "") == key:
                self._backend._delete_password(self._service_name)
                deleted = True
            return deleted
        try:
            self._backend.delete_password(self._service_name, key)
            return True
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "PasswordDeleteError":
                return False
            raise


class OSKeyringBackend:
    """Native OS credential store backend with deterministic UTF-16 chunking."""

    def __init__(self, backend: Any, *, service_name: str, store_label: str) -> None:
        self._raw = _KeyringRawAdapter(backend, service_name)
        self._service_name = service_name
        self._store_label = store_label
        self._lock = threading.RLock()

    def migrate_bare_entry(self) -> str | None:
        """Migrate any legacy bare ``<service_name>`` WinVault entry to ``<key>@<service_name>``."""
        with self._lock:
            return self._raw.migrate_bare_entry()

    @property
    def service_name(self) -> str:
        return self._service_name

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "os_keyring"

    @property
    def store_label(self) -> str:
        return self._store_label

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return ""

    def get(self, scope_key: str) -> str | None:
        with self._lock:
            return read_chunked(self._raw, scope_key)

    def set(self, scope_key: str, value: str) -> int:
        with self._lock:
            return write_chunked(self._raw, scope_key, value)

    def delete(self, scope_key: str) -> bool:
        with self._lock:
            return delete_chunked(self._raw, scope_key)

    def unlock(self, passphrase: str) -> None:
        return None

    def lock(self) -> None:
        return None

    def stored_keys(self) -> list[str]:
        return []


class OwnerFileBackend:
    """Owner-only file vault (``vault.v2.json``) with 0600 / Windows user DACL."""

    def __init__(self, secret_dir: Path, *, host_reason: str = "") -> None:
        self._dir = secret_dir
        self._path = secret_dir / OWNER_FILE_FILENAME
        self._lock_path = secret_dir / ".vault.lock"
        self._thread_lock = threading.RLock()
        self._host_reason = host_reason

    @property
    def path(self) -> Path:
        return self._path

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "owner_file"

    @property
    def store_label(self) -> str:
        return OWNER_FILE_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._host_reason

    def _file_lock(self) -> FileLock:
        ensure_private_dir(self._dir)
        return FileLock(str(self._lock_path))

    def _read_entries(self) -> dict[str, str]:
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(read_private_text(self._path))
        except (OSError, ValueError) as exc:
            logger.warning("owner_file_vault_unreadable path=%s error=%s", self._path, exc)
            return {}
        if not isinstance(raw, dict) or raw.get("schema") != OWNER_FILE_SCHEMA:
            logger.warning("owner_file_vault_schema_mismatch path=%s", self._path)
            return {}
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return {}
        return {str(k): str(v) for k, v in entries.items() if isinstance(v, str)}

    def _write_entries(self, entries: dict[str, str]) -> None:
        payload = json.dumps(
            {"schema": OWNER_FILE_SCHEMA, "entries": entries},
            indent=1,
            sort_keys=True,
        )
        write_private_text(self._path, payload + "\n")

    def get(self, scope_key: str) -> str | None:
        with self._thread_lock, self._file_lock():
            return self._read_entries().get(scope_key)

    def set(self, scope_key: str, value: str) -> int:
        with self._thread_lock, self._file_lock():
            entries = self._read_entries()
            entries[scope_key] = value
            self._write_entries(entries)
            return 1

    def delete(self, scope_key: str) -> bool:
        with self._thread_lock, self._file_lock():
            entries = self._read_entries()
            if scope_key not in entries:
                return False
            del entries[scope_key]
            self._write_entries(entries)
            return True

    def unlock(self, passphrase: str) -> None:
        return None

    def lock(self) -> None:
        return None

    def stored_keys(self) -> list[str]:
        with self._thread_lock, self._file_lock():
            return sorted(self._read_entries().keys())

    def read_all(self) -> dict[str, str]:
        """Return a copy of every key-value pair currently stored in ``vault.v2.json``."""
        with self._thread_lock, self._file_lock():
            return dict(self._read_entries())

    def delete_file(self) -> bool:
        """Delete the plaintext ``vault.v2.json`` file from disk."""
        with self._thread_lock, self._file_lock():
            existed = self._path.exists()
            self._path.unlink(missing_ok=True)
            return existed


class EncryptedFileBackend:
    """Passphrase-encrypted ``Scrypt + AES-256-GCM`` file vault backend."""

    def __init__(
        self,
        secret_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
        host_reason: str = "",
        scrypt_n: int | None = None,
    ) -> None:
        self._vault = (
            EncryptedVault(secret_dir, env=env, scrypt_n=scrypt_n)
            if scrypt_n is not None
            else EncryptedVault(secret_dir, env=env)
        )
        self._host_reason = host_reason

    @property
    def path(self) -> Path:
        return self._vault.path

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "encrypted_file"

    @property
    def store_label(self) -> str:
        return ENCRYPTED_FILE_LABEL

    @property
    def is_locked(self) -> bool:
        return self._vault.is_locked

    @property
    def host_reason(self) -> str:
        return self._host_reason

    def get(self, scope_key: str) -> str | None:
        return self._vault.get_raw(scope_key)

    def set(self, scope_key: str, value: str) -> int:
        self._vault.set_raw(scope_key, value)
        return 1

    def delete(self, scope_key: str) -> bool:
        return self._vault.delete_raw(scope_key)

    def unlock(self, passphrase: str) -> None:
        self._vault.unlock(passphrase)

    def lock(self) -> None:
        self._vault.lock()

    def initialize_with_entries(self, passphrase: str, entries: Mapping[str, str]) -> None:
        self._vault.initialize_with_entries(passphrase, entries)

    def reset(self) -> bool:
        return self._vault.reset()

    def stored_keys(self) -> list[str]:
        if self._vault.is_locked:
            return []
        return self._vault.list_keys()


class MemorySecretBackend:
    """Ephemeral in-memory secret backend (``CLIO_SECRET_STORE=memory``)."""

    def __init__(self, *, host_reason: str = "configured_memory_backend") -> None:
        self._entries: dict[str, str] = {}
        self._lock = threading.RLock()
        self._host_reason = host_reason

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "memory"

    @property
    def store_label(self) -> str:
        return MEMORY_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._host_reason

    def get(self, scope_key: str) -> str | None:
        with self._lock:
            return self._entries.get(scope_key)

    def set(self, scope_key: str, value: str) -> int:
        with self._lock:
            self._entries[scope_key] = value
            return 1

    def delete(self, scope_key: str) -> bool:
        with self._lock:
            return self._entries.pop(scope_key, None) is not None

    def unlock(self, passphrase: str) -> None:
        return None

    def lock(self) -> None:
        return None

    def stored_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._entries.keys())


class PolicyBlockedBackend:
    """Fail-closed backend returned when managed policy forbids all available stores."""

    def __init__(self, *, reason: str) -> None:
        self._reason = reason

    @property
    def backend_kind(self) -> SecretBackendKind:
        return "policy_blocked"

    @property
    def store_label(self) -> str:
        return POLICY_BLOCKED_LABEL

    @property
    def is_locked(self) -> bool:
        return False

    @property
    def host_reason(self) -> str:
        return self._reason

    def get(self, scope_key: str) -> str | None:
        raise SecretStoreBlockedError(self._reason)

    def set(self, scope_key: str, value: str) -> int:
        raise SecretStoreBlockedError(self._reason)

    def delete(self, scope_key: str) -> bool:
        raise SecretStoreBlockedError(self._reason)

    def unlock(self, passphrase: str) -> None:
        raise SecretStoreBlockedError(self._reason)

    def lock(self) -> None:
        return None

    def stored_keys(self) -> list[str]:
        return []


def effective_policy_mode(policy: SecretStoragePolicy) -> SecretStorageMode:
    """Compile ``forbid_plaintext_file_fallback`` into the effective mode."""
    if policy.forbid_plaintext_file_fallback and policy.mode == "os_preferred":
        return "encrypted_or_os"
    return policy.mode


def resolve_backend(
    *,
    secret_dir: Path,
    home_scope: HomeScope,
    policy: SecretStoragePolicy | None = None,
    override: str | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    os_probe: BackendProbeResult | None = None,
    scrypt_n: int | None = None,
) -> SecretBackend:
    """Deterministically select the active secret backend under ``policy`` and ``override``."""
    source_env = os.environ if env is None else env
    effective_policy = policy or SecretStoragePolicy()
    mode = effective_policy_mode(effective_policy)
    requested = (
        (override if override is not None else source_env.get("CLIO_SECRET_STORE", "auto"))
        .strip()
        .lower()
    )
    if requested not in {"", "auto", "keyring", "encrypted_file", "file", "memory"}:
        logger.warning(
            "secret_store_unknown_override value=%r fallback=auto",
            requested,
        )
        requested = "auto"
    if not requested:
        requested = "auto"

    def _probe() -> BackendProbeResult:
        return (
            os_probe
            if os_probe is not None
            else probe_os_keyring(env=source_env, platform=platform)
        )

    if mode == "os_required":
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringBackend(
                probe.backend,
                service_name=home_scope.service_name,
                store_label=probe.label,
            )
        reason = f"secret_store_policy_blocked:{probe.reason or 'os_keyring_unavailable'}"
        logger.warning("reason=%s mode=os_required", reason)
        return PolicyBlockedBackend(reason=reason)

    if mode == "encrypted_or_os":
        if requested in {"file", "memory"}:
            reason = f"secret_store_policy_blocked:override_{requested}_forbidden"
            logger.warning("reason=%s mode=encrypted_or_os", reason)
            return PolicyBlockedBackend(reason=reason)
        if requested == "encrypted_file":
            return EncryptedFileBackend(
                secret_dir,
                env=source_env,
                host_reason="configured_encrypted_file",
                scrypt_n=scrypt_n,
            )
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringBackend(
                probe.backend,
                service_name=home_scope.service_name,
                store_label=probe.label,
            )
        if requested == "keyring":
            reason = f"secret_store_policy_blocked:{probe.reason or 'os_keyring_unavailable'}"
            return PolicyBlockedBackend(reason=reason)
        return EncryptedFileBackend(
            secret_dir,
            env=source_env,
            host_reason=probe.reason or "os_keyring_unavailable",
            scrypt_n=scrypt_n,
        )

    # mode == "os_preferred"
    if requested == "file":
        return OwnerFileBackend(secret_dir, host_reason="configured_owner_file")
    if requested == "encrypted_file":
        return EncryptedFileBackend(
            secret_dir,
            env=source_env,
            host_reason="configured_encrypted_file",
            scrypt_n=scrypt_n,
        )
    if requested == "memory":
        return MemorySecretBackend()
    if requested == "keyring":
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringBackend(
                probe.backend,
                service_name=home_scope.service_name,
                store_label=probe.label,
            )
        reason = f"os_keyring_requested_unavailable:{probe.reason or 'os_keyring_unavailable'}"
        return PolicyBlockedBackend(reason=reason)

    # Persisted per-home choice (set by POST /v1/auth/vault/setup). Explicit
    # CLIO_SECRET_STORE overrides above still win; policy os_required above still wins.
    if read_store_preference(secret_dir) == "encrypted_file":
        return EncryptedFileBackend(
            secret_dir,
            env=source_env,
            host_reason="configured_home_encrypted_file",
            scrypt_n=scrypt_n,
        )

    probe = _probe()
    if probe.available and probe.backend is not None:
        return OSKeyringBackend(
            probe.backend,
            service_name=home_scope.service_name,
            store_label=probe.label,
        )
    if (secret_dir / "vault.v2.enc").is_file():
        return EncryptedFileBackend(
            secret_dir,
            env=source_env,
            host_reason=probe.reason or "existing_encrypted_vault",
            scrypt_n=scrypt_n,
        )
    return OwnerFileBackend(
        secret_dir,
        host_reason=probe.reason or "os_keyring_unavailable",
    )
