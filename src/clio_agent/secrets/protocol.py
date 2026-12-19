"""Core ``SecretStore`` interface, non-secret metadata index, and redaction cache.

Non-secret metadata (keys, provider/account/source bindings, expiry timestamps,
scopes, backend label, chunk count) lives in ``<secret_dir>/index.json`` so
listing accounts or rendering Settings UI never prompts the OS keychain or
requires unlocking an encrypted vault. Secret payloads live strictly in the
selected :class:`SecretBackend`.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from clio_schemas.secret_storage import (
    CredentialLocationInfo,
    SecretBackendKind,
    SecretStoragePolicy,
    SecretStorePosture,
)
from filelock import FileLock

from clio_agent import paths
from clio_agent.secrets.backends import (
    OWNER_FILE_FILENAME,
    STORE_PREFERENCE_FILENAME,
    BackendProbeResult,
    EncryptedFileBackend,
    OwnerFileBackend,
    SecretBackend,
    SecretStoreBlockedError,
    delete_store_preference,
    effective_policy_mode,
    read_store_preference,
    resolve_backend,
    write_store_preference,
)
from clio_agent.secrets.chunking import SecretChunkCorruptedError
from clio_agent.secrets.encrypted_vault import (
    ENCRYPTED_VAULT_FILENAME,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    SecretVaultTamperedError,
)
from clio_agent.secrets.scoping import (
    HOME_SCOPE_FILE,
    HomeScope,
    persist_home_scope,
    resolve_home_scope,
)
from clio_agent.secrets.windows_acl import (
    ensure_private_dir,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "INDEX_FILENAME",
    "INDEX_SCHEMA",
    "EntryMetadata",
    "ExportClass",
    "SecretChunkCorruptedError",
    "SecretStore",
    "SecretStoreBlockedError",
    "SecretStoreProtocol",
    "SecretVaultConflictError",
    "SecretVaultInvalidPassphraseError",
    "SecretVaultLockedError",
    "SecretVaultTamperedError",
    "extract_secret_strings",
    "get_secret_store",
    "reset_secret_store",
]

INDEX_FILENAME = "index.json"
INDEX_SCHEMA = "clio.secret_index/v1"

# Guardrail: these keys may NEVER be persisted inside non-secret index.json.
_FORBIDDEN_METADATA_KEYS = frozenset(
    {
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "secret_access_key",
        "password",
        "private_key",
        "passphrase",
        "client_secret",
        "bearer_token",
        "token",
        "tokens",
        "collection_tokens",
        "scope_tokens",
    }
)

# Non-secret JSON keys skipped when extracting redaction strings from JSON payloads.
_NON_SECRET_JSON_KEYS = frozenset(
    {
        "schema",
        "provider",
        "account_id",
        "source_id",
        "token_type",
        "scope",
        "scopes",
        "expires_at",
        "expires_at_ms",
        "expires_in",
        "obtained_at",
        "updated_at",
        "created_at",
        "principal",
        "clio_id",
        "host_id",
        "label",
        "email",
        "username",
        "login",
        "name",
        "resource_server",
        "client_id",
        "issuer",
        "endpoint",
        "redirect_uri",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
        "generation",
        "consent_required",
        "region",
        "bucket",
        "host",
        "port",
        "url",
    }
)

_MIN_REDACTION_SECRET_LEN = 6

ExportClass = Literal["never", "access_token_only", "static_secret"]
_VALID_EXPORT_CLASSES = frozenset({"never", "access_token_only", "static_secret"})


def _normalize_export_class(raw: Any) -> ExportClass:
    if isinstance(raw, str) and raw in _VALID_EXPORT_CLASSES:
        return raw  # type: ignore[return-value]
    return "never"


@dataclass(frozen=True)
class EntryMetadata:
    """Non-secret metadata for one credential stored in ``index.json``."""

    key: str
    backend: SecretBackendKind
    label: str = ""
    provider: str = ""
    account_id: str = ""
    source_id: str = ""
    export_class: ExportClass = "never"
    expires_at: float | None = None
    scopes: tuple[str, ...] = ()
    chunk_count: int = 1
    updated_at: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "backend": self.backend,
            "label": self.label,
            "provider": self.provider,
            "account_id": self.account_id,
            "source_id": self.source_id,
            "export_class": self.export_class,
            "expires_at": self.expires_at,
            "scopes": list(self.scopes),
            "chunk_count": self.chunk_count,
            "updated_at": self.updated_at,
            "extra": _sanitize_metadata_map(self.extra),
        }

    @classmethod
    def from_dict(cls, key: str, raw: Mapping[str, Any]) -> EntryMetadata:
        raw_scopes = raw.get("scopes")
        scopes = (
            tuple(str(item) for item in raw_scopes if isinstance(item, str))
            if isinstance(raw_scopes, (list, tuple))
            else ()
        )
        raw_exp = raw.get("expires_at")
        expires_at = float(raw_exp) if isinstance(raw_exp, (int, float)) else None
        raw_updated = raw.get("updated_at")
        updated_at = float(raw_updated) if isinstance(raw_updated, (int, float)) else 0.0
        raw_chunks = raw.get("chunk_count")
        chunk_count = int(raw_chunks) if isinstance(raw_chunks, int) and raw_chunks >= 1 else 1
        raw_extra = raw.get("extra")
        extra = _sanitize_metadata_map(raw_extra) if isinstance(raw_extra, Mapping) else {}
        backend_raw = str(raw.get("backend") or "owner_file")
        valid_backends = {
            "os_keyring",
            "encrypted_file",
            "owner_file",
            "memory",
            "environment",
            "external_cli",
            "remote_broker",
            "policy_blocked",
        }
        backend: SecretBackendKind = (
            backend_raw if backend_raw in valid_backends else "owner_file"  # type: ignore[assignment]
        )
        return cls(
            key=key,
            backend=backend,
            label=str(raw.get("label") or ""),
            provider=str(raw.get("provider") or ""),
            account_id=str(raw.get("account_id") or ""),
            source_id=str(raw.get("source_id") or ""),
            export_class=_normalize_export_class(raw.get("export_class")),
            expires_at=expires_at,
            scopes=scopes,
            chunk_count=chunk_count,
            updated_at=updated_at,
            extra=extra,
        )


def _sanitize_metadata_map(raw: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in raw.items():
        key_str = str(k)
        if key_str.lower() in _FORBIDDEN_METADATA_KEYS:
            continue
        if isinstance(v, Mapping):
            clean[key_str] = _sanitize_metadata_map(v)
        elif isinstance(v, (str, int, float, bool)) or v is None:
            clean[key_str] = v
        elif isinstance(v, (list, tuple)):
            clean[key_str] = [
                _sanitize_metadata_map(item) if isinstance(item, Mapping) else item
                for item in v
                if isinstance(item, (str, int, float, bool, Mapping)) or item is None
            ]
    return clean


_AUTH_SCHEME_PREFIXES = ("bearer ", "basic ", "token ", "apikey ")


def _add_secret_candidate(out: set[str], text: str) -> None:
    if len(text) < _MIN_REDACTION_SECRET_LEN:
        return
    if text.startswith(("http://", "https://", "urn:")):
        return
    out.add(text)
    lower = text.lower()
    for prefix in _AUTH_SCHEME_PREFIXES:
        if lower.startswith(prefix):
            tail = text[len(prefix) :].strip()
            if len(tail) >= _MIN_REDACTION_SECRET_LEN:
                out.add(tail)
            break


def extract_secret_strings(raw_value: str) -> set[str]:
    """Extract secret string values from a raw secret or JSON token bundle for redaction."""
    found: set[str] = set()
    stripped = raw_value.strip()
    if not stripped:
        return found

    if stripped.startswith(("{", "[")):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if parsed is not None:
            _walk_json_secrets(parsed, found)
            if found:
                return found

    _add_secret_candidate(found, stripped)
    return found


def _walk_json_secrets(node: Any, out: set[str], *, parent_key: str = "") -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            key_lower = str(k).lower()
            if key_lower in _NON_SECRET_JSON_KEYS:
                continue
            _walk_json_secrets(v, out, parent_key=key_lower)
    elif isinstance(node, list):
        for item in node:
            _walk_json_secrets(item, out, parent_key=parent_key)
    elif isinstance(node, str):
        _add_secret_candidate(out, node.strip())


class SecretStoreProtocol(Protocol):
    """Public synchronous contract consumed by all CLIO credential stores."""

    def get_secret(
        self,
        scope_key: str,
        *,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> str | None: ...

    def set_secret(
        self,
        scope_key: str,
        value: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> CredentialLocationInfo: ...

    def delete_secret(self, scope_key: str) -> bool: ...

    def list_metadata(self, prefix: str = "") -> dict[str, EntryMetadata]: ...

    def location_for(self, scope_key: str) -> CredentialLocationInfo: ...

    def env_credentials_allowed(self) -> bool: ...

    def environment_location(self, env_var: str, *, detail: str = "") -> CredentialLocationInfo: ...

    def location_for_or_env(
        self,
        scope_key: str,
        *,
        env_var: str = "",
    ) -> CredentialLocationInfo: ...

    def posture(self) -> SecretStorePosture: ...

    def known_secret_values(self) -> set[str]: ...

    def purge_namespace(self) -> int: ...


class SecretStore:
    """Unified deterministic secret store backed by OS keyring or headless vault."""

    def __init__(
        self,
        *,
        secret_dir: Path | None = None,
        config_dir: Path | None = None,
        policy: SecretStoragePolicy | None = None,
        policy_locked: bool = False,
        override: str | None = None,
        env: Mapping[str, str] | None = None,
        platform: str | None = None,
        os_probe: BackendProbeResult | None = None,
        scrypt_n: int | None = None,
    ) -> None:
        if secret_dir is not None:
            self._secret_dir = secret_dir.expanduser().resolve()
            effective_config_dir = config_dir or self._secret_dir.parent
        elif config_dir is not None:
            effective_config_dir = config_dir.expanduser().resolve()
            self._secret_dir = effective_config_dir / "storage-auth"
        else:
            effective_config_dir = paths.user_config_dir()
            self._secret_dir = paths.secret_store_dir()

        self._home_scope: HomeScope = resolve_home_scope(
            config_dir=effective_config_dir,
            env=env,
            platform=platform,
        )
        self._policy = policy or SecretStoragePolicy()
        self._policy_locked = bool(policy_locked)
        source_env = os.environ if env is None else env
        explicit_requested = (
            (override if override is not None else source_env.get("CLIO_SECRET_STORE", ""))
            .strip()
            .lower()
        )
        self._explicit_backend_override = explicit_requested in {
            "keyring",
            "encrypted_file",
            "file",
            "memory",
        }
        self._scrypt_n = scrypt_n
        self._backend: SecretBackend = resolve_backend(
            secret_dir=self._secret_dir,
            home_scope=self._home_scope,
            policy=self._policy,
            override=override,
            env=env,
            platform=platform,
            os_probe=os_probe,
            scrypt_n=scrypt_n,
        )
        self._index_path = self._secret_dir / INDEX_FILENAME
        self._index_lock_path = self._secret_dir / ".index.lock"
        self._thread_lock = threading.RLock()
        self._generation = 0
        self._known_cache: tuple[int, set[str]] | None = None
        self._scope_persisted = False

    @property
    def secret_dir(self) -> Path:
        return self._secret_dir

    @property
    def home_scope(self) -> HomeScope:
        return self._home_scope

    @property
    def policy(self) -> SecretStoragePolicy:
        return self._policy

    @property
    def policy_locked(self) -> bool:
        return self._policy_locked

    @property
    def backend(self) -> SecretBackend:
        return self._backend

    def _index_file_lock(self) -> FileLock:
        ensure_private_dir(self._secret_dir)
        return FileLock(str(self._index_lock_path))

    def _read_index_unlocked(self) -> dict[str, EntryMetadata]:
        if not self._index_path.exists():
            return {}
        try:
            raw = json.loads(read_private_text(self._index_path))
        except (OSError, ValueError) as exc:
            logger.warning("secret_index_unreadable path=%s error=%s", self._index_path, exc)
            return {}
        if not isinstance(raw, dict) or raw.get("schema") != INDEX_SCHEMA:
            return {}
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return {}
        result: dict[str, EntryMetadata] = {}
        for key, item in entries.items():
            if isinstance(item, Mapping):
                result[str(key)] = EntryMetadata.from_dict(str(key), item)
        return result

    def _write_index_unlocked(self, entries: Mapping[str, EntryMetadata]) -> None:
        payload = {
            "schema": INDEX_SCHEMA,
            "home_scope": self._home_scope.home_scope,
            "service": self._home_scope.service_name,
            "entries": {k: v.to_dict() for k, v in sorted(entries.items())},
        }
        write_private_text(self._index_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")

    def _ensure_scope_persisted(self) -> None:
        if not self._scope_persisted and self._backend.backend_kind != "memory":
            persist_home_scope(self._secret_dir, self._home_scope)
            self._scope_persisted = True

    def _bump_generation(self) -> None:
        self._generation += 1
        self._known_cache = None

    def get_secret(
        self,
        scope_key: str,
        *,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> str | None:
        """Read the secret payload at ``scope_key``, or ``None`` if absent.

        ``min_ttl_s`` and ``resource_server`` are optional lifetime/audience hints
        reserved for future lease-capable backends; local backends ignore them.
        """
        _ = (min_ttl_s, resource_server)
        with self._thread_lock:
            return self._backend.get(scope_key)

    def set_secret(
        self,
        scope_key: str,
        value: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> CredentialLocationInfo:
        """Store ``value`` at ``scope_key`` and record non-secret metadata in ``index.json``."""
        if not scope_key:
            raise ValueError("scope_key must be non-empty")
        with self._thread_lock:
            self._ensure_scope_persisted()
            chunk_count = self._backend.set(scope_key, value)
            meta_map = dict(metadata) if metadata else {}
            entry = EntryMetadata(
                key=scope_key,
                backend=self._backend.backend_kind,
                label=str(meta_map.get("label") or ""),
                provider=str(meta_map.get("provider") or ""),
                account_id=str(meta_map.get("account_id") or ""),
                source_id=str(meta_map.get("source_id") or ""),
                export_class=_normalize_export_class(meta_map.get("export_class")),
                expires_at=(
                    float(meta_map["expires_at"])
                    if isinstance(meta_map.get("expires_at"), (int, float))
                    else None
                ),
                scopes=(
                    tuple(str(s) for s in meta_map["scopes"] if isinstance(s, str))
                    if isinstance(meta_map.get("scopes"), (list, tuple))
                    else ()
                ),
                chunk_count=chunk_count,
                updated_at=time.time(),
                extra=_sanitize_metadata_map(
                    meta_map.get("extra", {}) if isinstance(meta_map.get("extra"), Mapping) else {}
                ),
            )
            if self._backend.backend_kind != "memory":
                with self._index_file_lock():
                    index = self._read_index_unlocked()
                    index[scope_key] = entry
                    self._write_index_unlocked(index)
            else:
                if not hasattr(self, "_memory_index"):
                    self._memory_index: dict[str, EntryMetadata] = {}
                self._memory_index[scope_key] = entry

            self._bump_generation()
            return self.location_for(scope_key)

    def delete_secret(self, scope_key: str) -> bool:
        """Delete ``scope_key`` (including any chunks) and remove its ``index.json`` record."""
        with self._thread_lock:
            removed_secret = self._backend.delete(scope_key)
            removed_meta = self.delete_metadata(scope_key)
            self._bump_generation()
            return removed_secret or removed_meta

    def get_metadata(self, scope_key: str) -> EntryMetadata | None:
        """Return non-secret metadata for ``scope_key`` without touching the OS keyring."""
        return self.list_metadata().get(scope_key)

    def set_metadata(self, scope_key: str, metadata: Mapping[str, Any]) -> EntryMetadata:
        """Upsert non-secret metadata in ``index.json`` without writing a secret payload."""
        with self._thread_lock:
            self._ensure_scope_persisted()
            entry = EntryMetadata(
                key=scope_key,
                backend=self._backend.backend_kind,
                label=str(metadata.get("label") or ""),
                provider=str(metadata.get("provider") or ""),
                account_id=str(metadata.get("account_id") or ""),
                source_id=str(metadata.get("source_id") or ""),
                export_class=_normalize_export_class(metadata.get("export_class")),
                expires_at=(
                    float(metadata["expires_at"])
                    if isinstance(metadata.get("expires_at"), (int, float))
                    else None
                ),
                scopes=(
                    tuple(str(s) for s in metadata["scopes"] if isinstance(s, str))
                    if isinstance(metadata.get("scopes"), (list, tuple))
                    else ()
                ),
                chunk_count=int(metadata.get("chunk_count") or 1),
                updated_at=time.time(),
                extra=_sanitize_metadata_map(
                    metadata.get("extra", {}) if isinstance(metadata.get("extra"), Mapping) else {}
                ),
            )
            if self._backend.backend_kind != "memory":
                with self._index_file_lock():
                    index = self._read_index_unlocked()
                    index[scope_key] = entry
                    self._write_index_unlocked(index)
            else:
                if not hasattr(self, "_memory_index"):
                    self._memory_index = {}
                self._memory_index[scope_key] = entry
            return entry

    def delete_metadata(self, scope_key: str) -> bool:
        """Remove a non-secret metadata entry from ``index.json``."""
        with self._thread_lock:
            if self._backend.backend_kind == "memory":
                mem_idx = getattr(self, "_memory_index", {})
                return mem_idx.pop(scope_key, None) is not None
            if not self._index_path.exists():
                return False
            with self._index_file_lock():
                index = self._read_index_unlocked()
                if scope_key not in index:
                    return False
                del index[scope_key]
                self._write_index_unlocked(index)
                return True

    def list_metadata(self, prefix: str = "") -> dict[str, EntryMetadata]:
        """List non-secret metadata entries (optionally filtered by ``prefix``)."""
        with self._thread_lock:
            if self._backend.backend_kind == "memory":
                entries = dict(getattr(self, "_memory_index", {}))
            elif not self._index_path.exists():
                entries = {}
            else:
                with self._index_file_lock():
                    entries = self._read_index_unlocked()
            if not prefix:
                return entries
            return {k: v for k, v in entries.items() if k.startswith(prefix)}

    def posture(self) -> SecretStorePosture:
        """Return the current :class:`SecretStorePosture` for diagnostics, UI, and OTel."""
        return SecretStorePosture(
            active_backend=self._backend.backend_kind,
            store_label=self._backend.store_label,
            locked=self._backend.is_locked,
            policy_mode=effective_policy_mode(self._policy),
            policy_locked=self._policy_locked,
            host_reason=self._backend.host_reason,
            home_scope=self._home_scope.home_scope,
        )

    def can_set_up_encrypted_vault(self) -> bool:
        """Return ``True`` only when switching from the owner-only file to an encrypted vault is allowed."""
        return (
            self._backend.backend_kind == "owner_file"
            and effective_policy_mode(self._policy) != "os_required"
            and not self._policy_locked
            and not self._explicit_backend_override
        )

    def posture_dict(self) -> dict[str, Any]:
        """Serialize posture for HTTP/CLI consumers, including ``can_set_up_encrypted_vault``."""
        payload = self.posture().model_dump(mode="json")
        payload["can_set_up_encrypted_vault"] = self.can_set_up_encrypted_vault()
        return payload

    def setup_encrypted_vault(self, passphrase: str) -> dict[str, Any]:
        """Migrate an active owner-only file store into a new passphrase-encrypted vault.

        Creates ``vault.v2.enc``, copies every entry from ``vault.v2.json``, verifies
        read-back decryption of every entry, persists this home's ``encrypted_file``
        choice, updates ``index.json``, switches the active backend in-place (unlocked),
        and only then removes ``vault.v2.json``. Any error partway leaves
        ``vault.v2.json`` intact.
        """
        if not passphrase:
            raise ValueError("Vault passphrase must be non-empty")
        with self._thread_lock:
            kind = self._backend.backend_kind
            if kind == "os_keyring":
                raise SecretVaultConflictError(
                    "Active credential store is already the OS credential store."
                )
            if kind == "encrypted_file":
                raise SecretVaultConflictError(
                    "Active credential store is already an encrypted vault."
                )
            if (
                kind == "policy_blocked"
                or effective_policy_mode(self._policy) == "os_required"
                or self._policy_locked
            ):
                raise SecretVaultConflictError(
                    "Organization storage policy does not allow switching to an encrypted vault."
                )
            if not isinstance(self._backend, OwnerFileBackend):
                raise SecretVaultConflictError(
                    "Encrypted vault setup is only available when falling back to the owner-only file."
                )
            if self._explicit_backend_override:
                raise SecretVaultConflictError(
                    "CLIO_SECRET_STORE explicitly pins the active backend for this process."
                )

            old_backend = self._backend
            entries = old_backend.read_all()
            prior_pref = read_store_preference(self._secret_dir)
            new_backend = EncryptedFileBackend(
                self._secret_dir,
                env={},
                host_reason="configured_home_encrypted_file",
                scrypt_n=self._scrypt_n,
            )
            self._ensure_scope_persisted()
            new_backend.initialize_with_entries(passphrase, entries)
            try:
                write_store_preference(self._secret_dir, "encrypted_file")
                if self._index_path.exists():
                    with self._index_file_lock():
                        index = self._read_index_unlocked()
                        updated = {
                            k: (
                                replace(v, backend="encrypted_file")
                                if v.backend == "owner_file"
                                else v
                            )
                            for k, v in index.items()
                        }
                        self._write_index_unlocked(updated)
            except Exception:
                new_backend.reset()
                if prior_pref is None:
                    try:
                        delete_store_preference(self._secret_dir)
                    except OSError:
                        pass
                raise

            self._backend = new_backend
            old_backend.delete_file()
            self._bump_generation()
            return self.posture_dict()

    def reset_encrypted_vault(self) -> dict[str, Any]:
        """Delete the encrypted vault and all saved sign-ins for a forgotten passphrase.

        Fails closed: keeps this home configured for ``encrypted_file`` in the locked
        state and never falls back to plaintext ``owner_file`` on its own.
        """
        with self._thread_lock:
            if effective_policy_mode(self._policy) == "os_required":
                raise SecretVaultConflictError(
                    "Organization storage policy does not allow resetting an encrypted vault."
                )
            if not isinstance(self._backend, EncryptedFileBackend):
                raise SecretVaultConflictError("Active credential store is not an encrypted vault.")

            self._ensure_scope_persisted()
            # Keep the per-home encrypted_file preference on disk BEFORE deleting the
            # vault so restarts stay fail-closed (locked) and never fall back to plaintext.
            write_store_preference(self._secret_dir, "encrypted_file")
            self._backend.reset()

            # Clear all saved sign-in metadata and remove any stale plaintext vault file.
            if self._index_path.exists():
                with self._index_file_lock():
                    self._write_index_unlocked({})
            (self._secret_dir / OWNER_FILE_FILENAME).unlink(missing_ok=True)
            self._bump_generation()
            return self.posture_dict()

    def location_for(self, scope_key: str) -> CredentialLocationInfo:
        """Return non-secret provenance describing where ``scope_key`` lives."""
        detail = self._backend.host_reason
        return CredentialLocationInfo(
            backend=self._backend.backend_kind,
            store_label=self._backend.store_label,
            scope=scope_key,
            locked=self._backend.is_locked,
            policy_locked=self._policy_locked,
            detail=detail,
        )

    def env_credentials_allowed(self) -> bool:
        """Return whether this store's policy permits environment-supplied credentials."""
        return bool(self._policy.allow_env_credential_seeding)

    def environment_location(self, env_var: str, *, detail: str = "") -> CredentialLocationInfo:
        """Return non-secret provenance for a credential supplied by ``env_var``."""
        return CredentialLocationInfo(
            backend="environment",
            store_label=f"Environment ({env_var})",
            scope=env_var,
            locked=False,
            policy_locked=self._policy_locked,
            detail=detail,
        )

    def location_for_or_env(
        self,
        scope_key: str,
        *,
        env_var: str = "",
    ) -> CredentialLocationInfo:
        """Return ``environment`` provenance when ``env_var`` supplies the credential.

        When ``env_var`` is set in the environment but blocked by
        ``secrets.allow_env_credential_seeding=false``, falls back to the
        store's location with a non-secret detail explaining why the
        environment variable was ignored.
        """
        if env_var:
            if self._policy.allow_env_credential_seeding:
                return self.environment_location(env_var)
            base = self.location_for(scope_key)
            note = (
                f"Environment variable {env_var} ignored: "
                "environment credentials are disabled by policy."
            )
            detail = f"{base.detail}; {note}" if base.detail else note
            return base.model_copy(update={"detail": detail})
        return self.location_for(scope_key)

    def unlock(self, passphrase: str) -> SecretStorePosture:
        """Unlock an encrypted file vault with ``passphrase`` and return updated posture."""
        with self._thread_lock:
            self._backend.unlock(passphrase)
            self._bump_generation()
            return self.posture()

    def lock(self) -> None:
        """Lock an encrypted file vault and discard cached secret values."""
        with self._thread_lock:
            self._backend.lock()
            self._bump_generation()

    def known_secret_values(self) -> set[str]:
        """Return all active secret values (cached by store generation) for redaction.

        Never raises if the vault is locked or policy-blocked.
        """
        with self._thread_lock:
            if self._backend.backend_kind == "policy_blocked" or self._backend.is_locked:
                return set()
            if self._known_cache is not None and self._known_cache[0] == self._generation:
                return set(self._known_cache[1])

            keys = set(self.list_metadata().keys())
            try:
                keys.update(self._backend.stored_keys())
            except Exception as exc:  # noqa: BLE001
                logger.debug("secret_store_list_keys_failed error=%s", type(exc).__name__)

            values: set[str] = set()
            for key in sorted(keys):
                try:
                    raw = self._backend.get(key)
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "secret_store_redaction_read_failed key=%s error=%s",
                        key,
                        type(exc).__name__,
                    )
                    continue
                if raw:
                    values.update(extract_secret_strings(raw))

            self._known_cache = (self._generation, values)
            return set(values)

    def purge_namespace(self) -> int:
        """Delete every secret owned by this ``home_scope`` and remove store metadata files."""
        with self._thread_lock:
            keys = set(self.list_metadata().keys())
            if not self._backend.is_locked and self._backend.backend_kind != "policy_blocked":
                try:
                    keys.update(self._backend.stored_keys())
                except Exception:  # noqa: BLE001
                    pass

            deleted = 0
            if self._backend.backend_kind != "policy_blocked" and not self._backend.is_locked:
                for key in sorted(keys):
                    try:
                        if self._backend.delete(key):
                            deleted += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "secret_store_purge_key_failed key=%s error=%s",
                            key,
                            type(exc).__name__,
                        )

            if self._backend.backend_kind == "memory":
                if hasattr(self, "_memory_index"):
                    self._memory_index.clear()
            else:
                for filename in (
                    INDEX_FILENAME,
                    OWNER_FILE_FILENAME,
                    ENCRYPTED_VAULT_FILENAME,
                    STORE_PREFERENCE_FILENAME,
                    HOME_SCOPE_FILE,
                    "migration_receipt.json",
                ):
                    candidate = self._secret_dir / filename
                    try:
                        candidate.unlink(missing_ok=True)
                    except OSError as exc:
                        logger.warning(
                            "secret_store_purge_file_failed path=%s error=%s",
                            candidate,
                            exc,
                        )
                self._scope_persisted = False

            self._bump_generation()
            return deleted


