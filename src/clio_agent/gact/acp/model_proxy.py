"""Ephemeral loopback model proxy for proxy-authenticated ACP engines (e.g. fx)."""

from __future__ import annotations

import contextlib
import hmac
import json
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from clio_agent.gact.acp import proxy_wire
from clio_agent.gact.acp.embedded_server import LoopbackService
from clio_agent.gact.acp.types import AcpUsage, add_usage
from clio_agent.providers.codex.errors import CodexAuthError
from clio_agent.providers.http_wire import WireProtocol, WireRoute, WireRouteError, wire_route

logger = logging.getLogger(__name__)

UpstreamResolver = Callable[[str], WireRoute]
UsageCallback = Callable[[str, AcpUsage], None]
FailureCallback = Callable[[dict[str, Any]], None]

_PATH_PROTOCOL: dict[str, WireProtocol] = {
    "/v1/chat/completions": "openai-chat-completions",
    "/v1/responses": "openai-responses",
    "/v1/messages": "anthropic-messages",
}
TRANSIENT_BUDGET = 4
_RETRY_BUDGET_STATUS = 424
_MAX_FAILURES_KEPT = 50
_UPSTREAM_TIMEOUT = httpx.Timeout(120.0, connect=15.0)
_PASSED_HEADERS = ("retry-after", "x-request-id", "request-id")


@dataclass(frozen=True)
class ProxyRefusal:
    """A request the proxy answers itself: HTTP status, typed reason, message."""

    status: int
    reason: str
    message: str
    code: str = ""


ProxyGate = Callable[[AcpUsage], ProxyRefusal | None]


