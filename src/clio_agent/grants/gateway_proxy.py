"""Workstation-side and remote-side ``gateway_proxy`` over ``clio.issuer.v1``.

Implements §8 ``gateway_proxy`` so long-lived provider API keys (OpenAI,
Anthropic, OpenRouter, Gemini, etc.) NEVER leave the user's workstation:

1. On the workstation, :class:`WorkstationGatewayProxy` mints an ephemeral,
   RAM-only ``gateway_ticket`` bound to ``(grant_id, provider_id, secret_key)``.
   It never returns the raw API key over the relay.
2. On the remote host (e.g., Ares), :class:`RemoteGatewayHttpProxy` binds a
   local loopback HTTP server (``127.0.0.1:0``) at ``/gateway/<provider_id>/...``.
   Provider SDKs (LiteLLM / OpenAI / Anthropic) talk to that loopback URL using
   the ephemeral ticket as their key.
3. Each local HTTP request is wrapped into an opaque ``clio.issuer.v1`` NDJSON
   frame (``method="gateway_http"``), forwarded over ``clio-relay`` to the
   workstation's :class:`WorkstationGatewayProxy`, which validates the ticket,
   checks policy and revocation, injects the real API key from ``SecretStore``
   locally, calls the provider's declarative upstream HTTPS endpoint, and
   returns the response.
4. On grant revocation or policy lock, tickets are purged immediately on both
   sides; any in-flight or subsequent request fails closed with HTTP 403
   ``grant_revoked``.

Zero imports from ``gact``, ``providers``, ``tools``, or ``arc``.
"""

from __future__ import annotations

import base64
import contextlib
import http.server
import json
import logging
import os
import secrets
import socketserver
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from clio_schemas.grants import ISSUER_WIRE_SCHEMA_VERSION

from clio_agent.grants.errors import GrantError

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_GATEWAY_UPSTREAMS",
    "GATEWAY_HTTP_METHOD",
    "GatewayUpstreamSpec",
    "RemoteGatewayHttpProxy",
    "WorkstationGatewayProxy",
]

GATEWAY_HTTP_METHOD = "gateway_http"

# Keep serialized JSON frames well inside clio-relay's 1 MiB NDJSON frame cap.
_MAX_REQUEST_BODY_BYTES = 512 * 1024
_MAX_RESPONSE_BODY_BYTES = 640 * 1024
_DEFAULT_HTTP_TIMEOUT_S = 120.0
_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"})
_STRIPPED_REQUEST_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-goog-api-key",
        "api-key",
        "host",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "accept-encoding",
    }
)
_STRIPPED_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-encoding",
        "content-length",
    }
)


@dataclass(frozen=True)
class GatewayUpstreamSpec:
    """Declarative upstream HTTP forwarding specification for one ``gateway_proxy`` provider."""

    provider_id: str
    base_url: str
    auth_header: str = "Authorization"
    auth_prefix: str = "Bearer "
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    base_url_env_var: str = ""
    client_path_suffix: str = "/v1"

    def resolved_base_url(self) -> str:
        """Return the active upstream base URL (honoring standard provider base-URL env var)."""
        raw = self.base_url
        if self.base_url_env_var:
            override = os.environ.get(self.base_url_env_var, "").strip()
            if override:
                raw = override
        cleaned = raw.rstrip("/")
        suffix = self.client_path_suffix.rstrip("/")
        if suffix and cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
        return cleaned


