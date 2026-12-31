"""GitHub Copilot HTTP wire & model discovery backed strictly by CLIO's token vault.

Never reads ``~/.copilot/config.json``, OS keyrings, or any Copilot CLI login
store. Every token comes from :func:`clio_agent.providers.copilot.auth.github_credential`,
so one CLIO sign-in covers external agents and signing out, locking the vault,
or resetting the vault invalidates cached endpoints and models immediately.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from clio_agent.providers.copilot import auth as copilot_auth
from clio_agent.providers.copilot.errors import CopilotAuthRequiredError
from clio_agent.providers.wire_endpoints import (
    WireProtocol,
    supported_protocols_from_endpoints,
)
from clio_agent.runtime.certificates import tls_context

logger = logging.getLogger(__name__)

_USER_ENDPOINT = "https://api.github.com/copilot_internal/user"
_DEFAULT_API_BASE = "https://api.individual.githubcopilot.com"
_CACHE_TTL_S = 300.0
_HTTP_TIMEOUT_S = 15.0

_BASE_HEADERS = {
    "accept": "application/json",
    "copilot-integration-id": "vscode-chat",
    "editor-version": "clio/0.9.5",
    "editor-plugin-version": "clio-agent/0.9.5",
    "openai-intent": "conversation-edits",
    "user-agent": "clio-agent/0.9.5",
}


class VaultWireError(RuntimeError):
    """Copilot HTTP wire cannot be resolved from CLIO's vault."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class CopilotWire:
    """Resolved upstream Copilot endpoint, wire protocol, and fresh auth headers."""

    api_base: str
    protocol: WireProtocol
    headers: dict[str, str]
    model_metadata: dict[str, Any]


@dataclass
class _CacheEntry:
    token_fingerprint: str
    api_base: str
    models: dict[str, dict[str, Any]]
    model_rows: list[dict[str, Any]]
    fetched_at: float


_LOCK = threading.Lock()
_CACHE: _CacheEntry | None = None


