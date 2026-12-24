"""Organization Console companion API: live OTLP ingest status and team budgets.

Self-contained under ``clio_dashboard`` with zero imports from ``clio_agent``
internals so the console stays cleanly decoupled from the agent runtime.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass
class IngestStats:
    """Thread-safe in-memory ledger of OTLP ingest activity (metadata only)."""

    bind_address: str = "127.0.0.1:18400"
    storage_dir: str = ""
    retention_days: int = 90
    ingest_token: str = ""
    started_at: str = field(
        default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    last_received_at: str | None = None
    total_batches: int = 0
    total_spans: int = 0
    total_metrics: int = 0
    total_logs: int = 0
    stripped_forbidden_attributes: int = 0
    rejected_auth_requests: int = 0
    collectors: dict[str, dict[str, Any]] = field(default_factory=dict)
    recent_batches: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=25))
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(
        self,
        *,
        signal: str,
        source: str,
        user_agent: str,
        accepted: int,
        stripped: int,
    ) -> None:
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.lock:
            self.last_received_at = now
            self.total_batches += 1
            if signal == "traces":
                self.total_spans += accepted
            elif signal == "metrics":
                self.total_metrics += accepted
            elif signal == "logs":
                self.total_logs += accepted
            self.stripped_forbidden_attributes += stripped

            entry = self.collectors.get(source)
            if entry is None:
                entry = {
                    "source": source,
                    "user_agent": user_agent or "otlp-http",
                    "batches": 0,
                    "accepted_items": 0,
                    "stripped_attributes": 0,
                    "last_seen_at": now,
                }
                self.collectors[source] = entry
            entry["batches"] += 1
            entry["accepted_items"] += accepted
            entry["stripped_attributes"] += stripped
            entry["last_seen_at"] = now
            if user_agent:
                entry["user_agent"] = user_agent

            self.recent_batches.appendleft(
                {
                    "received_at": now,
                    "signal": signal,
                    "source": source,
                    "accepted": accepted,
                    "stripped_forbidden_attributes": stripped,
                }
            )

    def record_auth_failure(self) -> None:
        with self.lock:
            self.rejected_auth_requests += 1

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            collectors = sorted(
                self.collectors.values(),
                key=lambda c: c["last_seen_at"],
                reverse=True,
            )
            return {
                "mode": "organization_console",
                "privacy_mode": "metadata_only",
                "bind_address": self.bind_address,
                "storage_dir": self.storage_dir,
                "retention_days": self.retention_days,
                "ingest_auth_required": bool(self.ingest_token),
                "started_at": self.started_at,
                "last_received_at": self.last_received_at,
                "otlp_endpoints": {
                    "traces": "/v1/otel/v1/traces",
                    "metrics": "/v1/otel/v1/metrics",
                    "logs": "/v1/otel/v1/logs",
                    "health": "/v1/otel/health",
                },
                "totals": {
                    "batches": self.total_batches,
                    "spans": self.total_spans,
                    "metrics": self.total_metrics,
                    "logs": self.total_logs,
                    "stripped_forbidden_attributes": self.stripped_forbidden_attributes,
                    "rejected_auth_requests": self.rejected_auth_requests,
                },
                "collectors": collectors,
                "recent_batches": list(self.recent_batches),
                "forbidden_attributes_blocked": [
                    "prompt",
                    "response",
                    "completion",
                    "messages",
                    "content",
                    "gen_ai.prompt",
                    "gen_ai.completion",
                    "file.path",
                    "tool.arguments",
                    "tool.output",
                    "stdout",
                    "stderr",
                    "hostname",
                    "user.name",
                ],
            }


class OtlpIngestObserverMiddleware:
    """Enforce optional ingest token and record OTLP ingest counters.

    Pure ASGI middleware (not ``BaseHTTPMiddleware``): non-OTLP requests pass
    directly through ``self.app`` without spawning a Starlette stream-bridge
    task group, preserving streaming, cancellation, and exact handler
    tracebacks.
    """

    def __init__(self, app: ASGIApp, stats: IngestStats) -> None:
        self.app = app
        self._stats = stats

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        if not path.startswith("/v1/otel/v1/"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if self._stats.ingest_token:
            auth = headers.get("authorization", "")
            bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            header_token = headers.get("x-clio-ingest-token", "").strip()
            provided = bearer or header_token
            if not provided or not secrets.compare_digest(provided, self._stats.ingest_token):
                self._stats.record_auth_failure()
                response = JSONResponse(
                    status_code=401,
                    content={
                        "error": "invalid_ingest_token",
                        "message": "Valid Bearer token or X-CLIO-Ingest-Token header is required.",
                    },
                )
                await response(scope, receive, send)
                return

        status_code = 500
        body_chunks: list[bytes] = []
        recorded = False

        def _record_stats() -> None:
            nonlocal recorded
            if recorded or status_code >= 400:
                return
            recorded = True
            raw_body = b"".join(body_chunks)
            signal = path.rsplit("/", 1)[-1]
            accepted = 0
            stripped = 0
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
                if isinstance(parsed, dict):
                    accepted = int(
                        parsed.get("accepted_spans")
                        or parsed.get("accepted_metrics")
                        or parsed.get("accepted_logs")
                        or 0
                    )
                    stripped = int(parsed.get("stripped_forbidden_attributes") or 0)
            except Exception:
                pass

            forwarded = headers.get("x-forwarded-for", "").split(",")[0].strip()
            collector_hdr = headers.get("x-clio-collector", "").strip()
            client = scope.get("client")
            client_host = str(client[0]) if client else "unknown"
            source = collector_hdr or forwarded or client_host
            self._stats.record(
                signal=signal,
                source=source,
                user_agent=headers.get("user-agent", "")[:80],
                accepted=accepted,
                stripped=stripped,
            )

        async def _send(message: Message) -> None:
            nonlocal status_code
            msg_type = message["type"]
            if msg_type == "http.response.start":
                status_code = int(message.get("status", 500))
            elif msg_type == "http.response.body" and status_code < 400:
                chunk = message.get("body", b"")
                if chunk:
                    body_chunks.append(chunk)
                if not message.get("more_body", False):
                    _record_stats()
            await send(message)

        await self.app(scope, receive, _send)


def _budgets_file(storage_dir: str) -> Path:
    base = Path(storage_dir) if storage_dir else Path(os.environ.get("CLIO_AGENT_HOME") or ".")
    target = base / "console_budgets.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _load_budgets(storage_dir: str) -> dict[str, Any]:
    path = _budgets_file(storage_dir)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "currency": "USD",
        "period": "monthly",
        "org_monthly_budget_usd": 0.0,
        "org_licensed_seats": 0,
        "default_alert_threshold_pct": 85,
        "teams": [],
        "updated_at": None,
    }


def _save_budgets(storage_dir: str, payload: dict[str, Any]) -> dict[str, Any]:
    teams_raw = payload.get("teams")
    teams: list[dict[str, Any]] = []
    if isinstance(teams_raw, list):
        for item in teams_raw:
            if not isinstance(item, dict):
                continue
            org_unit = str(item.get("org_unit") or "").strip()
            if not org_unit:
                continue
            teams.append(
                {
                    "org_unit": org_unit,
                    "monthly_budget_usd": max(0.0, float(item.get("monthly_budget_usd") or 0.0)),
                    "licensed_seats": max(0, int(item.get("licensed_seats") or 0)),
                    "alert_threshold_pct": max(
                        1, min(200, int(item.get("alert_threshold_pct") or 85))
                    ),
                }
            )
    org_budget = float(payload.get("org_monthly_budget_usd") or 0.0)
    if org_budget <= 0 and teams:
        org_budget = round(sum(t["monthly_budget_usd"] for t in teams), 2)
    org_seats = int(payload.get("org_licensed_seats") or 0)
    if org_seats <= 0 and teams:
        org_seats = sum(t["licensed_seats"] for t in teams)

    doc = {
        "currency": "USD",
        "period": "monthly",
        "org_monthly_budget_usd": round(max(0.0, org_budget), 2),
        "org_licensed_seats": max(0, org_seats),
        "default_alert_threshold_pct": max(
            1, min(200, int(payload.get("default_alert_threshold_pct") or 85))
        ),
        "teams": teams,
        "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = _budgets_file(storage_dir)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return doc


def register_console_api(
    app: FastAPI,
    *,
    bind_address: str | None = None,
    storage_dir: str | None = None,
    retention_days: int | None = None,
    ingest_token: str | None = None,
) -> IngestStats:
    """Attach OTLP ingest observer middleware and ``/v1/org/console/*`` routes."""
    existing = getattr(app.state, "clio_console_stats", None)
    if isinstance(existing, IngestStats):
        return existing

    resolved_storage = (
        storage_dir
        or os.environ.get("CLIO_CONSOLE_STORAGE_DIR")
        or os.environ.get("CLIO_AGENT_HOME")
        or ""
    )
    resolved_retention = (
        retention_days
        if retention_days is not None
        else int(os.environ.get("CLIO_CONSOLE_RETENTION_DAYS") or "90")
    )
    resolved_token = (
        ingest_token
        if ingest_token is not None
        else os.environ.get("CLIO_CONSOLE_INGEST_TOKEN", "")
    )
    resolved_bind = bind_address or (
        f"{os.environ.get('CLIO_CONSOLE_HOST', '127.0.0.1')}:"
        f"{os.environ.get('CLIO_CONSOLE_PORT', '18400')}"
    )

    stats = IngestStats(
        bind_address=resolved_bind,
        storage_dir=resolved_storage,
        retention_days=resolved_retention,
        ingest_token=resolved_token,
    )
    app.state.clio_console_stats = stats
    app.add_middleware(OtlpIngestObserverMiddleware, stats=stats)

    @app.get("/v1/org/console/settings")
    async def get_console_settings() -> dict[str, Any]:
        return stats.snapshot()

    @app.get("/v1/org/console/budgets")
    async def get_console_budgets() -> dict[str, Any]:
        return _load_budgets(stats.storage_dir)

    @app.put("/v1/org/console/budgets")
    async def put_console_budgets(payload: dict[str, Any]) -> dict[str, Any]:
        return _save_budgets(stats.storage_dir, payload)

    return stats
