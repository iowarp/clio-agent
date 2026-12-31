"""Browser voice-dictation routes: ElevenLabs key storage and single-use tokens.

Browser clients never receive the ElevenLabs API key and never send audio to
the CLIO server. The server holds the API key in the home vault under
``provider-key/elevenlabs``, verifies a key with ElevenLabs before saving it,
and mints single-use realtime Scribe tokens on demand via
``POST https://api.elevenlabs.io/v1/single-use-token/realtime_scribe``.

Caller admission:
- All four routes reuse GACT's existing ``BearerAuthMiddleware`` and
  ``OriginGuardMiddleware`` for caller authentication and browser-origin checks.
- ``PUT /v1/voice/key`` and ``DELETE /v1/voice/key`` additionally enforce
  ``machine_only`` locality via :func:`_require_machine_only` (loopback peer
  with no remote proxy forwarding and same server OS user; unknown peers are
  never accepted as local).
- ``GET /v1/voice`` and ``POST /v1/voice/token`` remain open to all callers
  admitted by GACT middleware (including authenticated remote browsers).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import httpx
from clio_schemas.voice import (
    VoiceKeyDeletedResponse,
    VoiceKeyRequest,
    VoiceKeySavedResponse,
    VoiceStatusResponse,
    VoiceTokenResponse,
)
from fastapi import Depends, FastAPI, HTTPException, Request, Response

from clio_agent.gact.auth import peer_address_from_scope
from clio_agent.gact.folder_attachments import client_locality
from clio_agent.gact.peer_user import loopback_peer_is_server_user
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.runtime.certificates import tls_context
from clio_agent.vault import get_vault

logger = logging.getLogger(__name__)

VOICE_PROVIDER = "elevenlabs"
VOICE_SECRET_KEY = f"provider-key/{VOICE_PROVIDER}"
ELEVENLABS_SINGLE_USE_TOKEN_URL = "https://api.elevenlabs.io/v1/single-use-token/realtime_scribe"
_REQUEST_TIMEOUT = httpx.Timeout(15.0, connect=10.0)
_USER_AGENT = "clio-agent (+https://github.com/iowarp/clio-agent)"

_QUOTA_UPSTREAM_STATUSES = frozenset(
    {
        "quota_exceeded",
        "insufficient_credits",
        "character_limit_exceeded",
    }
)
_AUTH_UPSTREAM_STATUSES = frozenset(
    {
        "invalid_api_key",
        "missing_permissions",
        "unauthorized",
        "invalid_authorization_header",
    }
)


class _VoiceError(Exception):
    """Typed, secret-free failure mapped into a GACT ``ErrorEnvelope``."""

    def __init__(
        self,
        *,
        status_code: int,
        error: str,
        message: str,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error = error
        self.message = message
        self.recoverable = recoverable


def _http_error(
    *,
    status_code: int,
    error: str,
    message: str,
    recoverable: bool = True,
) -> HTTPException:
    detail = ErrorEnvelope(
        error=ErrorInfo(
            error=error,
            message=message,
            recoverable=recoverable,
        )
    ).model_dump(exclude_none=True)
    return HTTPException(
        status_code=status_code,
        detail=detail,
        headers={"Cache-Control": "no-store"},
    )


def _require_machine_only(request: Request) -> None:
    """Restrict voice key writes and deletes to the machine running CLIO.

    Requires a loopback peer with no remote proxy forwarding headers
    (:func:`client_locality`) and the server's own OS account on loopback.
    Unknown or non-IP peer addresses are never treated as local.
    """
    state = request.app.state
    peer = getattr(state, "peer_address_getter", peer_address_from_scope)(request.scope)
    locality = client_locality(peer, request.headers)
    same_user = getattr(state, "peer_user_check", loopback_peer_is_server_user)(request.scope)
    if locality["same_computer"] and same_user:
        return
    raise _http_error(
        status_code=403,
        error="voice_key_machine_only",
        message="The ElevenLabs API key can only be changed from the machine running CLIO.",
        recoverable=False,
    )


def _extract_upstream_status_code(response: httpx.Response) -> str:
    """Read only the structured ElevenLabs ``detail.status`` token, never raw prose."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    if isinstance(detail, dict):
        status = detail.get("status")
        if isinstance(status, str):
            return status.strip().lower()
    return ""


def _classify_upstream_error(response: httpx.Response) -> _VoiceError:
    """Map an ElevenLabs non-200 HTTP response to a safe typed error."""
    status_code = response.status_code
    upstream_status = _extract_upstream_status_code(response)

    if status_code == 402 or (
        status_code in {400, 401, 403, 429} and upstream_status in _QUOTA_UPSTREAM_STATUSES
    ):
        return _VoiceError(
            status_code=402,
            error="voice_quota_exceeded",
            message="Your ElevenLabs credit is used up.",
        )

    if status_code in {401, 403} or (
        status_code in {400, 422} and upstream_status in _AUTH_UPSTREAM_STATUSES
    ):
        return _VoiceError(
            status_code=422,
            error="voice_key_rejected",
            message="ElevenLabs didn't accept this key.",
        )

    if status_code == 429:
        return _VoiceError(
            status_code=429,
            error="voice_rate_limited",
            message="ElevenLabs is temporarily rate-limiting requests. Try again shortly.",
        )

    return _VoiceError(
        status_code=502,
        error="voice_upstream_unreachable",
        message="ElevenLabs can't be reached.",
    )


def _is_valid_header_key(api_key: str) -> bool:
    """Return True if ``api_key`` contains only printable non-whitespace ASCII characters."""
    return bool(api_key) and all(0x21 <= ord(ch) <= 0x7E for ch in api_key)