DEFAULT_GATEWAY_UPSTREAMS: dict[str, GatewayUpstreamSpec] = {
    "openai": GatewayUpstreamSpec(
        provider_id="openai",
        base_url="https://api.openai.com",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="OPENAI_BASE_URL",
        client_path_suffix="/v1",
    ),
    "anthropic": GatewayUpstreamSpec(
        provider_id="anthropic",
        base_url="https://api.anthropic.com",
        auth_header="x-api-key",
        auth_prefix="",
        extra_headers={"anthropic-version": "2023-06-01"},
        base_url_env_var="ANTHROPIC_BASE_URL",
        client_path_suffix="",
    ),
    "openrouter": GatewayUpstreamSpec(
        provider_id="openrouter",
        base_url="https://openrouter.ai/api",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="OPENROUTER_BASE_URL",
        client_path_suffix="/v1",
    ),
    "gemini": GatewayUpstreamSpec(
        provider_id="gemini",
        base_url="https://generativelanguage.googleapis.com",
        auth_header="x-goog-api-key",
        auth_prefix="",
        base_url_env_var="GEMINI_BASE_URL",
        client_path_suffix="/v1beta",
    ),
    "deepseek": GatewayUpstreamSpec(
        provider_id="deepseek",
        base_url="https://api.deepseek.com",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="DEEPSEEK_BASE_URL",
        client_path_suffix="/v1",
    ),
    "xai": GatewayUpstreamSpec(
        provider_id="xai",
        base_url="https://api.x.ai",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="XAI_BASE_URL",
        client_path_suffix="/v1",
    ),
    "mistral": GatewayUpstreamSpec(
        provider_id="mistral",
        base_url="https://api.mistral.ai",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="MISTRAL_BASE_URL",
        client_path_suffix="/v1",
    ),
    "groq": GatewayUpstreamSpec(
        provider_id="groq",
        base_url="https://api.groq.com/openai",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="GROQ_BASE_URL",
        client_path_suffix="/v1",
    ),
    "perplexity": GatewayUpstreamSpec(
        provider_id="perplexity",
        base_url="https://api.perplexity.ai",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="PERPLEXITY_BASE_URL",
        client_path_suffix="",
    ),
    "together": GatewayUpstreamSpec(
        provider_id="together",
        base_url="https://api.together.xyz",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="TOGETHER_BASE_URL",
        client_path_suffix="/v1",
    ),
    "fireworks": GatewayUpstreamSpec(
        provider_id="fireworks",
        base_url="https://api.fireworks.ai/inference",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="FIREWORKS_BASE_URL",
        client_path_suffix="/v1",
    ),
    "moonshot": GatewayUpstreamSpec(
        provider_id="moonshot",
        base_url="https://api.moonshot.ai",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="MOONSHOT_BASE_URL",
        client_path_suffix="/v1",
    ),
    "dashscope": GatewayUpstreamSpec(
        provider_id="dashscope",
        base_url="https://dashscope.aliyuncs.com/compatible-mode",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="DASHSCOPE_BASE_URL",
        client_path_suffix="/v1",
    ),
    "cohere": GatewayUpstreamSpec(
        provider_id="cohere",
        base_url="https://api.cohere.com",
        auth_header="Authorization",
        auth_prefix="Bearer ",
        base_url_env_var="COHERE_BASE_URL",
        client_path_suffix="/v2",
    ),
}


@dataclass(frozen=True)
class _GatewayTicket:
    ticket: str
    grant_id: str
    provider_id: str
    target_site: str
    expires_at_s: float
    secret_loader: Callable[[], str | None]


def _normalize_relative_path(raw_path: str) -> str:
    """Validate and normalize a relative HTTP path + query (prevents SSRF/host smuggling)."""
    path = raw_path.strip()
    if not path or not path.startswith("/"):
        raise GrantError(
            "grant_malformed",
            f"Gateway HTTP path must start with '/', got {raw_path!r}.",
        )
    if path.startswith("//") or "://" in path or "\r" in path or "\n" in path:
        raise GrantError(
            "grant_malformed",
            "Gateway HTTP path cannot contain scheme, authority, or control characters.",
        )
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc:
        raise GrantError(
            "grant_malformed",
            "Gateway HTTP path must be relative without a host.",
        )
    segments = [seg for seg in parsed.path.split("/") if seg]
    if any(seg == ".." for seg in segments):
        raise GrantError(
            "grant_malformed",
            "Gateway HTTP path cannot contain '..' traversal segments.",
        )
    return path


