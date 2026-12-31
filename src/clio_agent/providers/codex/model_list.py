"""Codex model list from ``GET https://api.openai.com/v1/models``.

Reads the account's picker-visible models using a bearer token from
:mod:`clio_agent.vault` with ONLY the ``Authorization: Bearer <token>`` header.
On HTTP 401, reports the rejection to the vault (triggering a single refresh
retry when ``cred.upkeep == Upkeep.ITSELF``) before raising
:class:`CodexAuthExpiredError`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from clio_schemas.vault import (
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    SignInRequired,
    Upkeep,
)

from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.errors import CodexAuthError
from clio_agent.runtime.certificates import tls_context
from clio_agent.vault import get_vault

logger = logging.getLogger(__name__)

DIRECT_MODEL_LIST_REASONS: dict[str, str] = {
    "codex_direct_signed_out": "no Codex credential is stored; sign in to Codex first",
    "codex_direct_auth_rejected": (
        "OpenAI rejected CLIO's Codex credential even after a token refresh; sign in to Codex again"
    ),
    "codex_direct_transport_error": "the Codex model list could not be reached",
    "codex_direct_http_error": "the Codex model list answered with an error status",
    "codex_direct_invalid_response": "the Codex model list response was malformed",
    "codex_direct_zero_models": "the Codex model list returned no picker-visible models",
}

_TIMEOUT_S = 20.0
_MIN_CREDENTIAL_LIFE = timedelta(minutes=1)
_VISIBLE = "list"


class CodexModelListError(RuntimeError):
    """The model list could not be read; ``code`` is a :data:`DIRECT_MODEL_LIST_REASONS` key."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        message = f"{code}: {DIRECT_MODEL_LIST_REASONS[code]}"
        super().__init__(f"{message} ({detail})" if detail else message)


class CodexAuthExpiredError(CodexModelListError, CodexAuthError):
    """Raised when ``GET /v1/models`` rejects the Codex bearer token with HTTP 401."""

    reason = "codex_auth_expired"

    def __init__(self, detail: str = "") -> None:
        CodexModelListError.__init__(self, "codex_direct_auth_rejected", detail)


@dataclass(frozen=True)
class DirectModel:
    """One picker-visible row of the model list, reduced to what CLIO uses."""

    id: str
    name: str
    description: str
    context_window: int | None
    input_modalities: list[str]
    reasoning_efforts: list[str]
    default_reasoning_effort: str
    priority: int


@dataclass(frozen=True)
class DirectModelList:
    """The parsed list plus response metadata."""

    models: list[DirectModel]
    default_model: str
    client_version: str = ""
    etag: str = ""


def _bearer_token(cred: Credential) -> str:
    if isinstance(cred.secret, Bearer):
        return cred.secret.token
    token = getattr(cred.secret, "token", "")
    if not isinstance(token, str) or not token:
        raise CodexAuthExpiredError("stored Codex credential has no bearer token")
    return token


def _efforts(row: dict[str, Any]) -> list[str]:
    levels = row.get("supported_reasoning_levels")
    if levels is None:
        return []
    if not isinstance(levels, list):
        return []
    return [
        str(level["effort"])
        for level in levels
        if isinstance(level, dict) and isinstance(level.get("effort"), str) and level["effort"]
    ]


def _parse_row(row: Any) -> DirectModel | None:
    """One ``models[]`` row -> :class:`DirectModel`, or ``None`` for a non-list row."""
    if not isinstance(row, dict):
        raise CodexModelListError("codex_direct_invalid_response", "non-object model row")
    slug = row.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        raise CodexModelListError("codex_direct_invalid_response", "model row without a slug")
    if row.get("visibility") != _VISIBLE:
        return None
    modalities = row.get("input_modalities")
    context_window = row.get("context_window")
    priority = row.get("priority")
    return DirectModel(
        id=slug,
        name=str(row.get("display_name") or slug),
        description=str(row.get("description") or ""),
        context_window=(
            context_window if isinstance(context_window, int) and context_window > 0 else None
        ),
        input_modalities=(
            [str(value) for value in modalities if isinstance(value, str)]
            if isinstance(modalities, list)
            else []
        ),
        reasoning_efforts=_efforts(row),
        default_reasoning_effort=str(row.get("default_reasoning_level") or ""),
        priority=priority if isinstance(priority, int) else 0,
    )


def parse_model_list(payload: Any, *, client_version: str = "", etag: str = "") -> DirectModelList:
    """Validate a decoded ``{"models": [...]}`` body (pure, no I/O)."""
    rows = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise CodexModelListError("codex_direct_invalid_response", "no models array")
    models = [model for model in (_parse_row(row) for row in rows) if model is not None]
    if not models:
        raise CodexModelListError("codex_direct_zero_models")
    models.sort(key=lambda model: model.priority)
    return DirectModelList(
        models=models, default_model=models[0].id, client_version=client_version, etag=etag
    )


def _acquire_credential() -> Credential:
    try:
        return get_vault().get(c.PROVIDER_ID, min_life=_MIN_CREDENTIAL_LIFE)
    except CredentialMissing as exc:
        raise CodexModelListError("codex_direct_signed_out") from exc
    except (CredentialExpired, SignInRequired) as exc:
        raise CodexAuthExpiredError(str(exc)) from exc


def _get(client: httpx.Client, token: str) -> httpx.Response:
    try:
        return client.get(
            c.CODEX_MODELS_URL,
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        raise CodexModelListError("codex_direct_transport_error", type(exc).__name__) from exc


def fetch_direct_models(*, client: httpx.Client | None = None) -> DirectModelList:
    """Read ``GET https://api.openai.com/v1/models`` using the vault's Codex token."""
    cred = _acquire_credential()
    owns_client = client is None
    http = client or httpx.Client(timeout=_TIMEOUT_S, follow_redirects=False, verify=tls_context())
    try:
        response = _get(http, _bearer_token(cred))
        if response.status_code == 401:
            get_vault().rejected(cred)
            if cred.upkeep != Upkeep.ITSELF:
                raise CodexAuthExpiredError("HTTP 401")
            cred = _acquire_credential()
            response = _get(http, _bearer_token(cred))
            if response.status_code == 401:
                get_vault().rejected(cred)
                raise CodexAuthExpiredError("401 after refresh")
    finally:
        if owns_client:
            http.close()
    return _parsed(response)


def _parsed(response: httpx.Response) -> DirectModelList:
    if response.status_code >= 400:
        raise CodexModelListError("codex_direct_http_error", f"HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise CodexModelListError("codex_direct_invalid_response", "body is not JSON") from exc
    result = parse_model_list(payload, etag=response.headers.get("etag") or "")
    logger.info(
        "codex model list: models=%d default=%s",
        len(result.models),
        result.default_model,
    )
    return result


__all__ = [
    "DIRECT_MODEL_LIST_REASONS",
    "CodexAuthExpiredError",
    "CodexModelListError",
    "DirectModel",
    "DirectModelList",
    "fetch_direct_models",
    "parse_model_list",
]
