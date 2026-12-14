"""Upstream OAuth token revocation helpers with bounded 5 s timeout.

Every helper returns a :class:`clio_schemas.secret_storage.RevocationOutcome` and
never raises on network failure so local sign-out purge always completes.
"""

from __future__ import annotations

import logging
import ssl
from collections.abc import Mapping
from typing import Any

import httpx
from clio_schemas.secret_storage import RevocationOutcome

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_REVOKE_TIMEOUT_S",
    "GLOBUS_REVOKE_URL",
    "GOOGLE_REVOKE_URL",
    "revoke_github_token",
    "revoke_globus_bundle",
    "revoke_google_token",
    "revoke_oidc_token",
    "revoke_provider_tokens",
]

DEFAULT_REVOKE_TIMEOUT_S = 5.0
GLOBUS_REVOKE_URL = "https://auth.globus.org/v2/oauth2/token/revoke"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"


def _collect_globus_tokens(bundle: Mapping[str, Any]) -> list[str]:
    """Collect refresh, access, and all child collection/scope tokens in deterministic order."""
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, str):
            trimmed = val.strip()
            if trimmed and trimmed not in seen:
                seen.add(trimmed)
                tokens.append(trimmed)

    _add(bundle.get("refresh_token"))
    _add(bundle.get("access_token"))

    for map_key in ("collection_tokens", "scope_tokens"):
        nested = bundle.get(map_key)
        if not isinstance(nested, Mapping):
            continue
        for item in nested.values():
            if isinstance(item, str):
                _add(item)
            elif isinstance(item, Mapping):
                _add(item.get("refresh_token"))
                _add(item.get("access_token"))
    return tokens


def revoke_globus_bundle(
    token_bundle: Mapping[str, Any],
    *,
    client_id: str,
    client_secret: str | None = None,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    http_client: httpx.Client | None = None,
    revoke_url: str = GLOBUS_REVOKE_URL,
) -> RevocationOutcome:
    """Revoke every token in a Globus bundle via RFC 7009 (including child tokens)."""
    tokens = _collect_globus_tokens(token_bundle)
    if not tokens:
        return RevocationOutcome(
            provider="globus",
            status="revoked",
            local_purged=True,
            tokens_revoked=0,
            detail="no_tokens_present",
        )

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_s)
    revoked = 0
    errors: list[str] = []
    try:
        for tok in tokens:
            try:
                data = {"token": tok}
                if client_secret:
                    resp = client.post(
                        revoke_url,
                        data=data,
                        auth=(client_id, client_secret),
                        timeout=timeout_s,
                    )
                else:
                    data["client_id"] = client_id
                    resp = client.post(revoke_url, data=data, timeout=timeout_s)
                if 200 <= resp.status_code < 300:
                    revoked += 1
                else:
                    errors.append(f"http_{resp.status_code}")
            except httpx.HTTPError as exc:
                errors.append(type(exc).__name__)
    finally:
        if owns_client:
            client.close()

    if errors:
        logger.warning(
            "globus_revoke_partial revoked=%d total=%d errors=%s",
            revoked,
            len(tokens),
            ",".join(errors[:5]),
        )
        return RevocationOutcome(
            provider="globus",
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=revoked,
            detail=f"revoked {revoked}/{len(tokens)} tokens ({errors[0]})",
        )
    return RevocationOutcome(
        provider="globus",
        status="revoked",
        local_purged=True,
        tokens_revoked=revoked,
    )


def revoke_google_token(
    token_bundle: Mapping[str, Any],
    *,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    http_client: httpx.Client | None = None,
    revoke_url: str = GOOGLE_REVOKE_URL,
) -> RevocationOutcome:
    """Revoke a Google OAuth grant (preferring refresh_token, which invalidates all access)."""
    token = str(token_bundle.get("refresh_token") or token_bundle.get("access_token") or "").strip()
    if not token:
        return RevocationOutcome(
            provider="google_drive",
            status="revoked",
            local_purged=True,
            tokens_revoked=0,
            detail="no_tokens_present",
        )

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_s)
    try:
        resp = client.post(revoke_url, data={"token": token}, timeout=timeout_s)
        if 200 <= resp.status_code < 300:
            return RevocationOutcome(
                provider="google_drive",
                status="revoked",
                local_purged=True,
                tokens_revoked=1,
            )
        return RevocationOutcome(
            provider="google_drive",
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            detail=f"http_{resp.status_code}",
        )
    except httpx.HTTPError as exc:
        return RevocationOutcome(
            provider="google_drive",
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            detail=type(exc).__name__,
        )
    finally:
        if owns_client:
            client.close()


