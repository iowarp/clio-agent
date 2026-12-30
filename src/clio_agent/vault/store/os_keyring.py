"""Native OS keyring store with strict allowlist, WinVault compound keys, and non-secret index.

Stores credentials under ``cred/<entry_id>`` and named secrets under ``named/<name>``
using deterministic UTF-16 chunking. Maintains a strictly non-secret ``index.json``
under ``FileLock`` so listing credentials never touches the OS keyring.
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
from typing import Any

from clio_schemas.secret_storage import SecretBackendKind
from filelock import FileLock

from clio_agent.vault.store.chunking import (
    chunk_key,
    delete_chunked,
    parse_chunked_manifest,
    read_chunked,
    write_chunked,
)
from clio_agent.vault.store.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "VAULT_INDEX_FILENAME",
    "VAULT_INDEX_SCHEMA",
    "BackendProbeResult",
    "OSKeyringStore",
    "probe_os_keyring",
    "sanitize_index_info",
]

VAULT_INDEX_FILENAME = "index.json"
VAULT_INDEX_SCHEMA = "clio.vault.index/v1"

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

_FORBIDDEN_INDEX_KEYS = frozenset(
    {
        "secret",
        "renewal",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "key",
        "secret_access_key",
        "session_token",
        "password",
        "client_secret",
        "passphrase",
        "private_key",
    }
)


def sanitize_index_info(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively strip any secret-bearing keys before writing to ``index.json``."""
    clean: dict[str, Any] = {}
    for k, v in raw.items():
        key_str = str(k)
        if key_str.lower() in _FORBIDDEN_INDEX_KEYS:
            continue
        if isinstance(v, Mapping):
            clean[key_str] = sanitize_index_info(v)
        elif isinstance(v, list):
            clean[key_str] = [
                sanitize_index_info(item) if isinstance(item, Mapping) else item for item in v
            ]
        elif isinstance(v, (str, int, float, bool)) or v is None:
            clean[key_str] = v
    return clean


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


def _has_session_bus(env: Mapping[str, str]) -> bool:
    if env.get("DBUS_SESSION_BUS_ADDRESS", "").strip():
        return True
    uid = getattr(os, "getuid", lambda: -1)()
    return uid >= 0 and Path(f"/run/user/{uid}/bus").exists()


def _check_linux_os_keyring_ready(backend: Any, env: Mapping[str, str]) -> str | None:
    module, name = _backend_class_id(backend)
    has_gui = bool(env.get("DISPLAY", "").strip() or env.get("WAYLAND_DISPLAY", "").strip())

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
        return BackendProbeResult(available=False, reason=f"unsupported_platform:{plat_key}")

    candidate = keyring_override
    if candidate is None:
        # Before ``get_keyring``: its KDE and libsecret backends start a bus where none runs.
        if plat_key == "linux" and not _has_session_bus(source_env):
            return BackendProbeResult(available=False, reason="linux_dbus_unavailable")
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
            return BackendProbeResult(available=False, reason=linux_problem)

    return BackendProbeResult(available=True, backend=backend, label=label, reason="")


def _is_winvault_backend(backend: Any) -> bool:
    mod, cls_name = _backend_class_id(backend)
    return mod == "keyring.backends.Windows" and cls_name == "WinVaultKeyring"


class _KeyringRawAdapter:
    """Adapts a ``keyring`` backend + ``service_name`` to ``RawKVBackend``."""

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
        """Migrate any bare ``<service_name>`` WinVault entry in place."""
        migrated = self._migrate_bare_target(expected_key=None)
        return migrated[0] if migrated is not None else None

    def get_raw(self, key: str) -> str | None:
        if self._winvault:
            compound = self._compound_target(key)
            res = self._backend._read_credential(compound)
            if res is not None:
                raw_val = str(res.value)
                manifest = None
                try:
                    manifest = parse_chunked_manifest(raw_val)
                except Exception:  # noqa: BLE001
                    manifest = None
                if manifest is not None:
                    first_chunk = self._compound_target(chunk_key(key, manifest[0], 0))
                    if self._backend._read_credential(first_chunk) is None:
                        migrated = self._migrate_bare_target(expected_key=key)
                        if migrated is not None:
                            return migrated[1]
                return raw_val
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


