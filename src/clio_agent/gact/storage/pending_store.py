"""Persist short-lived OAuth pending sign-in flows across server restarts.

PKCE verifiers, CSRF states, and device codes are stored in the token vault
under named secrets ``storage-pending/<flow_id>`` (separate from provider
``Credential`` entries so in-progress sign-ins are never mistaken for completed
credentials). Non-secret flow metadata is indexed alongside the vault directory
so expiry/owner cleanup never prompts the OS keychain.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from clio_agent.gact.storage.github_oauth import DeviceAuthorization
from clio_agent.gact.storage.ndp_oauth import NDPDevice
from clio_agent.gact.storage.oauth_application import OAuthApplication, PendingSignIn
from clio_agent.vault import (
    SecretStoreBlockedError,
    SecretVaultLockedError,
    Vault,
)
from clio_agent.vault.paths_internal import atomic_write_text

PENDING_PREFIX = "storage-pending/"
_PENDING_INDEX_FILENAME = "storage_pending_index.json"


def scope_key(flow_id: str) -> str:
    """Return the vault named-secret key for ``flow_id``."""
    return f"{PENDING_PREFIX}{flow_id}"


def _index_path(vault: Vault) -> Path:
    return vault.directory / _PENDING_INDEX_FILENAME


def _read_index(vault: Vault) -> dict[str, dict[str, Any]]:
    path = _index_path(vault)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {k: v for k, v in loaded.items() if isinstance(k, str) and isinstance(v, dict)}


def _write_index(vault: Vault, index: dict[str, dict[str, Any]]) -> None:
    path = _index_path(vault)
    if not index:
        path.unlink(missing_ok=True)
        return
    atomic_write_text(path, json.dumps(index, indent=2, sort_keys=True) + "\n")


def save(vault: Vault, flow_id: str, pending: PendingSignIn) -> None:
    """Persist ``pending`` so a server restart does not invalidate an open sign-in."""
    secret_payload: dict[str, str] = {
        "state": pending.state,
        "verifier": pending.verifier,
    }
    if pending.app.client_secret:
        secret_payload["client_secret"] = pending.app.client_secret
    if pending.device is not None:
        secret_payload["device_code"] = pending.device.device_code

    extra: dict[str, Any] = {
        "source_id": pending.source_id,
        "principal": pending.principal,
        "clio_id": pending.clio_id,
        "host_id": pending.host_id,
        "root": pending.root,
        "mode": pending.mode,
        "pending_provider": pending.app.provider,
        "client_id": pending.app.client_id,
        "redirect_uri": pending.app.redirect_uri,
        "authorize_url": pending.app.authorize_url,
        "token_url": pending.app.token_url,
        "expires_at": float(pending.expires_at),
        "write_access": bool(pending.write_access),
        "declared_scopes": list(pending.declared_scopes),
    }
    if pending.device is not None:
        extra["device"] = {
            "kind": "ndp" if isinstance(pending.device, NDPDevice) else "github",
            "user_code": pending.device.user_code,
            "verification_uri": pending.device.verification_uri,
            "expires_at": float(pending.device.expires_at),
            "interval": int(pending.device.interval),
            "next_poll_at": float(pending.device.next_poll_at),
        }

    key = scope_key(flow_id)
    vault.set_secret(
        key,
        json.dumps(secret_payload, separators=(",", ":"), sort_keys=True),
    )
    index = _read_index(vault)
    index[key] = extra
    _write_index(vault, index)


def load(vault: Vault, flow_id: str) -> PendingSignIn | None:
    """Restore ``PendingSignIn`` for ``flow_id`` from ``vault``, or ``None``."""
    key = scope_key(flow_id)
    extra = _read_index(vault).get(key)
    if not isinstance(extra, dict):
        return None
    try:
        raw = vault.secret(key)
    except (SecretStoreBlockedError, SecretVaultLockedError):
        return None
    if not raw:
        return None
    try:
        secret_payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(secret_payload, dict):
        return None

    provider = str(extra.get("pending_provider") or "")
    state = str(secret_payload.get("state") or "")
    verifier = str(secret_payload.get("verifier") or "")
    if not provider or not state or not verifier:
        return None

    app = OAuthApplication(
        provider=provider,
        client_id=str(extra.get("client_id") or ""),
        redirect_uri=str(extra.get("redirect_uri") or ""),
        authorize_url=str(extra.get("authorize_url") or ""),
        token_url=str(extra.get("token_url") or ""),
        client_secret=str(secret_payload.get("client_secret") or ""),
    )

    device: DeviceAuthorization | None = None
    device_raw = extra.get("device")
    if isinstance(device_raw, dict):
        device_code = str(secret_payload.get("device_code") or "")
        if not device_code:
            return None
        cls = NDPDevice if device_raw.get("kind") == "ndp" else DeviceAuthorization
        device = cls(
            device_code=device_code,
            user_code=str(device_raw.get("user_code") or ""),
            verification_uri=str(device_raw.get("verification_uri") or ""),
            expires_at=float(device_raw.get("expires_at") or 0.0),
            interval=int(device_raw.get("interval") or 5),
            next_poll_at=float(device_raw.get("next_poll_at") or 0.0),
        )

    scopes_raw = extra.get("declared_scopes")
    declared_scopes = (
        tuple(str(item) for item in scopes_raw if isinstance(item, str))
        if isinstance(scopes_raw, list)
        else ()
    )
    return PendingSignIn(
        source_id=str(extra.get("source_id") or ""),
        principal=str(extra.get("principal") or ""),
        clio_id=str(extra.get("clio_id") or ""),
        host_id=str(extra.get("host_id") or ""),
        root=str(extra.get("root") or ""),
        mode=str(extra.get("mode") or ""),
        app=app,
        state=state,
        verifier=verifier,
        expires_at=float(extra.get("expires_at") or 0.0),
        device=device,
        write_access=bool(extra.get("write_access", False)),
        declared_scopes=declared_scopes,
    )


def delete(vault: Vault, flow_id: str) -> None:
    """Remove a persisted pending sign-in entry if present."""
    key = scope_key(flow_id)
    vault.delete_secret(key)
    index = _read_index(vault)
    if key in index:
        index.pop(key, None)
        _write_index(vault, index)


def purge(
    vault: Vault,
    *,
    now: float | None = None,
    source_id: str | None = None,
    owner: tuple[str, str, str, str] | None = None,
) -> list[str]:
    """Delete matching or expired pending flows using only non-secret metadata.

    Returns the remaining live ``flow_id``s persisted in ``vault``.
    """
    cutoff = time.time() if now is None else now
    index = _read_index(vault)
    changed = False
    remaining: list[str] = []
    for key, extra in list(index.items()):
        if not key.startswith(PENDING_PREFIX):
            continue
        flow_id = key[len(PENDING_PREFIX) :]
        expires_at = float(extra.get("expires_at") or 0.0)
        entry_source = str(extra.get("source_id") or "")
        entry_owner = (
            str(extra.get("principal") or ""),
            str(extra.get("clio_id") or ""),
            str(extra.get("host_id") or ""),
            str(extra.get("pending_provider") or ""),
        )
        expired = expires_at <= cutoff
        matches_source = source_id is not None and entry_source == source_id
        matches_owner = owner is not None and entry_owner == owner
        if expired or matches_source or matches_owner:
            vault.delete_secret(key)
            index.pop(key, None)
            changed = True
        else:
            remaining.append(flow_id)
    if changed:
        _write_index(vault, index)
    return remaining


__all__ = ["PENDING_PREFIX", "delete", "load", "purge", "save", "scope_key"]
