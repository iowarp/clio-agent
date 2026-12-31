"""Upstream token revocation drivers returning truthful :class:`RevocationOutcome`."""

from __future__ import annotations

import logging
from typing import Protocol

import httpx
from clio_schemas.secret_storage import RevocationOutcome
from clio_schemas.vault import Bearer, Credential

from clio_agent.runtime.certificates import tls_context

logger = logging.getLogger(__name__)

__all__ = [
    "BOX_REVOKE_URL",
    "CODEX_REVOKE_URL",
    "DEFAULT_REVOKE_TIMEOUT_S",
    "DROPBOX_REVOKE_URL",
    "GLOBUS_REVOKE_URL",
    "GOOGLE_REVOKE_URL",
    "Revoker",
    "revoke_credential",
]

DEFAULT_REVOKE_TIMEOUT_S = 5.0
CODEX_REVOKE_URL = "https://auth.openai.com/api/accounts/oauth/revoke"
GLOBUS_REVOKE_URL = "https://auth.globus.org/v2/oauth2/token/revoke"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DROPBOX_REVOKE_URL = "https://api.dropboxapi.com/2/auth/token/revoke"
BOX_REVOKE_URL = "https://api.box.com/oauth2/revoke"


class Revoker(Protocol):
    """Protocol for upstream credential revokers."""

    def revoke(
        self,
        credential: Credential,
        *,
        manage_url: str | None = None,
        timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
        transport: httpx.BaseTransport | None = None,
    ) -> RevocationOutcome: ...


def _collect_tokens(credential: Credential) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    seen: set[str] = set()
    if credential.renewal is not None and credential.renewal.refresh_token.strip():
        rt = credential.renewal.refresh_token.strip()
        seen.add(rt)
        tokens.append(("refresh_token", rt))
    if isinstance(credential.secret, Bearer) and credential.secret.token.strip():
        at = credential.secret.token.strip()
        if at not in seen:
            seen.add(at)
            tokens.append(("access_token", at))
    return tokens


def _revoke_rfc7009(
    credential: Credential,
    *,
    revoke_url: str,
    manage_url: str | None = None,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
    include_hint: bool = True,
) -> RevocationOutcome:
    tokens = _collect_tokens(credential)
    if not tokens:
        return RevocationOutcome(
            provider=credential.provider,
            status="revoked",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail="no_tokens_present",
        )

    renewal = credential.renewal
    client_id = renewal.client_id if renewal is not None else ""
    client_secret = renewal.client_secret if renewal is not None else None
    revoked = 0
    errors: list[str] = []

    with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
        for hint, tok in tokens:
            data: dict[str, str] = {"token": tok}
            if include_hint:
                data["token_type_hint"] = hint
            if client_id and not client_secret:
                data["client_id"] = client_id
            try:
                if client_id and client_secret:
                    resp = client.post(revoke_url, data=data, auth=(client_id, client_secret))
                else:
                    resp = client.post(revoke_url, data=data)
                if 200 <= resp.status_code < 300:
                    revoked += 1
                else:
                    errors.append(f"http_{resp.status_code}")
            except httpx.HTTPError as exc:
                errors.append(type(exc).__name__)

    if errors:
        return RevocationOutcome(
            provider=credential.provider,
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=revoked,
            manage_url=manage_url,
            detail=f"revoked {revoked}/{len(tokens)} tokens ({errors[0]})",
        )
    return RevocationOutcome(
        provider=credential.provider,
        status="revoked",
        local_purged=True,
        tokens_revoked=revoked,
        manage_url=manage_url,
    )


def _revoke_dropbox(
    credential: Credential,
    *,
    manage_url: str | None = None,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> RevocationOutcome:
    if not isinstance(credential.secret, Bearer) or not credential.secret.token.strip():
        return RevocationOutcome(
            provider=credential.provider,
            status="local_purged_public_client",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
        )
    try:
        with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
            resp = client.post(
                DROPBOX_REVOKE_URL,
                headers={"Authorization": f"Bearer {credential.secret.token.strip()}"},
            )
        if 200 <= resp.status_code < 300:
            return RevocationOutcome(
                provider=credential.provider,
                status="revoked",
                local_purged=True,
                tokens_revoked=1,
                manage_url=manage_url,
            )
        return RevocationOutcome(
            provider=credential.provider,
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail=f"http_{resp.status_code}",
        )
    except httpx.HTTPError as exc:
        return RevocationOutcome(
            provider=credential.provider,
            status="network_failed_local_purged",
            local_purged=True,
            tokens_revoked=0,
            manage_url=manage_url,
            detail=type(exc).__name__,
        )


def revoke_credential(
    credential: Credential,
    *,
    revoker_name: str | None = None,
    manage_url: str | None = None,
    timeout_s: float = DEFAULT_REVOKE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> RevocationOutcome:
    """Revoke ``credential`` upstream when supported, never raising on network failure."""
    provider = credential.provider.strip().lower()
    driver = (revoker_name or "").strip().lower()

    if driver == "codex_oauth" or provider == "codex":
        return _revoke_rfc7009(
            credential,
            revoke_url=credential.metadata.get("revocation_endpoint") or CODEX_REVOKE_URL,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
        )

    if driver == "globus_oauth" or provider in {"globus", "argonne"}:
        return _revoke_rfc7009(
            credential,
            revoke_url=credential.metadata.get("revocation_endpoint") or GLOBUS_REVOKE_URL,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
            include_hint=False,
        )

    if provider in {"gdrive", "google_drive"}:
        return _revoke_rfc7009(
            credential,
            revoke_url=credential.metadata.get("revocation_endpoint") or GOOGLE_REVOKE_URL,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
            include_hint=False,
        )

    if driver == "dropbox_revoke" or provider == "dropbox":
        return _revoke_dropbox(
            credential,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
        )

    if driver == "box_revoke" or provider == "box":
        return _revoke_rfc7009(
            credential,
            revoke_url=credential.metadata.get("revocation_endpoint") or BOX_REVOKE_URL,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
            include_hint=False,
        )

    custom_url = credential.metadata.get("revocation_endpoint", "").strip()
    if custom_url:
        return _revoke_rfc7009(
            credential,
            revoke_url=custom_url,
            manage_url=manage_url,
            timeout_s=timeout_s,
            transport=transport,
        )

    return RevocationOutcome(
        provider=credential.provider,
        status="local_purged_public_client",
        local_purged=True,
        tokens_revoked=0,
        manage_url=manage_url,
        detail="Provider has no automatic revocation endpoint for this credential kind.",
    )
