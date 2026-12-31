"""Admission authentication for the GACT HTTP surface."""

from __future__ import annotations

import base64
import hmac
import ipaddress
import logging
import os
import re
import secrets
from collections.abc import Callable
from typing import Any

from clio_schemas.vault import VaultError
from fastapi import FastAPI
from starlette.datastructures import Headers, QueryParams, State
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from clio_agent import conf
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.policy import is_view_route
from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError, get_vault

PeerAddressGetter = Callable[[Scope], str | None]

logger = logging.getLogger(__name__)

_GACT_BEARER_SCOPE_KEY = "gact-auth/bearer_token"
#: The key CLIO made for this home itself, when nobody configured one.
_LOCAL_BEARER_SCOPE_KEY = "gact-auth/local_bearer_token"
#: Where a page opened by a launcher gives its one-use code for the key.
SIGN_IN_PATH = "/v1/sign-in"


def save_bearer_token(token: str) -> None:
    """Persist the GACT instance bearer token in the Vault (never exportable)."""
    get_vault().set_secret(_GACT_BEARER_SCOPE_KEY, token.strip())


def _strip_plaintext_bearer_from_config() -> None:
    try:
        import yaml  # noqa: PLC0415

        from clio_agent import paths  # noqa: PLC0415
        from clio_agent.vault.store.windows_acl import write_private_text  # noqa: PLC0415

        cfg_path = paths.user_config_dir() / "config.yaml"
        if not cfg_path.is_file():
            return
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            return
        gact_cfg = loaded.get("gact")
        if not isinstance(gact_cfg, dict):
            return
        auth_cfg = gact_cfg.get("auth")
        if not isinstance(auth_cfg, dict) or "bearer_token" not in auth_cfg:
            return
        del auth_cfg["bearer_token"]
        write_private_text(cfg_path, yaml.safe_dump(loaded, sort_keys=False))
    except Exception:  # noqa: BLE001
        return


def configured_bearer_token() -> str | None:
    """Resolve the optional GACT bearer token: env, Vault, config, then desktop launcher.

    ``CLIO_AUTH_TOKEN`` is the desktop launcher's contract, not a GACT config
    knob: the desktop shell mints a one-use token and exports it to the server
    process it spawns (``external/gact-tui/desktop/sidecar-launcher/main.go``),
    then authenticates its own privileged calls (e.g. desktop shutdown) with
    it. This process must accept that same token as a valid bearer, so it is
    the final fallback here.
    """
    env_token = os.environ.get("CLIO_GACT_BEARER_TOKEN", "").strip()
    if env_token:
        return env_token

    try:
        stored = get_vault().secret(_GACT_BEARER_SCOPE_KEY)
        if stored and stored.strip():
            return stored.strip()
    except (SecretStoreBlockedError, SecretVaultLockedError, VaultError):
        pass

    raw_value: Any = conf.resolve(
        "gact.auth.bearer_token", env="CLIO_GACT_BEARER_TOKEN", default=None
    )
    if raw_value is not None:
        token = conf.as_str(raw_value)
        if token:
            try:
                save_bearer_token(token)
                _strip_plaintext_bearer_from_config()
            except (SecretStoreBlockedError, SecretVaultLockedError, VaultError):
                pass
            return token
    return os.environ.get("CLIO_AUTH_TOKEN", "").strip() or None


def serving_bearer_token() -> str:
    """The secret a server that listens on a port asks every caller for.

    The configured one, else this home's own: made once and kept in the Vault, so that a page
    somebody has open goes on working when CLIO restarts. While the Vault is closed, one for
    this run. It is published in the server's owner-only record
    (:mod:`clio_agent.gact.server_credentials`), which no fenced program can read.
    """

    if token := configured_bearer_token():
        return token
    try:
        vault = get_vault()
        if stored := (vault.secret(_LOCAL_BEARER_SCOPE_KEY) or "").strip():
            return stored
        token = secrets.token_urlsafe(32)
        vault.set_secret(_LOCAL_BEARER_SCOPE_KEY, token)
        return token
    except (SecretStoreBlockedError, SecretVaultLockedError, VaultError) as exc:
        logger.warning("gact access key kept for this run only reason=%s", type(exc).__name__)
        return secrets.token_urlsafe(32)


