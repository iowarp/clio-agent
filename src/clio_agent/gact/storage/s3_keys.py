"""S3 access keys, kept in :class:`StorageAuth`'s ``SecretStore``.

A key pair is stored once, when an S3 source that uses keys is created, under its own
scope key (``storage-s3/<source_id>``) and bound to that source's owner, root and mode
(the same binding SFTP credentials use), so it cannot be reused by another source. It is
read only to build the source's host-side S3 client and is removed when the source is
disconnected.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from clio_schemas.secret_storage import CredentialLocationInfo

from clio_agent.gact.storage.models import S3Credentials, SourceRecord
from clio_agent.secrets import SecretStoreBlockedError, SecretVaultLockedError

if TYPE_CHECKING:
    from clio_agent.gact.storage.auth import StorageAuth

#: Legacy vault key prefix retained for compatibility; canonical SecretStore prefix is ``storage-s3/``.
PREFIX = "s3-keys:"
_SCOPE_PREFIX = "storage-s3/"


def _scope_key(source_id: str) -> str:
    return f"{_SCOPE_PREFIX}{source_id}"


def _load(auth: StorageAuth, source_id: str) -> dict[str, Any] | None:
    from clio_agent.grants import get_local_issuer  # noqa: PLC0415

    store = auth.secret_store()
    try:
        raw = get_local_issuer(store).acquire_local_secret(
            "s3",
            secret_key=_scope_key(source_id),
            resource=f"s3:{source_id}",
        )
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
    """Store ``credentials`` for ``record`` in ``SecretStore``."""
    if record.source.provider != "s3" or record.configuration.s3_access != "keys":
        raise ValueError("Access keys apply only to an S3 source that uses keys")
    key_id = credentials.access_key_id.get_secret_value().strip()
    secret = credentials.secret_access_key.get_secret_value().strip()
    if not key_id or not secret:
        raise ValueError("Enter both the access key ID and the secret access key")
    source = record.source
    entry: dict[str, Any] = {
        "principal": record.principal,
        "clio_id": source.owner.clio_id,
        "host_id": source.owner.host_id,
        "provider": source.provider,
        "root": source.root,
        "mode": source.mode,
        "access_key_id": key_id,
        "secret_access_key": secret,
    }
    with auth._lock:
        auth.secret_store().set_secret(
            _scope_key(source.id),
            json.dumps(entry, separators=(",", ":"), sort_keys=True),
            metadata={
                "provider": "s3",
                "source_id": source.id,
                "export_class": "static_secret",
                "label": f"S3 key ({source.id})",
                "extra": {
                    "principal": record.principal,
                    "clio_id": source.owner.clio_id,
                    "host_id": source.owner.host_id,
                    "provider": source.provider,
                    "root": source.root,
                    "mode": source.mode,
                },
            },
        )


def keys(auth: StorageAuth, record: SourceRecord) -> tuple[str, str] | None:
    """The key pair for ``record``'s S3 client; ``None`` for anonymous or profile access."""
    if record.configuration.s3_access != "keys":
        return None
    with auth._lock:
        stored = _load(auth, record.source.id)
    if not stored or not auth._matches(stored, record):
        raise PermissionError("Enter the access key for this S3 source again")
    return str(stored["access_key_id"]), str(stored["secret_access_key"])


def connected(auth: StorageAuth, record: SourceRecord) -> bool:
    """Usable access: always for anonymous and profile sources, else a bound key pair."""
    if record.configuration.s3_access != "keys":
        return record.connected
    with auth._lock:
        meta = auth.secret_store().get_metadata(_scope_key(record.source.id))
        if meta is not None and meta.extra and auth._matches(meta.extra, record):
            return True
        stored = _load(auth, record.source.id)
    return bool(stored and auth._matches(stored, record))


def forget(auth: StorageAuth, source_id: str) -> None:
    """Remove a source's key pair (called with the auth lock held)."""
    auth.secret_store().delete_secret(_scope_key(source_id))


def location(auth: StorageAuth, source_id: str) -> CredentialLocationInfo:
    """Return non-secret provenance describing where ``source_id``'s S3 key lives."""
    return auth.secret_store().location_for(_scope_key(source_id))
