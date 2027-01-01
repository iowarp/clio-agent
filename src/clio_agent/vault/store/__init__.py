"""Vault storage protocol, backend selection, and per-home store preferences."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from clio_schemas.secret_storage import (
    SecretBackendKind,
    SecretStorageMode,
    SecretStoragePolicy,
)

from clio_agent.vault.store.encrypted_file import (
    ENCRYPTED_FILE_LABEL,
    ENCRYPTED_VAULT_FILENAME,
    EncryptedFileStore,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    SecretVaultTamperedError,
)
from clio_agent.vault.store.entry_files import OWNER_FILE_LABEL, EntryFileStore
from clio_agent.vault.store.memory import (
    MEMORY_LABEL,
    POLICY_BLOCKED_LABEL,
    MemoryStore,
    PolicyBlockedStore,
    SecretStoreBlockedError,
)
from clio_agent.vault.store.os_keyring import (
    VAULT_INDEX_FILENAME,
    VAULT_INDEX_SCHEMA,
    BackendProbeResult,
    OSKeyringStore,
    probe_os_keyring,
)
from clio_agent.vault.store.scoping import HomeScope, resolve_home_scope
from clio_agent.vault.store.windows_acl import read_private_text, write_private_text

logger = logging.getLogger(__name__)

__all__ = [
    "ENCRYPTED_FILE_LABEL",
    "ENCRYPTED_VAULT_FILENAME",
    "MEMORY_LABEL",
    "OWNER_FILE_LABEL",
    "POLICY_BLOCKED_LABEL",
    "STORE_PREFERENCE_FILENAME",
    "STORE_PREFERENCE_SCHEMA",
    "VAULT_INDEX_FILENAME",
    "VAULT_INDEX_SCHEMA",
    "BackendProbeResult",
    "EncryptedFileStore",
    "EntryFileStore",
    "HomeScope",
    "MemoryStore",
    "OSKeyringStore",
    "PolicyBlockedStore",
    "SecretStoreBlockedError",
    "SecretVaultConflictError",
    "SecretVaultInvalidPassphraseError",
    "SecretVaultLockedError",
    "SecretVaultTamperedError",
    "VaultStore",
    "delete_store_preference",
    "effective_policy_mode",
    "probe_os_keyring",
    "read_store_preference",
    "resolve_home_scope",
    "resolve_vault_store",
    "store_without_passphrase",
    "write_store_preference",
]

STORE_PREFERENCE_FILENAME = "store_preference.json"
STORE_PREFERENCE_SCHEMA = "clio.secret_store_preference/v1"


class VaultStore(Protocol):
    """Storage backend contract wrapped by :class:`clio_agent.vault.Vault`."""

    @property
    def backend_kind(self) -> SecretBackendKind: ...

    @property
    def store_label(self) -> str: ...

    @property
    def is_locked(self) -> bool: ...

    @property
    def host_reason(self) -> str: ...

    def get_entry_raw(self, entry_id: str) -> str | None: ...

    def put_entry_raw(
        self,
        entry_id: str,
        text: str,
        *,
        info: dict[str, Any] | None = None,
    ) -> None: ...

    def delete_entry_raw(self, entry_id: str) -> bool: ...

    def list_entry_raws(self) -> list[str]: ...

    def list_indexed_infos(self) -> dict[str, dict[str, Any]] | None: ...

    def get_named(self, name: str) -> str | None: ...

    def put_named(self, name: str, value: str) -> None: ...

    def delete_named(self, name: str) -> bool: ...

    def list_named_keys(self) -> list[str]: ...

    def unlock(self, passphrase: str) -> None: ...

    def lock(self) -> None: ...


def effective_policy_mode(policy: SecretStoragePolicy) -> SecretStorageMode:
    """Compile ``forbid_plaintext_file_fallback`` into the effective mode."""
    if policy.forbid_plaintext_file_fallback and policy.mode == "os_preferred":
        return "encrypted_or_os"
    return policy.mode


def read_store_preference(directory: Path) -> Literal["encrypted_file"] | None:
    """Read this vault directory's persisted store preference, if any."""
    pref_path = directory / STORE_PREFERENCE_FILENAME
    if not pref_path.exists():
        return None
    try:
        raw = json.loads(read_private_text(pref_path))
    except (OSError, ValueError) as exc:
        logger.warning("vault_store_preference_unreadable path=%s error=%s", pref_path, exc)
        return None
    if not isinstance(raw, dict) or raw.get("schema") != STORE_PREFERENCE_SCHEMA:
        return None
    backend = str(raw.get("backend") or "").strip().lower()
    if backend == "encrypted_file":
        return "encrypted_file"
    return None