def peer_address_from_scope(scope: Scope) -> str | None:
    """Return the direct ASGI peer address without trusting forwarding headers."""

    client = scope.get("client")
    if not client:
        return None
    return str(client[0])


def is_loopback_address(address: str | None) -> bool:
    """Return whether an address identifies an IPv4 or IPv6 loopback peer."""

    if not address:
        return False
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    if parsed.is_loopback:
        return True
    mapped = getattr(parsed, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)


def _is_session_sse_path(path: str) -> bool:
    parts = path.strip("/").split("/")
    return len(parts) == 4 and parts[:2] == ["v1", "sessions"] and parts[3] == "events"


def _header_bearer_token(scope: Scope) -> str | None:
    authorization = Headers(scope=scope).get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if separator and scheme.casefold() == "bearer" and token:
        return token
    return None


def _request_bearer_token(scope: Scope) -> str:
    header_token = _header_bearer_token(scope)
    if header_token is not None:
        return header_token
    path = str(scope.get("path") or "")
    if _is_session_sse_path(path):
        return QueryParams(scope.get("query_string", b"")).get("auth_token", "")
    return ""


def websocket_protocol_token(scope: Scope) -> str:
    """Decode a browser-compatible bearer carried as a ``clio-bearer.`` subprotocol.

    Browsers cannot set ``Authorization`` on a WebSocket, so the Desktop sends
    its token as an extra ``Sec-WebSocket-Protocol`` entry (urlsafe base64).
    """

    raw = Headers(scope=scope).get("sec-websocket-protocol", "")
    for value in (part.strip() for part in raw.split(",")):
        if not value.startswith("clio-bearer."):
            continue
        encoded = value.removeprefix("clio-bearer.")
        padding = "=" * (-len(encoded) % 4)
        try:
            return base64.urlsafe_b64decode(encoded + padding).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return ""
    return ""


def supplied_bearer_token(scope: Scope) -> str:
    """The bearer a request presents: header, SSE ``auth_token``, or WS subprotocol."""

    token = _request_bearer_token(scope)
    if not token and scope.get("type") == "websocket":
        token = websocket_protocol_token(scope)
    return token


def has_valid_bearer(scope: Scope, expected: str | None) -> bool:
    """Whether the request presents the configured bearer token."""

    if expected is None:
        return False
    supplied = supplied_bearer_token(scope)
    return bool(supplied) and hmac.compare_digest(supplied, expected)


def _authentication_refusal(
    message: str = (
        "This CLIO answers only with its access key. Open it with `clio web` or the desktop "
        "app; a script of your account finds the key by itself."
    ),
) -> JSONResponse:
    envelope = ErrorEnvelope(
        error=ErrorInfo(
            error="authentication_required",
            message=message,
            details={"scheme": "bearer"},
            recoverable=True,
        )
    )
    return JSONResponse(
        status_code=401,
        content=envelope.model_dump(exclude_none=True),
        headers={"WWW-Authenticate": "Bearer"},
    )


#: FastAPI's own pages about the API, which are not part of the web app.
_API_PAGES = ("/openapi.json", "/docs", "/redoc")
_LIVENESS_PATH = "/v1/health"
_SOURCE_RANGE = re.compile(r"/v1/sessions/[^/]+/source-ranges/[^/]+(/|$)")


def _open_without_key(scope: Scope, *, loopback: bool) -> bool:
    """Whether a request may go to its route without the access key.

    These, and nothing else:

    * the web app's own files, which are the same for everybody and ask for the key;
    * what carries a secret of its own in its address, because a frame or a data library cannot
      send a header: an MCP App's sandbox document and service, a plugin page's files, and a
      linked file's byte ranges (on loopback only);
    * the exchange of a one-use code for the key (:mod:`clio_agent.gact.routes.sign_in`).
    """

    method, path = str(scope.get("method") or "").upper(), str(scope.get("path") or "")
    if method in ("GET", "HEAD") and not path.startswith("/v1/") and path != "/v1":
        return not path.startswith(_API_PAGES)
    return (
        _sandbox_document_or_service(scope)
        or is_view_route(method, path)
        or (loopback and method in ("GET", "HEAD") and _SOURCE_RANGE.match(path) is not None)
        or (method == "POST" and path == SIGN_IN_PATH)
    )


