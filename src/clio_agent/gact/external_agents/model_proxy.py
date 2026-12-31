"""Loopback-only vault-backed model proxy for external agents.

Binds strictly to ``127.0.0.1:0``, issues short-lived revocable per-session
tokens, lists models from CLIO's vault/provider catalog, and resolves fresh
upstream credentials on every request so sign-out, vault lock, or vault reset
takes effect immediately without leaking secrets to external agent files.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from clio_agent.gact.external_agents import proxy_wire
from clio_agent.gact.external_agents.embedded_server import LoopbackService
from clio_agent.gact.external_agents.proxy_wire import ProxyUsage, add_usage
from clio_agent.gact.off_loop import join_cleanup
from clio_agent.providers.codex.errors import CodexAuthError
from clio_agent.providers.http_wire import (
    WireProtocol,
    WireRoute,
    WireRouteError,
    list_provider_models,
    wire_route,
)
from clio_agent.providers.wire_endpoints import (
    advertised_endpoint_for_protocol,
    supported_protocols_from_endpoints,
)
from clio_agent.runtime.certificates import tls_context

logger = logging.getLogger(__name__)

UsageCallback = Callable[[str, ProxyUsage], None]
FailureCallback = Callable[[dict[str, Any]], None]

_PATH_PROTOCOL: dict[str, WireProtocol] = {
    "/v1/chat/completions": "openai-chat-completions",
    "/v1/responses": "openai-responses",
    "/v1/messages": "anthropic-messages",
}
TRANSIENT_BUDGET = 4
_RETRY_BUDGET_STATUS = 424
_MAX_FAILURES_KEPT = 50
_DEFAULT_TOKEN_TTL_S = 3600.0
_UPSTREAM_TIMEOUT = httpx.Timeout(120.0, connect=15.0)
_PASSED_HEADERS = ("retry-after", "x-request-id", "request-id")


def _row_supports_protocol(row: dict[str, Any], protocol: WireProtocol) -> bool:
    """Return True if a ``/v1/models`` row is explicitly compatible with ``protocol``."""
    protocols, has_explicit = supported_protocols_from_endpoints(row.get("supported_endpoints"))
    if has_explicit:
        return protocol in protocols
    row_proto = str(row.get("wire_protocol") or "").strip()
    if row_proto:
        return row_proto == protocol
    return False


def _route_supports_protocol(route: WireRoute, protocol: WireProtocol) -> bool:
    """Return True if ``route`` can validly serve an incoming request for ``protocol``."""
    raw_eps = (
        route.model_metadata.get("supported_endpoints")
        if isinstance(route.model_metadata, dict)
        else None
    )
    protocols, has_explicit = supported_protocols_from_endpoints(raw_eps)
    if has_explicit:
        return protocol in protocols
    return route.protocol == protocol


def _build_upstream_url(route: WireRoute, protocol: WireProtocol, request_path: str) -> str:
    """Join ``route.api_base`` with the provider's advertised endpoint path for ``protocol``."""
    base = route.api_base.rstrip("/")
    raw_eps = (
        route.model_metadata.get("supported_endpoints")
        if isinstance(route.model_metadata, dict)
        else None
    )
    chosen_endpoint = advertised_endpoint_for_protocol(raw_eps, protocol)
    if not chosen_endpoint:
        if protocol == "anthropic-messages" and not base.endswith("/v1"):
            chosen_endpoint = request_path
        else:
            chosen_endpoint = request_path.removeprefix("/v1")
    if base.endswith("/v1") and chosen_endpoint.startswith("/v1/"):
        chosen_endpoint = chosen_endpoint.removeprefix("/v1")
    if not chosen_endpoint.startswith("/"):
        chosen_endpoint = f"/{chosen_endpoint}"
    return f"{base}{chosen_endpoint}"


@dataclass(frozen=True)
class _SessionGrant:
    session_id: str
    token: str
    provider_id: str
    model_id: str
    wire_protocol: WireProtocol
    expires_at: float


