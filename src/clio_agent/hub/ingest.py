"""OTLP/HTTP 1.3 JSON receiver and defense-in-depth attribute validator for Hub mode.

Accepts standard OTLP JSON payloads (``resourceSpans``, ``resourceMetrics``,
``resourceLogs``) from both ``clio-agent`` clients and upstream OTel Collectors.
Strips/rejects any forbidden content, PII, or lineage keys at ingest as
defense in depth.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

from clio_agent.hub.store import HubTelemetryStore

logger = logging.getLogger(__name__)

# Defense-in-depth blocklist: these keys must NEVER land in Hub storage
FORBIDDEN_OTLP_ATTR_KEYS: frozenset[str] = frozenset(
    {
        "prompt",
        "prompts",
        "response",
        "completion",
        "messages",
        "content",
        "gen_ai.prompt",
        "gen_ai.completion",
        "file_path",
        "file.path",
        "filepath",
        "path",
        "process.command_line",
        "args",
        "arguments",
        "tool.arguments",
        "tool.output",
        "output",
        "stdout",
        "stderr",
        "sha256",
        "artifact_hash",
        "artifact.sha256",
        "lineage",
        "used",
        "generated",
        "hostname",
        "host.name",
        "user.name",
        "username",
        "authorization",
        "bearer_token",
        "access_token",
        "refresh_token",
        "id_token",
        "api_key",
        "secret",
        "secret_access_key",
        "client_secret",
        "password",
        "token",
    }
)


def _extract_attr_value(val_obj: Any) -> Any:
    if not isinstance(val_obj, dict):
        return val_obj
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in val_obj:
            return val_obj[key]
    if "intValue" in val_obj:
        try:
            return int(val_obj["intValue"])
        except (TypeError, ValueError):
            return 0
    return ""


def parse_and_validate_attrs(raw_attrs: Any) -> tuple[dict[str, Any], int]:
    """Decode OTLP ``attributes`` array while stripping any forbidden keys."""
    out: dict[str, Any] = {}
    rejected = 0
    if not isinstance(raw_attrs, list):
        return out, 0
    for item in raw_attrs:
        if not isinstance(item, dict):
            continue
        k = str(item.get("key") or "").strip()
        if not k:
            continue
        if k.lower() in FORBIDDEN_OTLP_ATTR_KEYS:
            rejected += 1
            logger.warning("hub_ingest_forbidden_attr_stripped key=%s", k)
            continue
        out[k] = _extract_attr_value(item.get("value"))
    return out, rejected


def _nano_to_iso_and_ts(nano_val: Any) -> tuple[str, float]:
    try:
        ts = int(nano_val) / 1_000_000_000.0
    except (TypeError, ValueError):
        ts = time.time()
    if ts <= 0:
        ts = time.time()
    iso = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return iso, ts


def _update_client_from_resource(store: HubTelemetryStore, res: dict[str, Any]) -> None:
    seat_id = str(res.get("clio.seat.id") or "")
    if not seat_id:
        return
    store.upsert_fleet_client(
        seat_id=seat_id,
        org_unit=str(res.get("clio.org.unit") or ""),
        client_version=str(res.get("service.version") or "0.0.0"),
        os_type=str(res.get("os.type") or "linux"),
        host_arch=str(res.get("host.arch") or ""),
        rollout_ring=str(res.get("clio.rollout.ring") or "general"),
        policy_profile_id=str(res.get("clio.policy.profile_id") or ""),
        policy_version=str(res.get("clio.policy.version") or ""),
    )


def ingest_otlp_traces(store: HubTelemetryStore, body: dict[str, Any]) -> dict[str, Any]:
    """Ingest OTLP/HTTP 1.3 ``resourceSpans`` into Hub operational rollups."""
    accepted = 0
    rejected_attrs = 0
    for rs in body.get("resourceSpans") or []:
        if not isinstance(rs, dict):
            continue
        res, rej = parse_and_validate_attrs((rs.get("resource") or {}).get("attributes"))
        rejected_attrs += rej
        _update_client_from_resource(store, res)
        seat_id = str(res.get("clio.seat.id") or "unknown")
        org_unit = str(res.get("clio.org.unit") or "")
        ring = str(res.get("clio.rollout.ring") or "general")

        for ss in rs.get("scopeSpans") or []:
            for span in (ss or {}).get("spans") or []:
                if not isinstance(span, dict):
                    continue
                name = str(span.get("name") or "")
                attrs, s_rej = parse_and_validate_attrs(span.get("attributes"))
                rejected_attrs += s_rej
                start_iso, start_ts = _nano_to_iso_and_ts(span.get("startTimeUnixNano"))
                end_iso, end_ts = _nano_to_iso_and_ts(span.get("endTimeUnixNano"))
                dur_ms = max(0.0, (end_ts - start_ts) * 1000.0)
                status_obj = span.get("status") or {}
                is_err = int(status_obj.get("code") or 0) == 2 or bool(attrs.get("error.type"))
                err_type = str(attrs.get("error.type") or "")
                op = str(attrs.get("gen_ai.operation.name") or "")

                if name == "clio.turn":
                    store.insert_turn_row(
                        occurred_at=end_iso,
                        occurred_ts=end_ts,
                        seat_id=seat_id,
                        session_id=str(attrs.get("gen_ai.conversation.id") or ""),
                        org_unit=org_unit,
                        rollout_ring=str(attrs.get("clio.rollout.ring") or ring),
                        status=str(attrs.get("clio.turn.status") or ("failed" if is_err else "ok")),
                        duration_ms=dur_ms,
                        total_tokens=int(attrs.get("clio.usage.total_tokens") or 0),
                        cost_usd=float(attrs.get("clio.usage.cost_usd") or 0.0),
                        error_type=err_type,
                    )
                    accepted += 1
                elif op == "chat" or name.startswith("chat "):
                    store.insert_llm_row(
                        occurred_at=end_iso,
                        occurred_ts=end_ts,
                        seat_id=seat_id,
                        session_id=str(attrs.get("gen_ai.conversation.id") or ""),
                        org_unit=org_unit,
                        provider_id=str(attrs.get("gen_ai.provider.name") or "unknown"),
                        model_id=str(attrs.get("gen_ai.request.model") or "unknown"),
                        input_tokens=int(attrs.get("gen_ai.usage.input_tokens") or 0),
                        output_tokens=int(attrs.get("gen_ai.usage.output_tokens") or 0),
                        cache_read_tokens=int(
                            attrs.get("gen_ai.usage.cache_read.input_tokens") or 0
                        ),
                        cache_creation_tokens=int(
                            attrs.get("gen_ai.usage.cache_creation.input_tokens") or 0
                        ),
                        reasoning_tokens=int(attrs.get("clio.usage.reasoning_tokens") or 0),
                        cost_usd=float(attrs.get("clio.usage.cost_usd") or 0.0),
                        duration_ms=dur_ms,
                        is_error=is_err,
                        error_type=err_type,
                    )
                    accepted += 1
                elif op == "execute_tool" or name.startswith("execute_tool "):
                    comp = str(attrs.get("clio.compute.adapter") or "")
                    store.insert_capability_row(
                        occurred_at=end_iso,
                        occurred_ts=end_ts,
                        seat_id=seat_id,
                        org_unit=org_unit,
                        capability_kind="compute_adapter" if comp else "tool",
                        capability_name=comp or str(attrs.get("gen_ai.tool.name") or "unknown"),
                        tool_family=str(attrs.get("clio.tool.family") or ""),
                        duration_ms=dur_ms,
                        is_error=is_err,
                        error_type=err_type,
                    )
                    accepted += 1
                else:
                    # Unknown or invoke_agent span: still accepted for OTLP compliance
                    accepted += 1
    return {
        "partialSuccess": {"rejectedSpans": "0"},
        "accepted_spans": accepted,
        "stripped_forbidden_attributes": rejected_attrs,
    }


def ingest_otlp_metrics(store: HubTelemetryStore, body: dict[str, Any]) -> dict[str, Any]:
    """Ingest OTLP/HTTP 1.3 ``resourceMetrics`` into Hub health/spool/fleet state."""
    accepted = 0
    rejected_attrs = 0
    for rm in body.get("resourceMetrics") or []:
        if not isinstance(rm, dict):
            continue
        res, rej = parse_and_validate_attrs((rm.get("resource") or {}).get("attributes"))
        rejected_attrs += rej
        seat_id = str(res.get("clio.seat.id") or "")
        postures: dict[str, str] = {}
        spool_queued: int | None = None

        for sm in rm.get("scopeMetrics") or []:
            for metric in (sm or {}).get("metrics") or []:
                if not isinstance(metric, dict):
                    continue
                mname = str(metric.get("name") or "")
                accepted += 1
                if mname == "clio.runtime.health":
                    for dp in (metric.get("gauge") or {}).get("dataPoints") or []:
                        attrs, d_rej = parse_and_validate_attrs(dp.get("attributes"))
                        rejected_attrs += d_rej
                        sub = str(attrs.get("clio.subsystem") or "")
                        pos = str(attrs.get("clio.posture") or "healthy")
                        if sub and seat_id:
                            postures[sub] = pos
                            store.record_host_health(seat_id, sub, pos)
                elif mname == "clio.telemetry.spool.bytes":
                    for dp in (metric.get("gauge") or {}).get("dataPoints") or []:
                        attrs, d_rej = parse_and_validate_attrs(dp.get("attributes"))
                        rejected_attrs += d_rej
                        if str(attrs.get("clio.spool.state") or "") == "queued":
                            try:
                                spool_queued = int(dp.get("asInt") or 0)
                            except (TypeError, ValueError):
                                spool_queued = 0

        if seat_id:
            store.upsert_fleet_client(
                seat_id=seat_id,
                org_unit=str(res.get("clio.org.unit") or ""),
                client_version=str(res.get("service.version") or "0.0.0"),
                os_type=str(res.get("os.type") or "linux"),
                host_arch=str(res.get("host.arch") or ""),
                rollout_ring=str(res.get("clio.rollout.ring") or "general"),
                policy_profile_id=str(res.get("clio.policy.profile_id") or ""),
                policy_version=str(res.get("clio.policy.version") or ""),
                spool_queued_bytes=spool_queued,
                subsystem_postures=postures or None,
            )
    return {
        "partialSuccess": {"rejectedDataPoints": "0"},
        "accepted_metrics": accepted,
        "stripped_forbidden_attributes": rejected_attrs,
    }


def ingest_otlp_logs(store: HubTelemetryStore, body: dict[str, Any]) -> dict[str, Any]:
    """Ingest OTLP/HTTP 1.3 ``resourceLogs`` (out-of-session daemon/policy lifecycle events)."""
    accepted = 0
    rejected_attrs = 0
    for rl in body.get("resourceLogs") or []:
        if not isinstance(rl, dict):
            continue
        res, rej = parse_and_validate_attrs((rl.get("resource") or {}).get("attributes"))
        rejected_attrs += rej
        _update_client_from_resource(store, res)
        seat_id = str(res.get("clio.seat.id") or "unknown")
        org_unit = str(res.get("clio.org.unit") or "")

        for sl in rl.get("scopeLogs") or []:
            for rec in (sl or {}).get("logRecords") or []:
                if not isinstance(rec, dict):
                    continue
                attrs, l_rej = parse_and_validate_attrs(rec.get("attributes"))
                rejected_attrs += l_rej
                iso, ts = _nano_to_iso_and_ts(rec.get("timeUnixNano"))
                ev_name = str(
                    attrs.get("event.name")
                    or (rec.get("body") or {}).get("stringValue")
                    or "unknown"
                )
                store.insert_lifecycle_log(
                    occurred_at=iso,
                    occurred_ts=ts,
                    seat_id=seat_id,
                    org_unit=org_unit,
                    event_name=ev_name,
                    reason_code=str(attrs.get("reason_code") or ""),
                    blocked_key=str(attrs.get("blocked_key") or ""),
                    profile_id=str(attrs.get("profile_id") or ""),
                )
                accepted += 1
    return {
        "partialSuccess": {"rejectedLogRecords": "0"},
        "accepted_logs": accepted,
        "stripped_forbidden_attributes": rejected_attrs,
    }
