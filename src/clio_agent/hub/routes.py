"""FastAPI routes for Hub mode (``/v1/otel/*`` and ``/v1/org/*``).

Active when ``hub.enabled = true`` (``CLIO_HUB_ENABLED=true``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Request

from clio_agent import conf, paths
from clio_agent.policy.loader import active_managed_policy, resolve_hub_enrollment_token
from clio_agent.runtime.report_redaction import Redactor


def get_hub_store() -> Any:
    """Load the Hub store on first Hub request so route mounting never imports pyarrow."""
    from clio_agent.hub.store import get_hub_store as _get_hub_store  # noqa: PLC0415

    return _get_hub_store()


def _is_hub_enabled() -> bool:
    return bool(
        conf.resolve("hub.enabled", env="CLIO_HUB_ENABLED", default=False, cast=conf.as_bool)
    )


def _require_hub() -> None:
    if not _is_hub_enabled():
        raise HTTPException(
            status_code=503,
            detail={
                "error": "hub_disabled",
                "message": "Hub mode is disabled (set hub.enabled=true or CLIO_HUB_ENABLED=true).",
            },
        )


def _resolve_hub_ingest_token() -> str:
    try:
        from clio_agent.vault import get_vault  # noqa: PLC0415

        stored = get_vault().secret("hub/ingest_token")
        if stored and stored.strip():
            return stored.strip()
    except Exception:  # noqa: BLE001
        pass
    return (os.environ.get("CLIO_HUB_INGEST_TOKEN") or "").strip()


def _require_bearer_token(request: Request, expected: str, *, realm: str) -> None:
    if not expected:
        return
    auth_header = (request.headers.get("authorization") or "").strip()
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        raise HTTPException(
            status_code=401,
            detail={
                "error": "unauthorized",
                "message": f"Missing Bearer token for {realm}.",
            },
        )
    supplied = auth_header[len(prefix) :].strip()
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(
            status_code=401,
            detail={
                "error": "unauthorized",
                "message": f"Invalid Bearer token for {realm}.",
            },
        )


def _require_hub_ingest_auth(request: Request) -> None:
    _require_bearer_token(request, _resolve_hub_ingest_token(), realm="Hub OTLP ingest")


def _require_hub_enrollment_auth(request: Request) -> None:
    _require_bearer_token(request, resolve_hub_enrollment_token(), realm="Hub policy enrollment")


def _assign_ring(seat_id: str) -> str:
    """Deterministically assign a rollout ring (canary / pilot / general) for ``seat_id``."""
    envelope = active_managed_policy()
    if envelope is not None and envelope.profile.rollout.ring_required:
        return envelope.profile.rollout.ring_required
    if not seat_id:
        return "general"
    bucket = int(hashlib.blake2b(seat_id.encode(), digest_size=2).hexdigest(), 16) % 100
    if bucket < 5:
        return "canary"
    if bucket < 25:
        return "pilot"
    return "general"


def register_hub_routes(app: FastAPI) -> None:
    """Mount OTLP/HTTP receiver and Organization Hub rollup/policy/report routes."""

    @app.get("/v1/otel/health")
    async def get_otel_health() -> dict[str, Any]:
        enabled = _is_hub_enabled()
        return {
            "status": "ok" if enabled else "disabled",
            "hub_enabled": enabled,
            "otlp_protocol": "http/json",
            "otlp_version": "1.3",
        }

    @app.post("/v1/otel/v1/traces")
    async def post_otlp_traces(
        request: Request,
        payload: Annotated[dict[str, Any], Body()],
    ) -> dict[str, Any]:
        _require_hub()
        _require_hub_ingest_auth(request)
        from clio_agent.hub.ingest import ingest_otlp_traces  # noqa: PLC0415

        return ingest_otlp_traces(get_hub_store(), payload)

    @app.post("/v1/otel/v1/metrics")
    async def post_otlp_metrics(
        request: Request,
        payload: Annotated[dict[str, Any], Body()],
    ) -> dict[str, Any]:
        _require_hub()
        _require_hub_ingest_auth(request)
        from clio_agent.hub.ingest import ingest_otlp_metrics  # noqa: PLC0415

        return ingest_otlp_metrics(get_hub_store(), payload)

    @app.post("/v1/otel/v1/logs")
    async def post_otlp_logs(
        request: Request,
        payload: Annotated[dict[str, Any], Body()],
    ) -> dict[str, Any]:
        _require_hub()
        _require_hub_ingest_auth(request)
        from clio_agent.hub.ingest import ingest_otlp_logs  # noqa: PLC0415

        return ingest_otlp_logs(get_hub_store(), payload)

    @app.get("/v1/org/telemetry/summary")
    async def get_org_summary(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        rollout_ring: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        return (
            get_hub_store()
            .query_summary(
                window=window,
                start=start,
                end=end,
                org_unit=org_unit,
                rollout_ring=rollout_ring,
                provider_id=provider_id,
                model_id=model_id,
            )
            .model_dump(mode="json")
        )

    @app.get("/v1/org/telemetry/timeseries")
    async def get_org_timeseries(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        pts = get_hub_store().query_timeseries(
            window=window, start=start, end=end, org_unit=org_unit
        )
        return {"scope": "organization", "points": [p.model_dump(mode="json") for p in pts]}

    @app.get("/v1/org/telemetry/cohorts")
    async def get_org_cohorts(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        return {
            "scope": "organization",
            "rows": get_hub_store().query_cohorts(window=window, start=start, end=end),
        }

    @app.get("/v1/org/telemetry/models")
    async def get_org_models(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        provider_id: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        rows = get_hub_store().query_models(
            window=window, start=start, end=end, org_unit=org_unit, provider_id=provider_id
        )
        return {"scope": "organization", "rows": [r.model_dump(mode="json") for r in rows]}

    @app.get("/v1/org/telemetry/capabilities")
    async def get_org_capabilities(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        capability_kind: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        rows = get_hub_store().query_capabilities(
            window=window,
            start=start,
            end=end,
            org_unit=org_unit,
            capability_kind=capability_kind,
        )
        return {"scope": "organization", "rows": [r.model_dump(mode="json") for r in rows]}

    @app.get("/v1/org/telemetry/failures")
    async def get_org_failures(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        rows = get_hub_store().query_failures(
            window=window, start=start, end=end, org_unit=org_unit, error_code=error_code
        )
        return {"scope": "organization", "rows": [r.model_dump(mode="json") for r in rows]}

    @app.get("/v1/org/telemetry/clients")
    @app.get("/v1/org/telemetry/fleet")
    async def get_org_clients(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        rollout_ring: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        rows = get_hub_store().query_fleet_clients(
            window=window, start=start, end=end, org_unit=org_unit, rollout_ring=rollout_ring
        )
        return {"scope": "organization", "rows": [r.model_dump(mode="json") for r in rows]}

    @app.get("/v1/org/telemetry/rollouts")
    async def get_org_rollouts(
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        _require_hub()
        return {
            "scope": "organization",
            "rows": get_hub_store().query_rollouts(window=window, start=start, end=end),
        }

    @app.post("/v1/org/telemetry/archive")
    async def post_org_archive(day_utc: str | None = None) -> dict[str, Any]:
        """Trigger a daily PyArrow Parquet snapshot of Hub operational rollups."""
        _require_hub()
        written = get_hub_store().export_daily_parquet(day_utc=day_utc)
        return {"status": "ok", "parquet_files": written}

    @app.get("/v1/org/policy")
    async def get_org_policy(request: Request, seat_id: str = "") -> dict[str, Any]:
        """Serve the Hub's active signed/versioned org policy + rollout ring assignment."""
        _require_hub()
        _require_hub_enrollment_auth(request)
        envelope = active_managed_policy()
        return {
            "managed": envelope is not None,
            "assigned_ring": _assign_ring(seat_id),
            "envelope": envelope.model_dump(mode="json") if envelope is not None else None,
        }

    @app.post("/v1/org/reports")
    async def post_org_report(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        """Accept an opt-in Redactor v2 sanitized Case Bundle for org support triage."""
        _require_hub()
        redactor = Redactor()
        sanitized = redactor.apply_structure(payload)
        report_id = f"case_{secrets.token_hex(8)}"
        out_dir = paths.user_data_dir() / "hub" / "case_bundles"
        out_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "report_id": report_id,
            "received_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "redaction_rule_counts": dict(redactor.counts),
            "bundle": sanitized,
        }
        (out_dir / f"{report_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return {
            "report_id": report_id,
            "received_at": record["received_at"],
            "redaction_rule_counts": record["redaction_rule_counts"],
        }

    @app.get("/v1/org/reports")
    async def list_org_reports() -> dict[str, Any]:
        _require_hub()
        out_dir = paths.user_data_dir() / "hub" / "case_bundles"
        items: list[dict[str, Any]] = []
        if out_dir.exists():
            for path in sorted(out_dir.glob("case_*.json"), reverse=True)[:50]:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "report_id": data.get("report_id", path.stem),
                            "received_at": data.get("received_at", ""),
                            "redaction_rule_counts": data.get("redaction_rule_counts", {}),
                        }
                    )
                except (OSError, ValueError):
                    continue
        return {"reports": items, "count": len(items)}