class _VaultIndexFile:
    """Thread- and cross-process-safe non-secret ``index.json`` helper."""

    def __init__(self, directory: Path) -> None:
        self._dir = directory.expanduser().resolve()
        self._path = self._dir / VAULT_INDEX_FILENAME
        self._lock_path = self._dir / ".index.lock"
        self._thread_lock = threading.RLock()

    def _file_lock(self) -> FileLock:
        ensure_private_dir(self._dir)
        return FileLock(str(self._lock_path))

    def _read_unlocked(self) -> tuple[dict[str, dict[str, Any]], list[str]]:
        if not self._path.exists():
            return {}, []
        try:
            raw = json.loads(read_private_text(self._path))
        except (OSError, ValueError) as exc:
            logger.warning("vault_index_unreadable path=%s error=%s", self._path, exc)
            return {}, []
        if not isinstance(raw, dict) or raw.get("schema") != VAULT_INDEX_SCHEMA:
            return {}, []
        entries_raw = raw.get("entries")
        entries: dict[str, dict[str, Any]] = {}
        if isinstance(entries_raw, dict):
            for k, v in entries_raw.items():
                if isinstance(v, Mapping):
                    entries[str(k)] = sanitize_index_info(v)
        named_raw = raw.get("named_keys")
        named = (
            sorted({str(k) for k in named_raw if isinstance(k, str) and k})
            if isinstance(named_raw, list)
            else []
        )
        return entries, named

    def _write_unlocked(self, entries: dict[str, dict[str, Any]], named_keys: list[str]) -> None:
        payload = {
            "schema": VAULT_INDEX_SCHEMA,
            "entries": {k: sanitize_index_info(v) for k, v in sorted(entries.items())},
            "named_keys": sorted(set(named_keys)),
        }
        write_private_text(self._path, json.dumps(payload, indent=2, sort_keys=True) + "\n")

    def read(self) -> tuple[dict[str, dict[str, Any]], list[str]]:
        with self._thread_lock:
            if not self._path.exists():
                return {}, []
            with self._file_lock():
                return self._read_unlocked()

    def upsert_entry(self, entry_id: str, info: Mapping[str, Any]) -> None:
        with self._thread_lock, self._file_lock():
            entries, named = self._read_unlocked()
            entries[entry_id] = sanitize_index_info(info)
            self._write_unlocked(entries, named)

    def remove_entry(self, entry_id: str) -> bool:
        with self._thread_lock, self._file_lock():
            entries, named = self._read_unlocked()
            existed = entries.pop(entry_id, None) is not None
            if existed:
                self._write_unlocked(entries, named)
            return existed

    def add_named(self, name: str) -> None:
        with self._thread_lock, self._file_lock():
            entries, named = self._read_unlocked()
            if name not in named:
                named.append(name)
                self._write_unlocked(entries, named)

    def remove_named(self, name: str) -> bool:
        with self._thread_lock, self._file_lock():
            entries, named = self._read_unlocked()
            if name not in named:
                return False
            named = [k for k in named if k != name]
            self._write_unlocked(entries, named)
            return True

    def clear(self) -> None:
        with self._thread_lock, self._file_lock():
            self._write_unlocked({}, [])


class OSKeyringStore:
    """Native OS credential store backed by allowlisted ``keyring`` and ``index.json``."""

    def __init__(
        self,
        directory: Path,
        backend: Any,
        *,
        service_name: str,
        store_label: str,
    ) -> None:
        self._dir = directory.expanduser().resolve()
        self._raw = _KeyringRawAdapter(backend, service_name)
        self._service_name = service_name
        self._store_label = store_label
        self._lock = threading.RLock()
        self._index = _VaultIndexFile(self._dir)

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

    def migrate_bare_entry(self) -> str | None:
        with self._lock:
            return self._raw.migrate_bare_entry()

    def get_legacy_raw(self, scope_key: str) -> str | None:
        with self._lock:
            return read_chunked(self._raw, scope_key)

    def delete_legacy_raw(self, scope_key: str) -> bool:
        with self._lock:
            return delete_chunked(self._raw, scope_key)

    def get_entry_raw(self, entry_id: str) -> str | None:
        with self._lock:
            return read_chunked(self._raw, f"cred/{entry_id}")

    def put_entry_raw(
        self,
        entry_id: str,
        text: str,
        *,
        info: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            write_chunked(self._raw, f"cred/{entry_id}", text)
            self._index.upsert_entry(entry_id, info if info is not None else {"id": entry_id})

    def delete_entry_raw(self, entry_id: str) -> bool:
        with self._lock:
            removed_secret = delete_chunked(self._raw, f"cred/{entry_id}")
            removed_idx = self._index.remove_entry(entry_id)
            return removed_secret or removed_idx

    def list_entry_raws(self) -> list[str]:
        entries, _ = self._index.read()
        raws: list[str] = []
        with self._lock:
            for entry_id in sorted(entries.keys()):
                raw = read_chunked(self._raw, f"cred/{entry_id}")
                if raw is not None:
                    raws.append(raw)
        return raws

    def list_indexed_infos(self) -> dict[str, dict[str, Any]] | None:
        entries, _ = self._index.read()
        return entries

    def get_named(self, name: str) -> str | None:
        with self._lock:
            return read_chunked(self._raw, f"named/{name}")

    def put_named(self, name: str, value: str) -> None:
        if not name:
            raise ValueError("Secret name must be non-empty")
        with self._lock:
            write_chunked(self._raw, f"named/{name}", value)
            self._index.add_named(name)

    def delete_named(self, name: str) -> bool:
        with self._lock:
            removed_secret = delete_chunked(self._raw, f"named/{name}")
            removed_idx = self._index.remove_named(name)
            return removed_secret or removed_idx

    def list_named_keys(self) -> list[str]:
        _, named = self._index.read()
        return named

    def unlock(self, passphrase: str) -> None:
        _ = passphrase

    def lock(self) -> None:
        return None
