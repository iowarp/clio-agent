"""Self-contained secret storage package for CLIO Agent.

Zero imports from ``gact``, ``providers``, ``tools``, or ``arc``. Provides one
deterministic credential store across Windows, macOS, and Linux backed by
native OS keyrings (with two-phase UTF-16 chunking), passphrase-encrypted
``Scrypt + AES-256-GCM`` vaults, or owner-only files with Windows NTFS DACLs.
"""

from __future__ import annotations

from clio_schemas.secret_storage import (
    CredentialLocationInfo,
    RevocationOutcome,
    RevocationStatus,
    SecretBackendKind,
    SecretStorageMode,
    SecretStoragePolicy,
    SecretStorePosture,
)

from clio_agent.secrets.backends import (
    BackendProbeResult,
    EncryptedFileBackend,
    MemorySecretBackend,
    OSKeyringBackend,
    OwnerFileBackend,
    PolicyBlockedBackend,
    SecretStoreBlockedError,
    effective_policy_mode,
    probe_os_keyring,
    resolve_backend,
)
from clio_agent.secrets.chunking import (
    CHUNKED_PREFIX,
    INLINE_PREFIX,
    MAX_CHUNK_UTF16_UNITS,
    MAX_CHUNKS,
    SecretChunkCorruptedError,
    delete_chunked,
    parse_chunked_manifest,
    read_chunked,
    split_utf16_chunks,
    utf16_len,
    write_chunked,
)
from clio_agent.secrets.encrypted_vault import (
    ENCRYPTED_VAULT_FILENAME,
    ENCRYPTED_VAULT_SCHEMA,
    EncryptedVault,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    SecretVaultTamperedError,
)
from clio_agent.secrets.migration import (
    MIGRATION_RECEIPT_FILENAME,
    NON_SECRET_HTTP_HEADERS,
    MigrationReport,
    migrate_legacy_secrets,
)
from clio_agent.secrets.protocol import (
    INDEX_FILENAME,
    EntryMetadata,
    ExportClass,
    SecretStore,
    SecretStoreProtocol,
    env_credentials_allowed,
    extract_secret_strings,
    get_secret_store,
    register_policy_resolver,
    reset_secret_store,
    runtime_health_posture,
)
from clio_agent.secrets.revocation import (
    revoke_github_token,
    revoke_globus_bundle,
    revoke_google_token,
    revoke_oidc_token,
    revoke_provider_tokens,
)
from clio_agent.secrets.scoping import (
    DEFAULT_SERVICE,
    HomeScope,
    persist_home_scope,
    resolve_home_scope,
)
from clio_agent.secrets.windows_acl import (
    ensure_private_dir,
    ensure_private_file,
    read_private_text,
    restrict_to_current_user,
    write_private_text,
)

__all__ = [
    "CHUNKED_PREFIX",
    "DEFAULT_SERVICE",
    "ENCRYPTED_VAULT_FILENAME",
    "ENCRYPTED_VAULT_SCHEMA",
    "INDEX_FILENAME",
    "INLINE_PREFIX",
    "MAX_CHUNKS",
    "MAX_CHUNK_UTF16_UNITS",
    "MIGRATION_RECEIPT_FILENAME",
    "NON_SECRET_HTTP_HEADERS",
    "BackendProbeResult",
    "CredentialLocationInfo",
    "EncryptedFileBackend",
    "EncryptedVault",
    "EntryMetadata",
    "ExportClass",
    "HomeScope",
    "MemorySecretBackend",
    "MigrationReport",
    "OSKeyringBackend",
    "OwnerFileBackend",
    "PolicyBlockedBackend",
    "RevocationOutcome",
    "RevocationStatus",
    "SecretBackendKind",
    "SecretChunkCorruptedError",
    "SecretStorageMode",
    "SecretStoragePolicy",
    "SecretStore",
    "SecretStoreBlockedError",
    "SecretStorePosture",
    "SecretStoreProtocol",
    "SecretVaultInvalidPassphraseError",
    "SecretVaultLockedError",
    "SecretVaultTamperedError",
    "delete_chunked",
    "effective_policy_mode",
    "ensure_private_dir",
    "ensure_private_file",
    "env_credentials_allowed",
    "extract_secret_strings",
    "get_secret_store",
    "migrate_legacy_secrets",
    "parse_chunked_manifest",
    "persist_home_scope",
    "probe_os_keyring",
    "read_chunked",
    "read_private_text",
    "register_policy_resolver",
    "reset_secret_store",
    "resolve_backend",
    "resolve_home_scope",
    "restrict_to_current_user",
    "revoke_github_token",
    "revoke_globus_bundle",
    "revoke_google_token",
    "revoke_oidc_token",
    "revoke_provider_tokens",
    "runtime_health_posture",
    "split_utf16_chunks",
    "utf16_len",
    "write_chunked",
    "write_private_text",
]
