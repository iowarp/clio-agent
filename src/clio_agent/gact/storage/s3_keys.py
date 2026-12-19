"""S3 access keys, kept in :class:`StorageAuth`'s token vault.

A key pair is stored once, when an S3 source that uses keys is created, as a
``Credential`` entry (``s3/<source_id>``) bound via metadata to that source's
owner, root and mode (the same binding SFTP credentials use), so it cannot be
reused by another source. It is read only to build the source's host-side S3
client and is removed when the source is disconnected.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from clio_schemas.secret_storage import CredentialLocationInfo
from clio_schemas.vault import (
    Credential,
    KeyPair,
    SignedInOrigin,
    Upkeep,
    VaultError,
)

from clio_agent.gact.storage.models import S3Credentials, SourceRecord
from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError

if TYPE_CHECKING:
    from clio_agent.gact.storage.auth import StorageAuth

#: Legacy vault key prefix retained for compatibility; canonical vault entry id is ``s3/<source_id>``.
PREFIX = "s3-keys:"
_SCOPE_PREFIX = "storage-s3/"


def _scope_key(source_id: str) -> str:
    return f"{_SCOPE_PREFIX}{source_id}"


def _entry_id(source_id: str) -> str:
    return f"s3/{source_id}"


def _load(auth: StorageAuth, source_id: str) -> dict[str, Any] | None:
    vault = auth.vault()
    try:
        cred = vault.get("s3", account=source_id)
    except (VaultError, SecretStoreBlockedError, SecretVaultLockedError):
        cred = None
    if cred is not None and isinstance(cred.secret, KeyPair):
        entry: dict[str, Any] = dict(cred.metadata)
        entry["access_key_id"] = cred.secret.access_key_id
        entry["secret_access_key"] = cred.secret.secret_access_key
        return entry
    try:
        raw = vault.secret(_scope_key(source_id))
    except (SecretStoreBlockedError, SecretVaultLockedError):
        return None
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
    except ValueError:
        return None
    return loaded if isinstance(loaded, dict) else None


def save(auth: StorageAuth, record: SourceRecord, credentials: S3Credentials) -> None:
    """Store ``credentials`` for ``record`` in the token vault."""
    if record.source.provider != "s3" or record.configuration.s3_access != "keys":
        raise ValueError("Access keys apply only to an S3 source that uses keys")
    key_id = credentials.access_key_id.get_secret_value().strip()
    secret = credentials.secret_access_key.get_secret_value().strip()
    if not key_id or not secret:
        raise ValueError("Enter both the access key ID and the secret access key")
    source = record.source
    cred = Credential(
        id=_entry_id(source.id),
        provider="s3",
        kind="key_pair",
        account=source.id,
        secret=KeyPair(
            access_key_id=key_id,
            secret_access_key=secret,
        ),
        upkeep=Upkeep.NOTHING,
        origin=SignedInOrigin(),
        updated_at=datetime.now(UTC),
        metadata={
            "principal": str(record.principal),
            "clio_id": str(source.owner.clio_id),
            "host_id": str(source.owner.host_id),
            "provider": str(source.provider),
            "root": str(source.root),
            "mode": str(source.mode),
        },
    )
    with auth._lock:
        auth.vault().put(cred)


def keys(auth: StorageAuth, record: SourceRecord) -> tuple[str, str] | None:
    """The key pair for ``record``'s S3 client; ``None`` for anonymous or profile access."""
    if record.configuration.s3_access != "keys":
        return None
    with auth._lock:
        stored = _load(auth, record.source.id)
        if stored and auth._matches(stored, record):
            return str(stored["access_key_id"]), str(stored["secret_access_key"])
        vault = auth.vault()
        if vault.identity.role == "site":
            try:
                cred = vault.get("s3")
            except (VaultError, SecretStoreBlockedError, SecretVaultLockedError) as exc:
                raise PermissionError(str(exc)) from exc
            if isinstance(cred.secret, KeyPair):
                return cred.secret.access_key_id, cred.secret.secret_access_key
    raise PermissionError("Enter the access key for this S3 source again")


def connected(auth: StorageAuth, record: SourceRecord) -> bool:
    """Usable access: always for anonymous and profile sources, else a bound key pair."""
    if record.configuration.s3_access != "keys":
        return record.connected
    with auth._lock:
        vault = auth.vault()
        if vault.identity.role == "site":
            return bool(vault.list(provider="s3"))
        stored = _load(auth, record.source.id)
    return bool(stored and auth._matches(stored, record))


def forget(auth: StorageAuth, source_id: str) -> None:
    """Remove a source's key pair (called with the auth lock held)."""
    vault = auth.vault()
    vault.store.delete_entry_raw(_entry_id(source_id))
    vault.delete_secret(_scope_key(source_id))


def location(auth: StorageAuth, source_id: str) -> CredentialLocationInfo:
    """Return non-secret provenance describing where ``source_id``'s S3 key lives."""
    vault = auth.vault()
    target_id = _entry_id(source_id)
    for info in vault.list(provider="s3"):
        if info.id == target_id and info.location is not None:
            return info.location
    posture = vault.posture()
    has_secret = False
    try:
        has_secret = vault.secret(_scope_key(source_id)) is not None
    except Exception:  # noqa: BLE001
        has_secret = False
    return CredentialLocationInfo(
        backend=posture.active_backend,
        store_label=posture.store_label,
        scope=target_id,
        locked=posture.locked,
        policy_locked=posture.policy_locked,
        detail=posture.host_reason if posture.active_backend == "policy_blocked" else "",
        swarm=vault.credential_swarm_info("s3", kind="key_pair", signed_in=has_secret),
    )