class WorkstationGatewayProxy:
    """Workstation-side ``gateway_proxy`` ticket registry and HTTPS forwarder.

    Keeps raw long-lived API keys strictly inside the workstation process; remote
    agents receive only short-lived RAM-only tickets (``clio-gt-...``).
    """

    def __init__(
        self,
        *,
        upstreams: Mapping[str, GatewayUpstreamSpec] | None = None,
        http_timeout_s: float = _DEFAULT_HTTP_TIMEOUT_S,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._upstreams: dict[str, GatewayUpstreamSpec] = dict(
            upstreams or DEFAULT_GATEWAY_UPSTREAMS
        )
        self._timeout_s = float(http_timeout_s)
        self._custom_client = http_client
        self._lock = threading.RLock()
        self._tickets: dict[str, _GatewayTicket] = {}
        self._revoked_grants: dict[str, str] = {}

    def register_upstream(self, spec: GatewayUpstreamSpec) -> None:
        with self._lock:
            self._upstreams[spec.provider_id.strip().lower()] = spec

    def upstream_for(self, provider_id: str) -> GatewayUpstreamSpec | None:
        with self._lock:
            return self._upstreams.get(provider_id.strip().lower())

    def mint_ticket(
        self,
        *,
        grant_id: str,
        provider_id: str,
        target_site: str,
        expires_at_s: float,
        secret_loader: Callable[[], str | None],
    ) -> str:
        """Mint an ephemeral RAM-only ticket bound to ``grant_id`` and ``provider_id``."""
        norm = provider_id.strip().lower()
        with self._lock:
            if norm not in self._upstreams:
                raise GrantError(
                    "provider_not_supported",
                    f"No gateway_proxy upstream specification registered for '{norm}'.",
                    detail={"provider_id": norm},
                )
            if grant_id in self._revoked_grants:
                raise GrantError(
                    "grant_revoked",
                    f"Grant '{grant_id}' has been revoked ({self._revoked_grants[grant_id]}).",
                    detail={"grant_id": grant_id, "provider_id": norm},
                )
            self._prune_expired_locked(now=time.time())
            ticket = f"clio-gt-{secrets.token_hex(24)}"
            self._tickets[ticket] = _GatewayTicket(
                ticket=ticket,
                grant_id=grant_id,
                provider_id=norm,
                target_site=target_site,
                expires_at_s=float(expires_at_s),
                secret_loader=secret_loader,
            )
            return ticket

    def revoke_grant(self, grant_id: str, *, reason: str = "revoked") -> int:
        """Immediately purge every ticket belonging to ``grant_id``."""
        with self._lock:
            self._revoked_grants[grant_id] = reason
            stale = [tok for tok, rec in self._tickets.items() if rec.grant_id == grant_id]
            for tok in stale:
                self._tickets.pop(tok, None)
            return len(stale)

    def revoke_all(self, *, reason: str = "issuer_lock") -> int:
        with self._lock:
            count = len(self._tickets)
            for rec in self._tickets.values():
                self._revoked_grants[rec.grant_id] = reason
            self._tickets.clear()
            return count

    def active_ticket_count(self, *, grant_id: str | None = None) -> int:
        now = time.time()
        with self._lock:
            self._prune_expired_locked(now=now)
            if grant_id is None:
                return len(self._tickets)
            return sum(1 for rec in self._tickets.values() if rec.grant_id == grant_id)

    def _prune_expired_locked(self, *, now: float) -> None:
        expired = [tok for tok, rec in self._tickets.items() if rec.expires_at_s <= now]
        for tok in expired:
            self._tickets.pop(tok, None)

    def forward_request(
        self,
        payload: Mapping[str, Any],
        *,
        target_site: str | None = None,
        is_grant_revoked: Callable[[str], bool] | None = None,
    ) -> dict[str, Any]:
        """Validate a ``gateway_http`` frame payload and forward it to the provider upstream."""
        ticket_str = str(payload.get("ticket") or "").strip()
        if not ticket_str:
            raise GrantError(
                "grant_malformed",
                "gateway_http request is missing required 'ticket'.",
            )

        now = time.time()
        with self._lock:
            record = self._tickets.get(ticket_str)
            if record is None:
                hint_grant_id = str(payload.get("grant_id") or "").strip()
                if hint_grant_id and hint_grant_id in self._revoked_grants:
                    raise GrantError(
                        "grant_revoked",
                        (
                            f"Grant '{hint_grant_id}' has been revoked "
                            f"({self._revoked_grants[hint_grant_id]})."
                        ),
                        detail={"grant_id": hint_grant_id},
                    )
                raise GrantError(
                    "grant_revoked",
                    "Gateway ticket is unknown, expired, or has been revoked.",
                )
            if record.grant_id in self._revoked_grants:
                self._tickets.pop(ticket_str, None)
                raise GrantError(
                    "grant_revoked",
                    (
                        f"Grant '{record.grant_id}' has been revoked "
                        f"({self._revoked_grants[record.grant_id]})."
                    ),
                    detail={"grant_id": record.grant_id, "provider_id": record.provider_id},
                )
            if record.expires_at_s <= now:
                self._tickets.pop(ticket_str, None)
                raise GrantError(
                    "grant_expired",
                    f"Gateway ticket for '{record.provider_id}' has expired.",
                    retryable=True,
                    detail={"grant_id": record.grant_id, "provider_id": record.provider_id},
                )
            spec = self._upstreams.get(record.provider_id)

        if is_grant_revoked is not None and is_grant_revoked(record.grant_id):
            self.revoke_grant(record.grant_id, reason="revoked")
            raise GrantError(
                "grant_revoked",
                f"Grant '{record.grant_id}' has been revoked.",
                detail={"grant_id": record.grant_id, "provider_id": record.provider_id},
            )

        if target_site and record.target_site not in {target_site, "local"}:
            raise GrantError(
                "issuer_policy_denied",
                (
                    f"Gateway ticket for grant '{record.grant_id}' targets site "
                    f"'{record.target_site}', not '{target_site}'."
                ),
                detail={"grant_id": record.grant_id, "stream_site": target_site},
            )

        requested_provider = str(payload.get("provider_id") or "").strip().lower()
        if requested_provider and requested_provider != record.provider_id:
            raise GrantError(
                "grant_permission_denied",
                (
                    f"Gateway ticket is bound to provider '{record.provider_id}', "
                    f"not '{requested_provider}'."
                ),
                detail={"grant_id": record.grant_id, "provider_id": record.provider_id},
            )

        if spec is None:
            raise GrantError(
                "provider_not_supported",
                f"No gateway_proxy upstream configured for '{record.provider_id}'.",
                detail={"provider_id": record.provider_id},
            )

        method = str(payload.get("http_method") or "POST").strip().upper()
        if method not in _ALLOWED_HTTP_METHODS:
            raise GrantError(
                "grant_malformed",
                f"Unsupported gateway_http method {method!r}.",
            )
        rel_path = _normalize_relative_path(str(payload.get("path") or ""))

        body_b64 = str(payload.get("body_b64") or "")
        try:
            body_bytes = base64.b64decode(body_b64.encode("ascii")) if body_b64 else b""
        except Exception as exc:  # noqa: BLE001
            raise GrantError(
                "grant_malformed",
                f"Invalid base64 body_b64 in gateway_http request: {exc}",
            ) from exc
        if len(body_bytes) > _MAX_REQUEST_BODY_BYTES:
            raise GrantError(
                "grant_budget_exhausted",
                f"gateway_http request body exceeds {_MAX_REQUEST_BODY_BYTES} bytes.",
            )

        raw_secret = record.secret_loader()
        if not raw_secret or not raw_secret.strip():
            raise GrantError(
                "provider_credential_unavailable",
                f"Stored credential for '{record.provider_id}' is no longer available.",
                detail={"provider_id": record.provider_id},
            )

        forward_headers: dict[str, str] = {}
        raw_headers = payload.get("headers")
        if isinstance(raw_headers, Mapping):
            for key, val in raw_headers.items():
                k = str(key).strip()
                if not k or k.lower() in _STRIPPED_REQUEST_HEADERS:
                    continue
                forward_headers[k] = str(val)

        for key, val in spec.extra_headers.items():
            if not any(existing.lower() == key.lower() for existing in forward_headers):
                forward_headers[key] = val
        forward_headers[spec.auth_header] = f"{spec.auth_prefix}{raw_secret.strip()}"

        base_url = spec.resolved_base_url()
        if base_url.endswith("/v1") and rel_path.startswith("/v1/"):
            upstream_url = f"{base_url}{rel_path[3:]}"
        else:
            upstream_url = f"{base_url}{rel_path}"

        try:
            if self._custom_client is not None:
                resp = self._custom_client.request(
                    method,
                    upstream_url,
                    headers=forward_headers,
                    content=body_bytes if body_bytes else None,
                    timeout=self._timeout_s,
                )
            else:
                with httpx.Client(timeout=self._timeout_s, follow_redirects=False) as client:
                    resp = client.request(
                        method,
                        upstream_url,
                        headers=forward_headers,
                        content=body_bytes if body_bytes else None,
                    )
        except httpx.HTTPError as exc:
            raise GrantError(
                "transport_unavailable",
                f"Upstream gateway request to '{record.provider_id}' failed: {exc}",
                retryable=True,
                detail={"provider_id": record.provider_id},
            ) from exc

        resp_body = resp.content
        if len(resp_body) > _MAX_RESPONSE_BODY_BYTES:
            raise GrantError(
                "transport_unavailable",
                (
                    f"Upstream response from '{record.provider_id}' "
                    f"({len(resp_body)} bytes) exceeds relay frame cap."
                ),
                detail={"provider_id": record.provider_id},
            )

        resp_headers = {
            k: v for k, v in resp.headers.items() if k.lower() not in _STRIPPED_RESPONSE_HEADERS
        }
        return {
            "status_code": int(resp.status_code),
            "headers": resp_headers,
            "body_b64": base64.b64encode(resp_body).decode("ascii"),
        }


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RemoteGatewayHttpProxy:
    """Loopback HTTP proxy on the remote host forwarding ``gateway_proxy`` calls over the relay.

    Binds strictly to ``127.0.0.1:0`` and serves ``/gateway/<provider_id>/...``.
    Every request checks revocation first and forwards over ``clio.issuer.v1``
    using ``method="gateway_http"`` so raw API keys never leave the workstation.
    """

    def __init__(
        self,
        *,
        grant_id: str,
        acquire_ticket: Callable[[str], tuple[str, str]],
        send_gateway_http: Callable[[dict[str, Any]], dict[str, Any]],
        is_revoked: Callable[[], tuple[bool, str]],
    ) -> None:
        self._grant_id = grant_id
        self._acquire_ticket = acquire_ticket
        self._send_gateway_http = send_gateway_http
        self._is_revoked = is_revoked
        self._lock = threading.RLock()
        self._server: _ThreadedHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    @property
    def base_url(self) -> str:
        port = self.start()
        return f"http://127.0.0.1:{port}"

    def endpoint_for(self, provider_id: str, *, include_client_suffix: bool = True) -> str:
        norm = provider_id.strip().lower()
        root = f"{self.base_url}/gateway/{norm}"
        if not include_client_suffix:
            return root
        spec = DEFAULT_GATEWAY_UPSTREAMS.get(norm)
        suffix = spec.client_path_suffix if spec is not None else "/v1"
        return f"{root}{suffix}"

    def start(self) -> int:
        with self._lock:
            if self._server is not None and self._port > 0:
                return self._port
            proxy = self

            class _Handler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    logger.debug("remote_gateway_http " + format, *args)

                def _dispatch(self) -> None:
                    proxy._handle_http(self)

                do_GET = _dispatch
                do_POST = _dispatch
                do_PUT = _dispatch
                do_PATCH = _dispatch
                do_DELETE = _dispatch
                do_HEAD = _dispatch

            srv = _ThreadedHTTPServer(("127.0.0.1", 0), _Handler)
            self._server = srv
            self._port = int(srv.server_address[1])
            self._thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.2},
                name=f"clio-remote-gw-{self._port}",
                daemon=True,
            )
            self._thread.start()
            return self._port

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            self._server = None
            self._port = 0
        if srv is not None:
            with contextlib.suppress(Exception):
                srv.shutdown()
            with contextlib.suppress(Exception):
                srv.server_close()

    def _write_json_error(
        self,
        handler: http.server.BaseHTTPRequestHandler,
        *,
        status: int,
        code: str,
        message: str,
    ) -> None:
        body = json.dumps(
            {
                "error": {
                    "code": code,
                    "type": code,
                    "message": f"{code}: {message}",
                }
            }
        ).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(body)

    def _handle_http(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        revoked, reason = self._is_revoked()
        if revoked:
            self._write_json_error(
                handler,
                status=403,
                code="grant_revoked",
                message=f"Grant '{self._grant_id}' has been revoked ({reason}).",
            )
            return

        prefix = "/gateway/"
        if not handler.path.startswith(prefix):
            self._write_json_error(
                handler,
                status=404,
                code="grant_malformed",
                message="Expected path '/gateway/<provider_id>/...'.",
            )
            return

        remainder = handler.path[len(prefix) :]
        slash = remainder.find("/")
        if slash <= 0:
            self._write_json_error(
                handler,
                status=400,
                code="grant_malformed",
                message="Missing provider_id or upstream path.",
            )
            return
        provider_id = remainder[:slash].strip().lower()
        upstream_path = remainder[slash:]

        content_len_raw = handler.headers.get("Content-Length", "0")
        try:
            content_len = int(content_len_raw)
        except ValueError:
            content_len = 0
        if content_len < 0 or content_len > _MAX_REQUEST_BODY_BYTES:
            self._write_json_error(
                handler,
                status=413,
                code="grant_budget_exhausted",
                message="Request payload exceeds relay gateway frame limit.",
            )
            return
        body_bytes = handler.rfile.read(content_len) if content_len > 0 else b""

        # Extract caller ticket or refresh from RemoteGrantSession.
        ticket = _extract_caller_ticket(dict(handler.headers.items()))
        if not ticket.startswith("clio-gt-"):
            try:
                ticket, _ = self._acquire_ticket(provider_id)
            except GrantError as exc:
                status = 403 if exc.code in {"grant_revoked", "issuer_policy_denied"} else 502
                self._write_json_error(
                    handler,
                    status=status,
                    code=exc.code,
                    message=exc.message,
                )
                return

        forward_headers = {
            k: v for k, v in handler.headers.items() if k.lower() not in _STRIPPED_REQUEST_HEADERS
        }

        frame_payload = {
            "schema_version": ISSUER_WIRE_SCHEMA_VERSION,
            "grant_id": self._grant_id,
            "provider_id": provider_id,
            "ticket": ticket,
            "http_method": handler.command.upper(),
            "path": upstream_path,
            "headers": forward_headers,
            "body_b64": base64.b64encode(body_bytes).decode("ascii") if body_bytes else "",
        }
        try:
            resp = self._send_gateway_http(frame_payload)
        except GrantError as exc:
            status = 403 if exc.code in {"grant_revoked", "issuer_policy_denied"} else 502
            self._write_json_error(
                handler,
                status=status,
                code=exc.code,
                message=exc.message,
            )
            return

        status_code = int(resp.get("status_code") or 502)
        raw_resp_b64 = str(resp.get("body_b64") or "")
        resp_bytes = base64.b64decode(raw_resp_b64.encode("ascii")) if raw_resp_b64 else b""
        handler.send_response(status_code)
        resp_headers = resp.get("headers")
        if isinstance(resp_headers, Mapping):
            for k, v in resp_headers.items():
                if str(k).lower() in _STRIPPED_RESPONSE_HEADERS:
                    continue
                handler.send_header(str(k), str(v))
        handler.send_header("Content-Length", str(len(resp_bytes)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command != "HEAD" and resp_bytes:
            handler.wfile.write(resp_bytes)


def _extract_caller_ticket(headers: Mapping[str, str]) -> str:
    auth = str(headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    for name in ("x-api-key", "x-goog-api-key", "api-key"):
        val = str(headers.get(name) or "").strip()
        if val:
            return val
    return ""