async def _request_elevenlabs_token(
    api_key: str,
    *,
    token_url: str,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> str:
    """Request one single-use realtime Scribe token from ElevenLabs."""
    if not _is_valid_header_key(api_key):
        logger.warning("voice_token_request_failed code=voice_key_rejected invalid_header_chars")
        raise _VoiceError(
            status_code=422,
            error="voice_key_rejected",
            message="ElevenLabs didn't accept this key.",
        )

    headers = {
        "xi-api-key": api_key,
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }
    try:
        if client_factory is not None:
            client = client_factory()
        else:
            client = httpx.AsyncClient(
                timeout=_REQUEST_TIMEOUT, follow_redirects=False, verify=tls_context()
            )
        async with client:
            response = await client.post(token_url, headers=headers)
    except (httpx.HTTPError, OSError):
        logger.warning("voice_token_request_failed code=voice_upstream_unreachable transport_error")
        raise _VoiceError(
            status_code=502,
            error="voice_upstream_unreachable",
            message="ElevenLabs can't be reached.",
        ) from None

    if response.status_code != 200:
        err = _classify_upstream_error(response)
        logger.warning(
            "voice_token_request_failed code=%s upstream_status=%s",
            err.error,
            response.status_code,
        )
        raise err

    try:
        payload = response.json()
    except ValueError:
        logger.warning("voice_token_request_failed code=voice_upstream_unreachable invalid_json")
        raise _VoiceError(
            status_code=502,
            error="voice_upstream_unreachable",
            message="ElevenLabs can't be reached.",
        ) from None

    token = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token.strip():
        logger.warning("voice_token_request_failed code=voice_upstream_unreachable missing_token")
        raise _VoiceError(
            status_code=502,
            error="voice_upstream_unreachable",
            message="ElevenLabs can't be reached.",
        )
    return token.strip()


def _has_voice_key() -> bool:
    return bool((get_vault().secret(VOICE_SECRET_KEY) or "").strip())


def _read_voice_key() -> str:
    return (get_vault().secret(VOICE_SECRET_KEY) or "").strip()


def _save_voice_key(api_key: str) -> None:
    get_vault().set_secret(VOICE_SECRET_KEY, api_key)


def _delete_voice_key() -> bool:
    return bool(get_vault().delete_secret(VOICE_SECRET_KEY))


def register_voice_routes(
    app: FastAPI,
    *,
    token_url: str | None = None,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> None:
    """Register browser voice-dictation routes under ``/v1/voice``."""

    def _resolved_token_url() -> str:
        override = token_url or getattr(app.state, "voice_token_url", None)
        return str(override) if override else ELEVENLABS_SINGLE_USE_TOKEN_URL

    def _resolved_client_factory() -> Callable[[], httpx.AsyncClient] | None:
        return client_factory or getattr(app.state, "voice_client_factory", None)

    @app.get("/v1/voice", response_model=VoiceStatusResponse)
    async def voice_status(response: Response) -> VoiceStatusResponse:
        response.headers["Cache-Control"] = "no-store"
        has_key = await asyncio.to_thread(_has_voice_key)
        return VoiceStatusResponse(has_key=has_key)

    @app.put(
        "/v1/voice/key",
        response_model=VoiceKeySavedResponse,
        dependencies=[Depends(_require_machine_only)],
    )
    async def save_voice_key(
        response: Response,
        body: VoiceKeyRequest,
    ) -> VoiceKeySavedResponse:
        response.headers["Cache-Control"] = "no-store"
        api_key = body.key.strip()
        try:
            # Verify the key with ElevenLabs before writing anything to the vault.
            await _request_elevenlabs_token(
                api_key,
                token_url=_resolved_token_url(),
                client_factory=_resolved_client_factory(),
            )
        except _VoiceError as exc:
            raise _http_error(
                status_code=exc.status_code,
                error=exc.error,
                message=exc.message,
                recoverable=exc.recoverable,
            ) from None
        await asyncio.to_thread(_save_voice_key, api_key)
        return VoiceKeySavedResponse(saved=True, has_key=True)

    @app.delete(
        "/v1/voice/key",
        response_model=VoiceKeyDeletedResponse,
        dependencies=[Depends(_require_machine_only)],
    )
    async def delete_voice_key(
        response: Response,
    ) -> VoiceKeyDeletedResponse:
        response.headers["Cache-Control"] = "no-store"
        removed = await asyncio.to_thread(_delete_voice_key)
        return VoiceKeyDeletedResponse(removed=removed, has_key=False)

    @app.post("/v1/voice/token", response_model=VoiceTokenResponse)
    async def issue_voice_token(response: Response) -> VoiceTokenResponse:
        response.headers["Cache-Control"] = "no-store"
        api_key = await asyncio.to_thread(_read_voice_key)
        if not api_key:
            raise _http_error(
                status_code=404,
                error="voice_key_missing",
                message="No ElevenLabs API key is saved on this server.",
                recoverable=True,
            )
        try:
            token = await _request_elevenlabs_token(
                api_key,
                token_url=_resolved_token_url(),
                client_factory=_resolved_client_factory(),
            )
        except _VoiceError as exc:
            raise _http_error(
                status_code=exc.status_code,
                error=exc.error,
                message=exc.message,
                recoverable=exc.recoverable,
            ) from None
        return VoiceTokenResponse(token=token)


__all__ = [
    "ELEVENLABS_SINGLE_USE_TOKEN_URL",
    "VOICE_PROVIDER",
    "VOICE_SECRET_KEY",
    "VoiceKeyDeletedResponse",
    "VoiceKeyRequest",
    "VoiceKeySavedResponse",
    "VoiceStatusResponse",
    "VoiceTokenResponse",
    "register_voice_routes",
]
