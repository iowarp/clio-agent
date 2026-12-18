"""Persist short-lived OAuth pending sign-in flows across server restarts.

PKCE verifiers, CSRF states, and device codes are stored in ``SecretStore`` under
``storage-pending/<flow_id>`` with ``export_class="never"`` and an empty
``provider`` metadata field so grant-issuer fallback lookups never mistake an
in-progress sign-in for a completed provider credential. Non-secret flow metadata
lives in ``index.json`` so expiry/owner cleanup never prompts the OS keychain.
"""

from __future__ import annotations

import json
import time
from typing import Any

from clio_agent.gact.storage.github_oauth import DeviceAuthorization
from clio_agent.gact.storage.ndp_oauth import NDPDevice
from clio_agent.gact.storage.oauth_application import OAuthApplication, PendingSignIn
from clio_agent.secrets import (
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
)

PENDING_PREFIX = "storage-pending/"


def scope_key(flow_id: str) -> str:
    """Return the SecretStore key for ``flow_id``."""
    return f"{PENDING_PREFIX}{flow_id}"


def save(store: SecretStore, flow_id: str, pending: PendingSignIn) -> None:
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

    store.set_secret(
        scope_key(flow_id),
        json.dumps(secret_payload, separators=(",", ":"), sort_keys=True),
        metadata={
            # Empty provider prevents LocalGrantIssuer fallback matching pending flows.
            "provider": "",
            "source_id": pending.source_id,
            "export_class": "never",
            "expires_at": float(pending.expires_at),
            "label": f"Pending sign-in ({pending.app.provider})",
            "extra": extra,
        },
    )


def load(store: SecretStore, flow_id: str) -> PendingSignIn | None:
    """Restore ``PendingSignIn`` for ``flow_id`` from ``SecretStore``, or ``None``."""
    key = scope_key(flow_id)
    meta = store.list_metadata(key).get(key)
    if meta is None or not isinstance(meta.extra, dict):
        return None
    try:
        raw = store.get_secret(key)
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

    extra = meta.extra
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


def delete(store: SecretStore, flow_id: str) -> None:
    """Remove a persisted pending sign-in entry if present."""
    store.delete_secret(scope_key(flow_id))


def purge(
    store: SecretStore,
    *,
    now: float | None = None,
    source_id: str | None = None,
    owner: tuple[str, str, str, str] | None = None,
) -> list[str]:
    """Delete matching or expired pending flows using only non-secret metadata.

    Returns the remaining live ``flow_id``s persisted in ``store``.
    """
    cutoff = time.time() if now is None else now
    remaining: list[str] = []
    for key, meta in list(store.list_metadata(PENDING_PREFIX).items()):
        flow_id = key[len(PENDING_PREFIX) :]
        extra = meta.extra if isinstance(meta.extra, dict) else {}
        expires_at = float(extra.get("expires_at") or meta.expires_at or 0.0)
        entry_source = str(extra.get("source_id") or meta.source_id or "")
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
            store.delete_secret(key)
        else:
            remaining.append(flow_id)
    return remaining


__all__ = ["PENDING_PREFIX", "delete", "load", "purge", "save", "scope_key"]
