"""Admission authentication for the GACT HTTP surface."""

from __future__ import annotations

import base64
import hmac
import ipaddress
import os
from collections.abc import Callable
from typing import Any

from clio_schemas.vault import VaultError
from fastapi import FastAPI
from starlette.datastructures import Headers, QueryParams, State
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from clio_agent import conf
from clio_agent.gact.peer_user import loopback_peer_is_server_user
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.policy import is_view_route
from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError, get_vault

PeerAddressGetter = Callable[[Scope], str | None]
PeerUserCheck = Callable[[Scope], bool]

_GACT_BEARER_SCOPE_KEY = "gact-auth/bearer_token"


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


def loopback_requires_token() -> bool:
    """Whether loopback peers must present the bearer token too.

    Set when a reverse proxy on the same host forwards requests from the network
    (the clio-web image published beyond loopback): every request then arrives
    from the proxy over loopback, as this server's own user.
    """

    return conf.as_bool(
        conf.resolve(
            "gact.auth.loopback_requires_token",
            env="CLIO_GACT_LOOPBACK_REQUIRES_TOKEN",
            default=False,
        )
    )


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
    message: str = "A valid bearer token is required for remote access.",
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


class BearerAuthMiddleware:
    """Require the configured bearer token from every HTTP peer but this server's own user.

    A loopback peer is admitted without the token only when its socket belongs to
    the account this server runs as (:mod:`clio_agent.gact.peer_user`). Another
    account's loopback connection is handled like a remote peer. With no token
    configured, remote peers are admitted as before (``serve`` refuses to bind
    beyond loopback without one), and another account's loopback peer is refused,
    since it has no way to authenticate.
    """

    def __init__(self, app: ASGIApp, *, token: str | None, state: State) -> None:
        self._app = app
        self._token = token
        self._state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        getter: PeerAddressGetter = getattr(
            self._state,
            "peer_address_getter",
            peer_address_from_scope,
        )
        loopback = is_loopback_address(getter(scope))
        if loopback and not getattr(self._state, "loopback_requires_token", False):
            same_user: PeerUserCheck = getattr(
                self._state, "peer_user_check", loopback_peer_is_server_user
            )
            if same_user(scope):
                await self._app(scope, receive, send)
                return
        elif self._token is None:
            await self._app(scope, receive, send)
            return

        downloads = getattr(self._state, "session_export_downloads", None)
        if downloads is not None and downloads.admits(scope.get("method"), scope.get("path", "")):
            # The authenticated prepare endpoint mints a one-use capability
            # for one ZIP. Browser downloads need no reusable bearer in URLs.
            await self._app(scope, receive, send)
            return

        supplied_token = _request_bearer_token(scope)
        if self._token is not None and hmac.compare_digest(supplied_token, self._token):
            await self._app(scope, receive, send)
            return

        if _sandbox_document_or_service(scope):
            # An MCP App's sandbox and service routes are bound by the app's
            # capability in the URL; a frame cannot carry the bearer header.
            await self._app(scope, receive, send)
            return

        if is_view_route(str(scope.get("method") or ""), str(scope.get("path") or "")):
            # A plugin page's two routes are bound by the opening in their path; a frame
            # cannot carry the bearer header.
            await self._app(scope, receive, send)
            return

        if loopback and not getattr(self._state, "loopback_requires_token", False):
            await _authentication_refusal(
                "This connection comes from another account on this computer; "
                "it needs this server's bearer token."
            )(scope, receive, send)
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

    token = configured_bearer_token()
    app.state.bearer_token = token
    app.state.peer_address_getter = peer_address_from_scope
    app.state.peer_user_check = loopback_peer_is_server_user
    app.state.loopback_requires_token = token is not None and loopback_requires_token()
    # Inner to the bearer check: a request admitted without a valid token
    # (loopback, or no token configured) still may not change state from an
    # untrusted web page.
    from clio_agent.gact.origin_guard import OriginGuardMiddleware  # noqa: PLC0415

    app.add_middleware(OriginGuardMiddleware, state=app.state)
    app.add_middleware(BearerAuthMiddleware, token=token, state=app.state)


class OpenBindRefused(SystemExit):
    """``serve`` was asked to listen beyond loopback with no bearer token configured."""


def refuse_open_bind(host: str) -> None:
    """Refuse to serve a non-loopback address without a bearer token.

    Loopback peers are admitted without a token, and the Host check only stops
    browsers. Without a token, a server bound to ``0.0.0.0`` would hand anyone on
    the network the install, trust and approval routes, so it does not start.
    Set ``CLIO_GACT_BEARER_TOKEN`` (or ``gact.auth.bearer_token``) to serve one.
    """

    text = host.strip().strip("[]")
    if text == "localhost" or is_loopback_address(text) or configured_bearer_token():
        return
    raise OpenBindRefused(
        f"refusing to serve on {host}: no bearer token is configured, so anyone who can "
        "reach this address could install and trust plugins. Set CLIO_GACT_BEARER_TOKEN "
        "or bind 127.0.0.1."
    )