def revoke_oidc_token(
    token_bundle: Mapping[str, Any],
    *,
    provider: str,
    revocation_endpoint: str,
    client_id: str,
    client_secret: str | None = None,
    verify: bool | ssl.SSLContext = True,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    http_client: httpx.Client | None = None,
) -> RevocationOutcome:
    """Revoke an OIDC / Keycloak / NDP token pair via RFC 7009."""
    tokens: list[tuple[str, str]] = []
    for hint, key in (("refresh_token", "refresh_token"), ("access_token", "access_token")):
        val = token_bundle.get(key)
        if isinstance(val, str) and val.strip():
            tokens.append((hint, val.strip()))
    if not tokens:
        return RevocationOutcome(
            provider=provider,
            status="revoked",
            local_purged=True,
            tokens_revoked=0,
            detail="no_tokens_present",
        )

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_s, verify=verify)
    revoked = 0
    errors: list[str] = []
    try:
        for hint, tok in tokens:
            data: dict[str, str] = {
                "client_id": client_id,
                "token": tok,
                "token_type_hint": hint,
            }
            if client_secret:
                data["client_secret"] = client_secret
            try:
                resp = client.post(revocation_endpoint, data=data, timeout=timeout_s)
                if 200 <= resp.status_code < 300:
                    revoked += 1
                else:
                    errors.append(f"http_{resp.status_code}")
            except httpx.HTTPError as exc:
                errors.append(type(exc).__name__)
    finally:
        if owns_client:
            client.close()

    if errors:
        return RevocationOutcome(
            provider=provider,
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=revoked,
            detail=f"revoked {revoked}/{len(tokens)} tokens ({errors[0]})",
        )
    return RevocationOutcome(
        provider=provider,
        status="revoked",
        local_purged=True,
        tokens_revoked=revoked,
    )


def revoke_github_token(
    token_bundle: Mapping[str, Any],
    *,
    client_id: str,
    client_secret: str | None = None,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    http_client: httpx.Client | None = None,
) -> RevocationOutcome:
    """Revoke a GitHub OAuth token when confidential credentials exist, else return manage URL."""
    manage_url = f"https://github.com/settings/connections/applications/{client_id}"
    if not client_secret:
        return RevocationOutcome(
            provider="github",
            status="local_purged_public_client",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail="GitHub public device-flow client has no unauthenticated revoke endpoint",
        )

    access_token = str(token_bundle.get("access_token") or "").strip()
    if not access_token:
        return RevocationOutcome(
            provider="github",
            status="revoked",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail="no_tokens_present",
        )

    url = f"https://api.github.com/applications/{client_id}/token"
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout_s)
    try:
        resp = client.request(
            "DELETE",
            url,
            auth=(client_id, client_secret),
            headers={"Accept": "application/vnd.github+json"},
            json={"access_token": access_token},
            timeout=timeout_s,
        )
        if resp.status_code in {204, 200, 404}:
            return RevocationOutcome(
                provider="github",
                status="revoked",
                local_purged=True,
                tokens_revoked=1,
                manage_url=manage_url,
            )
        return RevocationOutcome(
            provider="github",
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail=f"http_{resp.status_code}",
        )
    except httpx.HTTPError as exc:
        return RevocationOutcome(
            provider="github",
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail=type(exc).__name__,
        )
    finally:
        if owns_client:
            client.close()


def revoke_provider_tokens(
    provider: str,
    token_bundle: Mapping[str, Any],
    *,
    client_id: str = "",
    client_secret: str | None = None,
    revocation_endpoint: str = "",
    verify: bool | ssl.SSLContext = True,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    http_client: httpx.Client | None = None,
) -> RevocationOutcome:
    """Dispatch upstream revocation by provider identifier."""
    normalized = provider.strip().lower()
    if normalized == "globus":
        return revoke_globus_bundle(
            token_bundle,
            client_id=client_id,
            client_secret=client_secret,
            timeout_s=timeout_s,
            http_client=http_client,
        )
    if normalized == "google_drive":
        return revoke_google_token(
            token_bundle,
            timeout_s=timeout_s,
            http_client=http_client,
        )
    if normalized == "github":
        return revoke_github_token(
            token_bundle,
            client_id=client_id,
            client_secret=client_secret,
            timeout_s=timeout_s,
            http_client=http_client,
        )
    if revocation_endpoint:
        return revoke_oidc_token(
            token_bundle,
            provider=normalized or "oidc",
            revocation_endpoint=revocation_endpoint,
            client_id=client_id,
            client_secret=client_secret,
            verify=verify,
            timeout_s=timeout_s,
            http_client=http_client,
        )
    return RevocationOutcome(
        provider=normalized or "unknown",
        status="local_purged_public_client",
        local_purged=True,
        tokens_revoked=0,
        detail="no_revocation_endpoint_configured",
    )