def write_store_preference(directory: Path, backend: Literal["encrypted_file"]) -> None:
    """Persist this vault directory's store preference with owner-only permissions."""
    pref_path = directory / STORE_PREFERENCE_FILENAME
    payload = {
        "schema": STORE_PREFERENCE_SCHEMA,
        "backend": backend,
    }
    write_private_text(pref_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def delete_store_preference(directory: Path) -> bool:
    """Remove this vault directory's persisted store preference, if present."""
    pref_path = directory / STORE_PREFERENCE_FILENAME
    existed = pref_path.exists()
    pref_path.unlink(missing_ok=True)
    return existed


def store_without_passphrase(
    directory: Path, scope: HomeScope, probe: BackendProbeResult
) -> OSKeyringStore | EntryFileStore:
    """The store a home vault has when nobody asked for an encrypted one.

    The system credential store where there is one, else files only the person can read.
    """
    if probe.available and probe.backend is not None:
        return OSKeyringStore(
            directory,
            probe.backend,
            service_name=scope.service_name,
            store_label=probe.label,
        )
    return EntryFileStore(directory, host_reason=probe.reason or "os_keyring_unavailable")


def resolve_vault_store(
    directory: Path,
    *,
    role: Literal["home", "site"],
    policy: SecretStoragePolicy | None = None,
    vault_store: Literal["auto", "os", "files"] = "auto",
    home_scope: HomeScope | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    os_probe: BackendProbeResult | None = None,
    store_override: VaultStore | None = None,
    scrypt_n: int | None = None,
) -> VaultStore:
    """Deterministically select the vault storage backend for a home or site vault."""
    if store_override is not None:
        return store_override

    source_env = os.environ if env is None else env
    effective_policy = policy or SecretStoragePolicy()
    mode = effective_policy_mode(effective_policy)
    scope = home_scope or resolve_home_scope(
        config_dir=directory.expanduser().resolve().parent,
        env=source_env,
        platform=platform,
    )

    def _probe() -> BackendProbeResult:
        return (
            os_probe
            if os_probe is not None
            else probe_os_keyring(env=source_env, platform=platform)
        )

    def _make_encrypted(host_reason: str) -> EncryptedFileStore:
        if scrypt_n is not None:
            return EncryptedFileStore(
                directory, env=source_env, host_reason=host_reason, scrypt_n=scrypt_n
            )
        return EncryptedFileStore(directory, env=source_env, host_reason=host_reason)

    if role == "site":
        raw_site_env = source_env.get("CLIO_VAULT_STORE", "").strip().lower()
        effective_site_store: Literal["auto", "os", "files"] = vault_store
        if raw_site_env in {"auto", "files", "os"}:
            effective_site_store = cast(Literal["auto", "os", "files"], raw_site_env)
        elif raw_site_env:
            logger.warning(
                "vault_site_store_unknown_override value=%r fallback=%s",
                raw_site_env,
                vault_store,
            )
        if effective_site_store == "os" or mode == "os_required":
            probe = _probe()
            if probe.available and probe.backend is not None:
                return OSKeyringStore(
                    directory,
                    probe.backend,
                    service_name=scope.service_name,
                    store_label=probe.label,
                )
            reason = f"site_os_keyring_unavailable:{probe.reason or 'os_keyring_unavailable'}"
            return PolicyBlockedStore(reason=reason)
        if effective_policy.forbid_plaintext_file_fallback or mode != "os_preferred":
            return PolicyBlockedStore(reason="site_plaintext_files_forbidden_by_policy")
        return EntryFileStore(directory, host_reason="site_owner_files")

    # role == "home"
    env_override = source_env.get("CLIO_SECRET_STORE", "").strip().lower()
    if env_override not in {"", "auto", "keyring", "encrypted_file", "file", "memory"}:
        logger.warning("vault_store_unknown_override value=%r fallback=auto", env_override)
        env_override = ""

    if mode == "os_required":
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringStore(
                directory,
                probe.backend,
                service_name=scope.service_name,
                store_label=probe.label,
            )
        return PolicyBlockedStore(
            reason=f"secret_store_policy_blocked:{probe.reason or 'os_keyring_unavailable'}"
        )

    if mode == "encrypted_or_os":
        if env_override in {"file", "memory"}:
            return PolicyBlockedStore(
                reason=f"secret_store_policy_blocked:override_{env_override}_forbidden"
            )
        if env_override == "encrypted_file":
            return _make_encrypted("configured_encrypted_file")
        if read_store_preference(directory) == "encrypted_file" and env_override != "keyring":
            return _make_encrypted("configured_home_encrypted_file")
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringStore(
                directory,
                probe.backend,
                service_name=scope.service_name,
                store_label=probe.label,
            )
        if env_override == "keyring":
            return PolicyBlockedStore(
                reason=f"secret_store_policy_blocked:{probe.reason or 'os_keyring_unavailable'}"
            )
        return _make_encrypted(probe.reason or "os_keyring_unavailable")

    # mode == "os_preferred"
    if env_override == "file":
        return EntryFileStore(directory, host_reason="configured_owner_file")
    if env_override == "encrypted_file":
        return _make_encrypted("configured_encrypted_file")
    if env_override == "memory":
        return MemoryStore()
    if env_override == "keyring":
        probe = _probe()
        if probe.available and probe.backend is not None:
            return OSKeyringStore(
                directory,
                probe.backend,
                service_name=scope.service_name,
                store_label=probe.label,
            )
        return PolicyBlockedStore(
            reason=f"os_keyring_requested_unavailable:{probe.reason or 'os_keyring_unavailable'}"
        )

    if read_store_preference(directory) == "encrypted_file":
        return _make_encrypted("configured_home_encrypted_file")

    default = store_without_passphrase(directory, scope, _probe())
    if isinstance(default, EntryFileStore) and (directory / ENCRYPTED_VAULT_FILENAME).is_file():
        return _make_encrypted(default.host_reason)
    return default