def _hub_key_given(scope: Scope, supplied: str) -> bool:
    """Whether a CLIO of the organization sends what its hub issued for exactly this route."""

    path = str(scope.get("path") or "")
    if not supplied or not (path.startswith("/v1/otel/v1/") or path == "/v1/org/policy"):
        return False
    from clio_agent.hub import routes as hub  # noqa: PLC0415 - only for a hub's own routes

    expected = (
        hub.resolve_hub_enrollment_token()
        if path == "/v1/org/policy"
        else hub._resolve_hub_ingest_token()
    )
    return bool(expected) and hmac.compare_digest(supplied, expected)


class BearerAuthMiddleware:
    """Ask every HTTP caller for the access key, one on this computer too.

    A fenced program can share this computer's loopback (macOS, Windows' MXC, Linux's Landlock
    rung), and on a shared host so do other people, so where a request comes from proves
    nothing. :func:`_open_without_key` names what is open. Beside that a caller on this computer
    learns that CLIO answers (``GET /v1/health`` without the key says only that), which is how
    the launchers wait for it. WebSocket routes check the key themselves, since their refusals
    are close codes; an MCP App's is bound by the secret in its path.

    An app that serves no port (in a script's own process, or a test) has no key.
    """

    def __init__(self, app: ASGIApp, *, state: State) -> None:
        self._app = app
        self._state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = getattr(self._state, "bearer_token", None)
        if scope["type"] != "http" or token is None:
            await self._app(scope, receive, send)
            return
        supplied = _request_bearer_token(scope)
        if hmac.compare_digest(supplied.encode(), token.encode()) or _hub_key_given(
            scope, supplied
        ):
            await self._app(scope, receive, send)
            return
        downloads = getattr(self._state, "session_export_downloads", None)
        if downloads is not None and downloads.admits(scope.get("method"), scope.get("path", "")):
            # The authenticated prepare endpoint mints a one-use capability
            # for one ZIP. Browser downloads need no reusable bearer in URLs.
            await self._app(scope, receive, send)
            return
        getter: PeerAddressGetter = getattr(
            self._state, "peer_address_getter", peer_address_from_scope
        )
        loopback = is_loopback_address(getter(scope))
        if _open_without_key(scope, loopback=loopback):
            await self._app(scope, receive, send)
            return
        if loopback and scope.get("path") == _LIVENESS_PATH:
            await JSONResponse({"status": "answering"})(scope, receive, send)
            return
        await _authentication_refusal()(scope, receive, send)


def _sandbox_document_or_service(scope: Scope) -> bool:
    """A request on an MCP App sandbox host for its sandbox document or service."""

    from starlette.datastructures import Headers  # noqa: PLC0415

    from clio_agent.gact.mcp_app_sandbox_origin import (  # noqa: PLC0415
        is_sandbox_host,
        sandbox_route_allowed,
    )

    host = Headers(scope=scope).get("host", "")
    hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host
    return is_sandbox_host(hostname) and sandbox_route_allowed(
        str(scope.get("path") or ""), str(scope.get("method") or "").upper()
    )


def configure_bearer_auth(app: FastAPI) -> None:
    """Configure bearer admission, the cross-site origin guard, and the peer-address seam."""

    app.state.bearer_token = configured_bearer_token()
    app.state.peer_address_getter = peer_address_from_scope
    # Inner to the bearer check: a request admitted without a valid token
    # still may not change state from an untrusted web page.
    from clio_agent.gact.origin_guard import OriginGuardMiddleware  # noqa: PLC0415

    app.add_middleware(OriginGuardMiddleware, state=app.state)
    app.add_middleware(BearerAuthMiddleware, state=app.state)


class OpenBindRefused(SystemExit):
    """``serve`` was asked to listen beyond loopback with no bearer token configured."""


def refuse_open_bind(host: str) -> None:
    """Refuse to serve a non-loopback address without a bearer token somebody chose.

    The key CLIO makes for itself is known on this computer only. A person who opens CLIO to
    the network needs one to give out.
    Set ``CLIO_GACT_BEARER_TOKEN`` (or ``gact.auth.bearer_token``) to serve one.
    """

    text = host.strip().strip("[]")
    if text == "localhost" or is_loopback_address(text) or configured_bearer_token():
        return
    raise OpenBindRefused(
        f"refusing to serve on {host}: no bearer token is configured, so nobody on another "
        "computer could sign in. Set CLIO_GACT_BEARER_TOKEN or bind 127.0.0.1."
    )