class AcpModelProxy(LoopbackService):
    """Loopback HTTP proxy injecting fresh CLIO provider credentials and metering usage."""

    def __init__(
        self,
        *,
        provider_id: str,
        model_id: str,
        upstream_resolver: UpstreamResolver | None = None,
        upstream_transport: httpx.AsyncBaseTransport | None = None,
        on_usage: UsageCallback | None = None,
        gate: ProxyGate | None = None,
        on_failure: FailureCallback | None = None,
        transient_budget: int | None = None,
    ) -> None:
        super().__init__()
        self.provider_id, self.model_id = provider_id, model_id
        self._upstream_resolver = upstream_resolver or wire_route
        self._upstream_transport = upstream_transport
        self._on_usage, self._gate, self._on_failure = on_usage, gate, on_failure
        self._transient_budget = TRANSIENT_BUDGET if transient_budget is None else transient_budget
        self._transient_streak = 0
        self.token: str = secrets.token_urlsafe(32)
        self.usage: AcpUsage = AcpUsage()
        self.failures: list[dict[str, Any]] = []
        self.failure_count: int = 0
        self._client: httpx.AsyncClient | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def _authorized(self, request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        presented = bearer or request.headers.get("x-api-key", "").strip()
        return bool(presented and hmac.compare_digest(presented, self.token))

    def _record_usage(self, delta: AcpUsage) -> None:
        if delta.total_tokens == 0 and delta.cost_usd is None:
            return
        self.usage = add_usage(self.usage, delta)
        if self._on_usage is not None:
            self._on_usage(f"{self.provider_id}/{self.model_id}", delta)

    def _record_failure(
        self, reason: str, status: int, message: str, **extra: str | float | bool
    ) -> None:
        entry = {
            "reason": reason,
            "status": status,
            "message": message,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            **extra,
        }
        self.failures = [*self.failures, entry][-_MAX_FAILURES_KEPT:]
        self.failure_count += 1
        logger.warning(
            "⚑ ACP-PROXY reason=%s status=%s model=%s/%s: %s %s",
            reason,
            status,
            self.provider_id,
            self.model_id,
            message,
            extra or "",
        )
        if self._on_failure is not None:
            self._on_failure(entry)

    def _refuse(
        self, protocol: WireProtocol, refusal: ProxyRefusal, **extra: str | float | bool
    ) -> Response:
        self._record_failure(refusal.reason, refusal.status, refusal.message, **extra)
        body = proxy_wire.error_body(protocol, refusal.code or refusal.reason, refusal.message)
        return JSONResponse(body, status_code=refusal.status)

    def _transient(
        self,
        protocol: WireProtocol,
        status: int,
        reason: str,
        message: str,
        passthrough: Response | None = None,
        extra: dict[str, str | float] | None = None,
    ) -> Response:
        extra = extra or {}
        self._transient_streak += 1
        self._record_failure(reason, status, message, transient=True, **extra)
        if self._transient_streak > self._transient_budget:
            self._transient_streak = 0
            msg = f"{self.provider_id} kept failing ({reason}, HTTP {status}) through {self._transient_budget} resends: {message}"
            ref = ProxyRefusal(_RETRY_BUDGET_STATUS, "upstream_retry_budget_exhausted", msg)
            return self._refuse(
                protocol,
                ref,
                upstream_reason=reason,
                upstream_message=message,
                resends=self._transient_budget,
                **extra,
            )
        return passthrough or JSONResponse(
            proxy_wire.error_body(protocol, reason, message), status_code=status
        )

    def _upstream_error(
        self, protocol: WireProtocol, upstream: httpx.Response, body: bytes
    ) -> Response:
        status = upstream.status_code
        reason, message = (
            proxy_wire.upstream_reason(status, body),
            proxy_wire.upstream_message(body),
        )
        extra = proxy_wire.upstream_error_fields(body, upstream.headers.get("retry-after"))
        if reason == "upstream_plan_limit":
            self._transient_streak = 0
            self._record_failure(reason, status, message, **extra)
            return Response(
                proxy_wire.quota_body(protocol, body), 429, media_type="application/json"
            )
        headers = {k: v for k in _PASSED_HEADERS if (v := upstream.headers.get(k))}
        media = upstream.headers.get("content-type", "application/json")
        passthrough = Response(body, status, headers=headers, media_type=media)
        if proxy_wire.is_transient(status):
            return self._transient(protocol, status, reason, message, passthrough, extra)
        self._transient_streak = 0
        self._record_failure(reason, status, message, **extra)
        return passthrough

    async def _handle_models(self, request: Request) -> Response:
        if not self._authorized(request):
            body = proxy_wire.error_body("openai-chat-completions", "unauthorized", "bad token")
            return JSONResponse(body, status_code=401)
        row = {"id": self.model_id, "object": "model", "owned_by": self.provider_id}
        return JSONResponse({"object": "list", "data": [row]})

    async def _handle_forward(self, request: Request) -> Response:
        protocol = _PATH_PROTOCOL[request.url.path]
        if not self._authorized(request):
            return JSONResponse(
                proxy_wire.error_body(protocol, "unauthorized", "bad CLIO proxy token"),
                status_code=401,
            )
        if self._gate is not None and (refusal := self._gate(self.usage)) is not None:
            return self._refuse(protocol, refusal)
        try:
            route = self._upstream_resolver(self.provider_id)
        except (WireRouteError, CodexAuthError) as exc:
            reason = exc.reason if isinstance(exc, WireRouteError) else "codex_auth_failed"
            return self._refuse(protocol, ProxyRefusal(401, reason, str(exc)))
        target_url = f"{route.api_base.rstrip('/')}{request.url.path.removeprefix('/v1')}"
        body = await request.body()
        fwd_headers = {
            "content-type": request.headers.get("content-type", "application/json"),
            **route.headers,
        }
        want_stream = False
        with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
            if isinstance(parsed := json.loads(body), dict):
                if route.adapt_body is not None:
                    parsed = route.adapt_body(parsed)
                    body = json.dumps(parsed, separators=(",", ":")).encode("utf-8")
                want_stream = bool(parsed.get("stream"))
        assert self._client is not None
        req = self._client.build_request("POST", target_url, content=body, headers=fwd_headers)
        try:
            upstream = await self._client.send(req, stream=True)
        except httpx.TransportError as exc:
            return self._transient(
                protocol, 502, "upstream_unreachable", f"{type(exc).__name__}: {exc}"
            )
        if upstream.status_code >= 400:
            try:
                error_bytes = await upstream.aread()
            finally:
                await upstream.aclose()
            return self._upstream_error(protocol, upstream, error_bytes)
        self._transient_streak = 0
        meter, media = (
            proxy_wire.UsageMeter(protocol),
            upstream.headers.get("content-type", "application/json"),
        )
        if want_stream:
            return StreamingResponse(
                self._stream_and_meter(upstream, meter, route),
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
        self._record_usage(meter.usage(model_id=self.model_id, billing=route.billing))
        return Response(content, upstream.status_code, media_type=media)

    async def _stream_and_meter(
        self, upstream: httpx.Response, meter: proxy_wire.UsageMeter, route: WireRoute
    ) -> AsyncIterator[bytes]:
        retry_header, seen, ended = upstream.headers.get("retry-after"), set(), False
        pin = proxy_wire.ReasoningPin() if meter.protocol == "openai-responses" else None
        try:
            async for raw in upstream.aiter_lines():
                line = pin.line(raw) if pin is not None else raw
                meter.feed_sse_line(line)
                if (stripped := line.strip()).startswith("data:"):
                    data = stripped[5:].strip()
                    if (f := proxy_wire.stream_failure(data, retry_header)) and f.code not in seen:
                        seen.add(f.code)
                        extra: dict[str, str | float | bool] = {
                            "upstream_code": f.code,
                            "in_stream": True,
                        }
                        if f.retry_after_s is not None:
                            extra["retry_after_s"] = f.retry_after_s
                        self._record_failure(f.reason, upstream.status_code, f.message, **extra)
                    ended = ended or proxy_wire.ends_stream(meter.protocol, data)
                yield (line + "\n").encode("utf-8")
            if not ended and not seen:
                msg = "the connection closed before the response finished"
                self._record_failure("upstream_stream_interrupted", 502, msg)
        except httpx.TransportError as exc:
            self._record_failure("upstream_stream_interrupted", 502, f"{type(exc).__name__}: {exc}")
        finally:
            await upstream.aclose()
            self._record_usage(meter.usage(model_id=self.model_id, billing=route.billing))

    async def start(self) -> str:
        """Bind ``127.0.0.1:0`` and start serving; returns ``http://127.0.0.1:{port}/v1``."""
        if self._server is not None:
            return self.base_url
        self._client = httpx.AsyncClient(
            transport=self._upstream_transport, timeout=_UPSTREAM_TIMEOUT
        )
        routes = [
            Route("/v1/models", self._handle_models, methods=["GET"]),
            *(Route(p, self._handle_forward, methods=["POST"]) for p in _PATH_PROTOCOL),
        ]
        await self.start_service(Starlette(routes=routes), name_prefix="acp-proxy")
        return self.base_url

    async def aclose(self) -> None:
        await self.stop_service()
        if self._client is not None:
            await self._client.aclose()
            self._client = None
