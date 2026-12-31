"""Codex ChatGPT plan usage OAuth helpers: PKCE, loopback/paste, exchange, refresh, revoke.

All credentials are stored and renewed in :mod:`clio_agent.vault`. This module
provides ``direct_signed_in()`` backed strictly by ``get_vault()``, plus
stateless ChatGPT plan OAuth helpers (using ``dynamic_agent_client`` on first
sign-in and the issued ``client_id`` thereafter, strictly on ``127.0.0.1``).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from clio_schemas.vault import VaultError

from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.errors import oauth_error_to_sign_in_required
from clio_agent.runtime.certificates import tls_context
from clio_agent.vault import get_vault

logger = logging.getLogger(__name__)

__all__ = [
    "OAuthError",
    "StateMismatchError",
    "TokenExchangeError",
    "TokenResponse",
    "direct_signed_in",
    "parse_paste_redirect",
    "refresh_token",
    "revoke_token",
]


class OAuthError(RuntimeError):
    """Base class for every Codex OAuth failure."""


class StateMismatchError(OAuthError):
    """The redirect's ``state`` does not match the one this flow generated."""


class TokenExchangeError(OAuthError):
    """The token endpoint returned an error, or an incomplete token response."""


def direct_signed_in() -> bool:
    """Whether the token vault currently holds a Codex credential."""
    try:
        return bool(get_vault().list(provider=c.PROVIDER_ID))
    except VaultError:
        return False


# ---------------------------------------------------------------------------
# PKCE + authorize URL
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Loopback listener on 127.0.0.1
# ---------------------------------------------------------------------------

_CLOSE_PAGE = (
    "<html><head><title>Codex sign-in</title></head>"
    "<body><p>Signed in. You can close this window and return to CLIO.</p></body></html>"
)
_ERROR_PAGE = (
    "<html><head><title>Codex sign-in</title></head>"
    "<body><p>Sign-in failed: {reason}. Return to CLIO and try again, or paste the "
    "redirect URL directly.</p></body></html>"
)


@dataclass
class _LoopbackResult:
    code: str = ""
    state: str = ""
    client_id: str = ""
    error: str = ""


class _CallbackHandler(BaseHTTPRequestHandler):
    """Handles ONLY ``/auth/callback``; anything else is a 404."""

    server: _CallbackServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        # Never log query strings (they carry the authorization code).
        logger.debug("codex loopback callback: %s", self.command)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        parsed = urlparse(self.path)
        if parsed.path != c.LOOPBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        query = parse_qs(parsed.query)
        code = (query.get("code") or [""])[0]
        state = (query.get("state") or [""])[0]
        callback_client_id = (query.get("client_id") or [""])[0]
        error = (query.get("error") or [""])[0]
        if error:
            self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_ERROR_PAGE.format(reason=error).encode("utf-8"))
            self.server.result.error = error
            self.server.done.set()
            return
        if state != self.server.expected_state:
            self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_ERROR_PAGE.format(reason="state mismatch").encode("utf-8"))
            self.server.result.error = "state_mismatch"
            self.server.done.set()
            return
        if not code:
            self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_ERROR_PAGE.format(reason="missing code").encode("utf-8"))
            self.server.result.error = "missing_code"
            self.server.done.set()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(_CLOSE_PAGE.encode("utf-8"))
        self.server.result.code = code
        self.server.result.state = state
        self.server.result.client_id = callback_client_id
        self.server.done.set()


class _CallbackServer(HTTPServer):
    def __init__(self, expected_state: str, *, port: int = c.LOOPBACK_PORT) -> None:
        super().__init__((c.LOOPBACK_HOST, port), _CallbackHandler)
        self.expected_state = expected_state
        self.result = _LoopbackResult()
        self.done = threading.Event()


# ---------------------------------------------------------------------------
# Pasted redirect parsing
# ---------------------------------------------------------------------------