class ExternalModelProxy(LoopbackService):
    """Single loopback ASGI proxy serving short-lived revocable grants per session."""

    def __init__(
        self,
        *,
        upstream_transport: httpx.AsyncBaseTransport | None = None,
        on_usage: UsageCallback | None = None,
        on_failure: FailureCallback | None = None,
        transient_budget: int = TRANSIENT_BUDGET,
    ) -> None:
        super().__init__()
        self._upstream_transport = upstream_transport
        self._on_usage = on_usage
        self._on_failure = on_failure
        self._transient_budget = transient_budget
        self._transient_streak = 0
        self._start_lock = asyncio.Lock()
        self._grants_lock = threading.Lock()
        self._grants_by_session: dict[str, _SessionGrant] = {}
        self._client: httpx.AsyncClient | None = None
        self.usage: ProxyUsage = ProxyUsage()
        self.failures: list[dict[str, Any]] = []
        self.failure_count: int = 0

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def issue_token(
        self,
        session_id: str,
        *,
        provider_id: str,
        model_id: str,
        wire_protocol: WireProtocol = "openai-chat-completions",
        ttl_s: float = _DEFAULT_TOKEN_TTL_S,
    ) -> str:
        token = secrets.token_urlsafe(32)
        grant = _SessionGrant(
            session_id=session_id,
            token=token,
            provider_id=provider_id,
            model_id=model_id,
            wire_protocol=wire_protocol,
            expires_at=time.monotonic() + max(30.0, ttl_s),
        )
        with self._grants_lock:
            self._grants_by_session[session_id] = grant
        return token

    def has_valid_grant(
        self,
        session_id: str,
        token: str,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
        wire_protocol: WireProtocol | None = None,
    ) -> bool:
        """Return True iff ``token`` is still the active, unexpired grant for ``session_id``."""
        if not token:
            return False
        now = time.monotonic()
        with self._grants_lock:
            grant = self._grants_by_session.get(session_id)
            if grant is None:
                return False
            if now >= grant.expires_at:
                self._grants_by_session.pop(session_id, None)
                return False
            if not hmac.compare_digest(grant.token, token):
                return False
            if provider_id is not None and grant.provider_id != provider_id:
                return False
            if model_id is not None and grant.model_id != model_id:
                return False
            if wire_protocol is not None and grant.wire_protocol != wire_protocol:
                return False
            return True

    def revoke_session(self, session_id: str) -> None:
        with self._grants_lock:
            self._grants_by_session.pop(session_id, None)

    def revoke_all(self) -> None:
        with self._grants_lock:
            self._grants_by_session.clear()

    def _authenticate(self, request: Request) -> _SessionGrant | None:
        auth = request.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        presented = bearer or request.headers.get("x-api-key", "").strip()
        if not presented:
            return None
        now = time.monotonic()
        with self._grants_lock:
            for grant in list(self._grants_by_session.values()):
                if hmac.compare_digest(presented, grant.token):
                    if now >= grant.expires_at:
                        self._grants_by_session.pop(grant.session_id, None)
                        return None
                    return grant
        return None

    def _record_usage(self, grant: _SessionGrant, delta: ProxyUsage) -> None:
        if delta.total_tokens == 0 and delta.cost_usd is None:
            return
        self.usage = add_usage(self.usage, delta)
        if self._on_usage is not None:
            self._on_usage(f"{grant.provider_id}/{grant.model_id}", delta)

    def _record_failure(
        self,
        grant: _SessionGrant | None,
        reason: str,
        status: int,
        message: str,
        **extra: str | float | bool,
    ) -> None:
        entry = {
            "reason": reason,
            "status": status,
            "message": message,
            "provider_id": grant.provider_id if grant else "",
            "model_id": grant.model_id if grant else "",
            **extra,
        }
        self.failures = [*self.failures, entry][-_MAX_FAILURES_KEPT:]
        self.failure_count += 1
        logger.warning(
            "external_model_proxy_failure reason=%s status=%s provider=%s model=%s: %s",
            reason,
            status,
            entry["provider_id"],
            entry["model_id"],
            message,
        )
        if self._on_failure is not None:
            self._on_failure(entry)

    async def _handle_models(self, request: Request) -> Response:
        grant = self._authenticate(request)
        if grant is None:
            return JSONResponse(
                proxy_wire.error_body(
                    "openai-chat-completions", "unauthorized", "invalid or revoked CLIO proxy token"
                ),
                status_code=401,
            )
        try:
            rows = await asyncio.to_thread(
                list_provider_models, grant.provider_id, default_model_id=grant.model_id
            )
        except WireRouteError as exc:
            status = (
                401
                if exc.reason
                in {
                    "copilot_not_signed_in",
                    "copilot_vault_locked",
                    "copilot_auth_failed",
                    "provider_unauthenticated",
                }
                else 503
            )
            self._record_failure(grant, exc.reason, status, str(exc))
            return JSONResponse(
                proxy_wire.error_body("openai-chat-completions", exc.reason, str(exc)),
                status_code=status,
            )
        compatible = [row for row in rows if _row_supports_protocol(row, grant.wire_protocol)]
        if rows and not compatible:
            msg = (
                f"No {grant.provider_id} models support wire protocol {grant.wire_protocol!r} "
                f"(selected model: {grant.model_id!r})."
            )
            self._record_failure(grant, "model_protocol_unsupported", 400, msg)
            return JSONResponse(
                proxy_wire.error_body(grant.wire_protocol, "model_protocol_unsupported", msg),
                status_code=400,
            )
        return JSONResponse({"object": "list", "data": compatible})

    async def _handle_forward(self, request: Request) -> Response:
        protocol = _PATH_PROTOCOL[request.url.path]
        grant = self._authenticate(request)
        if grant is None:
            return JSONResponse(
                proxy_wire.error_body(
                    protocol, "unauthorized", "invalid or revoked CLIO proxy token"
                ),
                status_code=401,
            )
        body = await request.body()
        requested_model = grant.model_id
        parsed: dict[str, Any] | None = None
        with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
            raw_parsed = json.loads(body)
            if isinstance(raw_parsed, dict):
                parsed = raw_parsed
                if isinstance(parsed.get("model"), str) and parsed["model"].strip():
                    requested_model = parsed["model"].strip()
        try:
            route = await asyncio.to_thread(wire_route, grant.provider_id, model_id=requested_model)
        except (WireRouteError, CodexAuthError) as exc:
            reason = exc.reason if isinstance(exc, WireRouteError) else "codex_auth_failed"
            self._record_failure(grant, reason, 401, str(exc))
            return JSONResponse(proxy_wire.error_body(protocol, reason, str(exc)), status_code=401)

        if not _route_supports_protocol(route, protocol):
            msg = (
                f"Model {requested_model!r} requires wire protocol {route.protocol!r}, "
                f"which is incompatible with {protocol!r}. Select this model in CLIO's "
                "session model picker so the external agent worker rebinds its protocol."
            )
            self._record_failure(
                grant,
                "protocol_mismatch",
                400,
                msg,
                requested_protocol=protocol,
                required_protocol=route.protocol,
            )
            return JSONResponse(
                proxy_wire.error_body(protocol, "protocol_mismatch", msg), status_code=400
            )

        target_url = _build_upstream_url(route, protocol, request.url.path)
        fwd_headers = {
            "content-type": request.headers.get("content-type", "application/json"),
            **route.headers,
        }
        want_stream = False
        if parsed is not None:
            if route.adapt_body is not None:
                parsed = route.adapt_body(parsed)
                body = json.dumps(parsed, separators=(",", ":")).encode("utf-8")
            want_stream = bool(parsed.get("stream"))

        assert self._client is not None
        req = self._client.build_request("POST", target_url, content=body, headers=fwd_headers)
        try:
            upstream = await self._client.send(req, stream=True)
        except httpx.TransportError as exc:
            self._record_failure(grant, "upstream_unreachable", 502, f"{type(exc).__name__}: {exc}")
            return JSONResponse(
                proxy_wire.error_body(protocol, "upstream_unreachable", str(exc)), status_code=502
            )

        if upstream.status_code >= 400:
            try:
                error_bytes = await upstream.aread()
            finally:
                await upstream.aclose()
            return self._upstream_error(grant, protocol, upstream, error_bytes)

        self._transient_streak = 0
        meter = proxy_wire.UsageMeter(protocol)
        media = upstream.headers.get("content-type", "application/json")
        if want_stream:
            return StreamingResponse(
                self._stream_and_meter(grant, upstream, meter, route),
                status_code=upstream.status_code,
                media_type=media,
            )
        try:
            content = await upstream.aread()
        finally:
            await upstream.aclose()
        with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
            if isinstance(payload := json.loads(content), dict):
                meter.feed(payload)
        self._record_usage(grant, meter.usage(model_id=requested_model, billing=route.billing))
        return Response(content, upstream.status_code, media_type=media)

    def _upstream_error(
        self,
        grant: _SessionGrant,
        protocol: WireProtocol,
        upstream: httpx.Response,
        body: bytes,
    ) -> Response:
        status = upstream.status_code
        reason = proxy_wire.upstream_reason(status, body)
        message = proxy_wire.upstream_message(body)
        extra = proxy_wire.upstream_error_fields(body, upstream.headers.get("retry-after"))
        if reason == "upstream_plan_limit":
            self._transient_streak = 0
            self._record_failure(grant, reason, status, message, **extra)
            return Response(
                proxy_wire.quota_body(protocol, body), 429, media_type="application/json"
            )
        headers = {k: v for k in _PASSED_HEADERS if (v := upstream.headers.get(k))}
        media = upstream.headers.get("content-type", "application/json")
        passthrough = Response(body, status, headers=headers, media_type=media)
        if proxy_wire.is_transient(status):
            self._transient_streak += 1
            self._record_failure(grant, reason, status, message, transient=True, **extra)
            if self._transient_streak > self._transient_budget:
                self._transient_streak = 0
                msg = f"{grant.provider_id} failed ({reason}, HTTP {status}) after {self._transient_budget} retries"
                return JSONResponse(
                    proxy_wire.error_body(protocol, "upstream_retry_budget_exhausted", msg),
                    status_code=_RETRY_BUDGET_STATUS,
                )
            return passthrough
        self._transient_streak = 0
        self._record_failure(grant, reason, status, message, **extra)
        return passthrough

    async def _stream_and_meter(
        self,
        grant: _SessionGrant,
        upstream: httpx.Response,
        meter: proxy_wire.UsageMeter,
        route: WireRoute,
    ) -> AsyncIterator[bytes]:
        retry_header = upstream.headers.get("retry-after")
        seen: set[str] = set()
        ended = False
        pin = proxy_wire.ReasoningPin() if meter.protocol == "openai-responses" else None
        try:
            async for raw in upstream.aiter_lines():
                line = pin.line(raw) if pin is not None else raw
                meter.feed_sse_line(line)
                if (stripped := line.strip()).startswith("data:"):
                    data = stripped[5:].strip()
                    if (f := proxy_wire.stream_failure(data, retry_header)) and f.code not in seen:
                        seen.add(f.code)
                        self._record_failure(grant, f.reason, upstream.status_code, f.message)
                    ended = ended or proxy_wire.ends_stream(route.protocol, data)
                yield (line + "\n").encode("utf-8")
            if not ended and not seen:
                self._record_failure(
                    grant, "upstream_stream_interrupted", 502, "upstream closed early"
                )
        except httpx.TransportError as exc:
            self._record_failure(
                grant, "upstream_stream_interrupted", 502, f"{type(exc).__name__}: {exc}"
            )
        finally:
            await upstream.aclose()
            self._record_usage(grant, meter.usage(model_id=grant.model_id, billing=route.billing))

    async def start(self) -> str:
        async with self._start_lock:
            if self._server is not None:
                return self.base_url
            self._client = httpx.AsyncClient(
                transport=self._upstream_transport, timeout=_UPSTREAM_TIMEOUT, verify=tls_context()
            )
            routes = [
                Route("/v1/models", self._handle_models, methods=["GET"]),
                *(Route(p, self._handle_forward, methods=["POST"]) for p in _PATH_PROTOCOL),
            ]
            try:
                await join_cleanup(
                    self.start_service(Starlette(routes=routes), name_prefix="ext-model-proxy")
                )
            except Exception:
                await self.aclose()
                raise
            return self.base_url

    async def aclose(self) -> None:
        self.revoke_all()
        await self.stop_service()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