_singleton_lock = threading.RLock()
_singleton_store: SecretStore | None = None
_singleton_key: tuple[str, str, bool, str] | None = None
_policy_resolver: Any = None


def register_policy_resolver(resolver: Any) -> None:
    """Register a callable returning ``(SecretStoragePolicy, policy_locked)``."""
    global _policy_resolver
    with _singleton_lock:
        _policy_resolver = resolver


def runtime_health_posture(posture: SecretStorePosture) -> Literal["healthy", "degraded", "error"]:
    """Map a :class:`SecretStorePosture` to a ``clio_schemas.telemetry.RuntimePosture``."""
    if posture.active_backend == "policy_blocked":
        return "error"
    if posture.active_backend == "os_keyring":
        return "healthy"
    if posture.active_backend == "encrypted_file":
        return "healthy" if not posture.locked else "degraded"
    return "degraded"


def _resolve_active_policy(
    policy: SecretStoragePolicy | None,
    policy_locked: bool | None,
) -> tuple[SecretStoragePolicy, bool]:
    if policy is not None:
        return policy, bool(policy_locked)
    resolver = _policy_resolver
    if resolver is None:
        try:
            from clio_agent.policy.loader import active_secret_storage_policy  # noqa: PLC0415

            resolver = active_secret_storage_policy
        except Exception:  # noqa: BLE001
            return SecretStoragePolicy(), bool(policy_locked)
    try:
        resolved_policy, resolved_locked = resolver()
        return (
            resolved_policy,
            bool(policy_locked) if policy_locked is not None else bool(resolved_locked),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("secret_store_policy_resolver_failed error=%s", exc)
        return SecretStoragePolicy(), bool(policy_locked)


def env_credentials_allowed() -> bool:
    """Return whether the active secret-storage policy permits environment credentials."""
    policy, _ = _resolve_active_policy(None, None)
    return bool(policy.allow_env_credential_seeding)


def get_secret_store(
    *,
    secret_dir: Path | None = None,
    policy: SecretStoragePolicy | None = None,
    policy_locked: bool | None = None,
    override: str | None = None,
) -> SecretStore:
    """Return the process-wide :class:`SecretStore` for the resolved home and policy."""
    global _singleton_store, _singleton_key
    target_dir = (secret_dir or paths.secret_store_dir()).expanduser().resolve()
    eff_policy, eff_locked = _resolve_active_policy(policy, policy_locked)
    cache_key = (
        str(target_dir),
        eff_policy.model_dump_json(),
        eff_locked,
        override if override is not None else "",
    )
    with _singleton_lock:
        if _singleton_store is not None and _singleton_key == cache_key:
            return _singleton_store
        store = SecretStore(
            secret_dir=target_dir,
            policy=eff_policy,
            policy_locked=eff_locked,
            override=override,
        )
        _singleton_store = store
        _singleton_key = cache_key
        return store


def reset_secret_store() -> None:
    """Clear the cached process-wide :class:`SecretStore` singleton (policy reload / tests)."""
    global _singleton_store, _singleton_key
    with _singleton_lock:
        if _singleton_store is not None:
            _singleton_store.lock()
        _singleton_store = None
        _singleton_key = None