def parse_paste_redirect(
    pasted: str, *, expected_state: str | None = None
) -> tuple[str, str | None, str | None]:
    """Parse a pasted redirect value into ``(code, state, client_id)``.

    Accepts:
      1. a full URL (``code``/``state``/``client_id`` read from the query string)
      2. ``code#state``
      3. a raw query string containing ``code=``
      4. a bare code
    """
    text = pasted.strip()
    if not text:
        raise OAuthError("paste the redirect URL, or the authorization code, from the browser")

    code: str | None = None
    state: str | None = None
    client_id: str | None = None

    parsed = urlparse(text)
    if parsed.scheme and parsed.query:
        query = parse_qs(parsed.query)
        code = (query.get("code") or [""])[0] or None
        state = (query.get("state") or [""])[0] or None
        client_id = (query.get("client_id") or [""])[0] or None
    elif ("code=" in text and "&" in text) or (not parsed.scheme and "code=" in text):
        query = parse_qs(text.lstrip("?"))
        code = (query.get("code") or [""])[0] or None
        state = (query.get("state") or [""])[0] or None
        client_id = (query.get("client_id") or [""])[0] or None
    elif "#" in text:
        code, _, state = text.partition("#")
        code = code.strip() or None
        state = state.strip() or None
    else:
        code = text

    if not code:
        raise OAuthError("could not find an authorization code in the pasted text")
    if expected_state and state and state != expected_state:
        raise StateMismatchError("the pasted redirect's state did not match")
    return code, state, client_id


# ---------------------------------------------------------------------------
# Code exchange, refresh, and revocation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenResponse:
    """A validated token-endpoint response."""

    access_token: str
    refresh_token: str
    expires_in: int
    id_token: str = ""
    client_id: str = ""


def _raise_for_token_error(response: httpx.Response, *, context: str) -> None:
    """Map terminal OAuth error codes to ``SignInRequired`` and others to ``TokenExchangeError``."""
    error_code = ""
    error_desc = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        raw_error = body.get("error")
        if isinstance(raw_error, dict):
            error_code = str(raw_error.get("code") or raw_error.get("type") or "")
            error_desc = str(raw_error.get("message") or "")
        else:
            error_code = str(raw_error or "")
            error_desc = str(body.get("error_description") or "")
    sign_in_exc = oauth_error_to_sign_in_required(error_code, error_desc)
    if sign_in_exc is not None:
        raise sign_in_exc
    raise TokenExchangeError(
        f"{context} failed ({response.status_code}): {error_desc or response.text[:300]}"
    )


def _validate_token_payload(
    payload: dict[str, Any], *, context: str, client_id: str = ""
) -> TokenResponse:
    access_token = payload.get("access_token")
    refresh_tok = payload.get("refresh_token")
    expires_in = payload.get("expires_in")
    missing = [
        name
        for name, value in (
            ("access_token", access_token),
            ("refresh_token", refresh_tok),
            ("expires_in", expires_in),
        )
        if not value and value != 0
    ]
    if missing:
        raise TokenExchangeError(f"{context} response is missing required field(s): {missing}")
    assert expires_in is not None  # noqa: S101 - validated via `missing` above
    return TokenResponse(
        access_token=str(access_token),
        refresh_token=str(refresh_tok),
        expires_in=int(expires_in),
        id_token=str(payload.get("id_token") or ""),
        client_id=str(payload.get("client_id") or client_id or ""),
    )


def refresh_token(
    refresh: str,
    *,
    client_id: str,
    client: httpx.Client | None = None,
) -> TokenResponse:
    """Refresh an access token using the account's issued ``client_id``."""
    owns_client = client is None
    client = client or httpx.Client(timeout=15.0, verify=tls_context())
    try:
        response = client.post(
            c.TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": c.OAUTH_RESOURCE,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    except httpx.HTTPError as exc:
        raise TokenExchangeError(f"token refresh request failed: {exc}") from exc
    finally:
        if owns_client:
            client.close()
    if response.status_code >= 400:
        _raise_for_token_error(response, context="token refresh")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TokenExchangeError(f"token refresh returned a non-JSON body: {exc}") from exc
    payload.setdefault("refresh_token", refresh)
    return _validate_token_payload(payload, context="token refresh", client_id=client_id)


def revoke_token(
    token: str,
    *,
    client_id: str = "",
    token_type_hint: str | None = None,
    client: httpx.Client | None = None,
) -> bool:
    """Best-effort RFC 7009 token revocation against ``REVOKE_URL``."""
    if not token:
        return False
    form: dict[str, str] = {"token": token}
    if client_id:
        form["client_id"] = client_id
    if token_type_hint:
        form["token_type_hint"] = token_type_hint
    owns_client = client is None
    http = client or httpx.Client(timeout=15.0, verify=tls_context())
    try:
        response = http.post(
            c.REVOKE_URL,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return response.status_code < 400
    except httpx.HTTPError:
        logger.debug("codex oauth token revocation failed", exc_info=True)
        return False
    finally:
        if owns_client:
            http.close()