def invalidate_cache() -> None:
    """Clear cached Copilot endpoints and model catalogs on sign-out or vault lock."""
    global _CACHE
    with _LOCK:
        _CACHE = None


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _vault_token() -> str:
    """Read the GitHub Copilot token strictly from CLIO's token vault (never ``gh``)."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from clio_schemas.vault import Bearer, CredentialExpired, VaultError  # noqa: PLC0415

    try:
        cred = copilot_auth.get_vault_copilot_credential()
    except CredentialExpired as exc:
        raise VaultWireError(
            "GitHub Copilot vault credential expired; sign in again in CLIO",
            reason="copilot_token_expired",
        ) from exc
    except VaultError as exc:
        raise VaultWireError(str(exc), reason="vault_credential_unavailable") from exc
    if cred is not None and isinstance(cred.secret, Bearer):
        token = cred.secret.token.strip()
        if token:
            if cred.expires_at is not None and cred.expires_at <= datetime.now(UTC):
                raise VaultWireError(
                    "GitHub Copilot vault credential expired; sign in again in CLIO",
                    reason="copilot_token_expired",
                )
            return token

    if not copilot_auth.has_token_source():
        raise VaultWireError(
            "GitHub Copilot is not signed in via CLIO's token vault; sign in under Settings > Providers",
            reason="copilot_auth_required",
        )

    try:
        token, _expires_in = copilot_auth.github_credential()
    except CopilotAuthRequiredError as exc:
        raise VaultWireError(str(exc), reason="copilot_auth_required") from exc
    except Exception as exc:  # noqa: BLE001
        raise VaultWireError(str(exc), reason="vault_credential_unavailable") from exc
    cleaned = token.strip()
    if not cleaned:
        raise VaultWireError("GitHub Copilot token is empty", reason="copilot_auth_required")
    return cleaned


def _auth_headers(token: str) -> dict[str, str]:
    return {**_BASE_HEADERS, "authorization": f"Bearer {token}"}


def _discover_api_base(client: httpx.Client, token: str) -> str:
    try:
        resp = client.get(_USER_ENDPOINT, headers=_auth_headers(token))
    except httpx.HTTPError as exc:
        logger.debug("copilot_user_endpoint_probe_failed error=%s", exc)
        return _DEFAULT_API_BASE
    if resp.status_code in (401, 403):
        raise VaultWireError(
            f"GitHub Copilot token was rejected (HTTP {resp.status_code}); sign in again in CLIO",
            reason="copilot_unauthorized",
        )
    if resp.status_code >= 400:
        return _DEFAULT_API_BASE
    try:
        data = resp.json()
    except ValueError:
        return _DEFAULT_API_BASE
    if isinstance(data, Mapping):
        endpoints = data.get("endpoints")
        if isinstance(endpoints, Mapping):
            api = str(endpoints.get("api") or "").strip().rstrip("/")
            if api.startswith("https://"):
                return api
    return _DEFAULT_API_BASE


def _fetch_models(client: httpx.Client, api_base: str, token: str) -> list[dict[str, Any]]:
    url = f"{api_base.rstrip('/')}/models"
    try:
        resp = client.get(url, headers=_auth_headers(token))
    except httpx.HTTPError as exc:
        logger.debug("copilot_models_fetch_failed url=%s error=%s", url, exc)
        raise VaultWireError(
            f"GitHub Copilot /models request failed: {exc}",
            reason="copilot_models_fetch_failed",
        ) from exc
    if resp.status_code in (401, 403):
        raise VaultWireError(
            f"GitHub Copilot rejected /models (HTTP {resp.status_code})",
            reason="copilot_unauthorized",
        )
    if resp.status_code >= 400:
        raise VaultWireError(
            f"GitHub Copilot /models returned HTTP {resp.status_code}",
            reason="copilot_models_http_error",
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise VaultWireError(
            "GitHub Copilot /models returned invalid JSON",
            reason="copilot_models_malformed",
        ) from exc
    raw_rows = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(raw_rows, list):
        raise VaultWireError(
            "GitHub Copilot /models returned an unexpected catalog shape",
            reason="copilot_models_malformed",
        )
    return [dict(row) for row in raw_rows if isinstance(row, Mapping) and row.get("id")]


def _ensure_cached(token: str, *, force_refresh: bool = False) -> _CacheEntry:
    global _CACHE
    fp = _fingerprint(token)
    now = time.monotonic()
    with _LOCK:
        if (
            not force_refresh
            and _CACHE is not None
            and _CACHE.token_fingerprint == fp
            and (now - _CACHE.fetched_at) < _CACHE_TTL_S
        ):
            return _CACHE

    with httpx.Client(
        timeout=_HTTP_TIMEOUT_S, follow_redirects=True, verify=tls_context()
    ) as client:
        api_base = _discover_api_base(client, token)
        rows = _fetch_models(client, api_base, token)

    models_by_id = {str(row["id"]): row for row in rows if row.get("id")}
    entry = _CacheEntry(
        token_fingerprint=fp,
        api_base=api_base,
        models=models_by_id,
        model_rows=rows,
        fetched_at=time.monotonic(),
    )
    with _LOCK:
        _CACHE = entry
    return entry


def _choose_protocol(model_id: str, row: Mapping[str, Any] | None) -> WireProtocol:
    raw_eps = row.get("supported_endpoints") if isinstance(row, Mapping) else None
    protocols, has_explicit = supported_protocols_from_endpoints(raw_eps)
    lower_id = model_id.strip().lower()
    if has_explicit:
        if not protocols:
            raise VaultWireError(
                (
                    f"Copilot model {model_id!r} advertises only unsupported endpoints "
                    f"{raw_eps!r}; cannot route via chat, responses, or messages."
                ),
                reason="model_protocol_unsupported",
            )
        if "anthropic-messages" in protocols and "claude" in lower_id:
            return "anthropic-messages"
        if "openai-responses" in protocols and "openai-chat-completions" not in protocols:
            return "openai-responses"
        if "openai-responses" in protocols and any(
            prefix in lower_id for prefix in ("gpt-5", "gpt-6", "codex", "o3", "o4")
        ):
            return "openai-responses"
        if "openai-chat-completions" in protocols:
            return "openai-chat-completions"
        if "anthropic-messages" in protocols:
            return "anthropic-messages"
        return "openai-responses"
    return "openai-chat-completions"


def _extract_model_metadata(model_id: str, row: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        return {"id": model_id}
    caps_raw = row.get("capabilities")
    caps: Mapping[str, Any] = caps_raw if isinstance(caps_raw, Mapping) else {}
    limits_raw = caps.get("limits")
    limits: Mapping[str, Any] = limits_raw if isinstance(limits_raw, Mapping) else {}
    return {
        "id": str(row.get("id") or model_id),
        "name": str(row.get("name") or model_id),
        "vendor": str(row.get("vendor") or ""),
        "context_window": limits.get("max_context_window_tokens")
        or limits.get("max_prompt_tokens"),
        "max_output_tokens": limits.get("max_output_tokens"),
        "supported_endpoints": list(row.get("supported_endpoints") or []),
    }


def list_models(*, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Return the Copilot model catalog fetched using CLIO's vault token."""
    token = _vault_token()
    entry = _ensure_cached(token, force_refresh=force_refresh)
    return [dict(row) for row in entry.model_rows]


def model_wire(model_id: str = "", *, force_refresh: bool = False) -> CopilotWire:
    """Resolve the upstream Copilot HTTP endpoint, wire protocol, and auth headers."""
    token = _vault_token()
    entry = _ensure_cached(token, force_refresh=force_refresh)
    clean_id = model_id.removeprefix("copilot/").strip()
    row = entry.models.get(clean_id)
    if row is None and clean_id and not force_refresh:
        entry = _ensure_cached(token, force_refresh=True)
        row = entry.models.get(clean_id)
    if clean_id and row is None:
        raise VaultWireError(
            f"GitHub Copilot model {clean_id!r} is not available in the signed-in catalog",
            reason="copilot_model_unavailable",
        )
    protocol = _choose_protocol(clean_id, row)
    return CopilotWire(
        api_base=entry.api_base,
        protocol=protocol,
        headers=_auth_headers(token),
        model_metadata=_extract_model_metadata(clean_id, row),
    )


__all__ = [
    "CopilotWire",
    "VaultWireError",
    "WireProtocol",
    "invalidate_cache",
    "list_models",
    "model_wire",
]
