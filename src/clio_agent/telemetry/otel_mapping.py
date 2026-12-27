"""Deterministic W3C ID derivation and OTLP/HTTP 1.3 JSON mapping from ProjectedMetadataEvent.

Strict separation:
- Consumes ONLY ``ProjectedMetadataEvent`` (constructive metadata allow-list).
- Emits the 4 justified operational spans: ``clio.turn``, ``chat {model}``,
  ``execute_tool {safe_tool_name}``, ``invoke_agent {safe_agent_id}``.
  Never emits ``clio.artifact.transform``.
- Emits the 7 justified metrics instruments:
  ``gen_ai.client.token.usage``, ``clio.turn.cost``,
  ``gen_ai.client.operation.duration``, ``clio.turn.duration``,
  ``clio.capability.invocations``, ``clio.runtime.health``,
  ``clio.telemetry.spool.bytes``.
- Emits out-of-session daemon/policy lifecycle ``ResourceLogs`` only.
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from clio_agent.gact.provenance.tiers import ProjectedMetadataEvent
from clio_agent.traceparent import TraceParent

# Standard OTel histogram buckets in seconds for turn/LLM/tool duration
DURATION_BUCKETS_S: tuple[float, ...] = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)

ALLOWED_LIFECYCLE_LOG_EVENTS: frozenset[str] = frozenset(
    {
        "clio.startup.ready",
        "clio.policy.applied",
        "clio.policy.violation_blocked",
        "clio.sandbox.degraded",
        "clio.core.wal_repaired",
    }
)


def derive_trace_id(session_id: str, turn_or_trace_id: str) -> str:
    """Derive a deterministic non-zero 32-char lowercase hex W3C traceId."""
    raw = f"clio.trace:{session_id}:{turn_or_trace_id}".encode()
    digest = hashlib.blake2b(raw, digest_size=16).hexdigest()
    return digest if digest != "0" * 32 else ("1" + "0" * 31)


def derive_span_id(correlation_key: str) -> str:
    """Derive a deterministic non-zero 16-char lowercase hex W3C spanId."""
    raw = f"clio.span:{correlation_key}".encode()
    digest = hashlib.blake2b(raw, digest_size=8).hexdigest()
    return digest if digest != "0" * 16 else ("1" + "0" * 15)


def turn_span_id(session_id: str, turn_id: str) -> str:
    """The span of a turn, known before the turn ends so the spans inside it can name it."""

    return derive_span_id(f"turn:{session_id}:{turn_id}")


def _iso_to_unix_nano(ts: str) -> int:
    if not ts:
        return time.time_ns()
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1_000_000_000)
    except ValueError:
        return time.time_ns()


def _otlp_attr(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _attrs_dict_to_otlp(attrs: dict[str, Any]) -> list[dict[str, Any]]:
    return [_otlp_attr(k, v) for k, v in attrs.items() if v is not None and v != ""]


def _histogram_bucket_counts(samples: list[float], bounds: tuple[float, ...]) -> list[str]:
    counts = [0] * (len(bounds) + 1)
    for sample in samples:
        placed = False
        for idx, bound in enumerate(bounds):
            if sample <= bound:
                counts[idx] += 1
                placed = True
                break
        if not placed:
            counts[-1] += 1
    return [str(c) for c in counts]


class OtelBatchAccumulator:
    """In-process streaming correlator and 15-second OTLP batch builder."""

    def __init__(self) -> None:
        self._spans: list[dict[str, Any]] = []
        self._logs: list[dict[str, Any]] = []
        self._started_ns: dict[str, int] = {}
        #: Turns whose run carried the caller's ``traceparent``, and the span they go under.
        self._joined: dict[str, TraceParent] = {}
        self._token_counts: dict[tuple[tuple[str, str], ...], int] = defaultdict(int)
        self._cost_sums: dict[tuple[tuple[str, str], ...], float] = defaultdict(float)
        self._capability_counts: dict[tuple[tuple[str, str], ...], int] = defaultdict(int)
        self._op_durations: dict[tuple[tuple[str, str], ...], list[float]] = defaultdict(list)
        self._turn_durations: dict[tuple[tuple[str, str], ...], list[float]] = defaultdict(list)
        self._runtime_health: dict[tuple[str, str], int] = {}
        self._spool_bytes: dict[str, int] = {}

    def join_trace(self, turn_id: str, parent: TraceParent) -> None:
        """Put the spans of ``turn_id`` in ``parent``'s trace, the turn's own under its span."""

        self._joined[turn_id] = parent
        if len(self._joined) > 2048:
            self._joined.pop(next(iter(self._joined)))

    def record_metadata_event(
        self,
        event: ProjectedMetadataEvent,
        *,
        org_unit: str = "",
        rollout_ring: str = "general",
        include_traces: bool = True,
    ) -> None:
        """Ingest one constructive ``ProjectedMetadataEvent`` into spans and metrics."""
        etype = event.event_type
        end_ns = _iso_to_unix_nano(event.occurred_at)
        corr_key = f"{event.session_id}:{event.turn_id}:{event.span_id or event.event_id}"

        if etype in {
            "turn.started",
            "llm.request.started",
            "tool.call.started",
            "agent.invocation.started",
        }:
            self._started_ns[corr_key] = end_ns
            if len(self._started_ns) > 2048:
                oldest = next(iter(self._started_ns))
                self._started_ns.pop(oldest, None)
            return

        duration_ms = event.duration_ms
        start_ns = self._started_ns.pop(corr_key, None)
        if duration_ms is None and start_ns is not None and end_ns >= start_ns:
            duration_ms = (end_ns - start_ns) / 1_000_000.0
        if start_ns is None:
            start_ns = max(0, end_ns - int((duration_ms or 0.0) * 1_000_000))
        duration_s = max(0.0, (duration_ms or 0.0) / 1000.0)

        joined = self._joined.get(event.turn_id)
        trace_id = (
            joined.trace_id
            if joined is not None
            else derive_trace_id(event.session_id, event.turn_id or event.trace_id)
        )
        span_id = derive_span_id(event.span_id or event.event_id)
        # An event's own parent is one that is not exported (a step, a call's start), so
        # what a turn did goes under the turn's span.
        turn_span = turn_span_id(event.session_id, event.turn_id) if event.turn_id else ""
        parent_span_id = turn_span

        is_error = bool(event.error_code) or etype.endswith(".failed") or event.status == "failed"
        span_status = (
            {"code": 2, "message": event.error_code or "error"} if is_error else {"code": 1}
        )

        # 1. Turn completion
        if etype in {"turn.completed", "turn.failed", "turn.cancelled"}:
            turn_status = (
                "cancelled"
                if etype == "turn.cancelled" or event.status == "cancelled"
                else ("failed" if is_error else "ok")
            )
            span_id = turn_span or span_id
            parent_span_id = joined.span_id if joined is not None else ""
            turn_key = (("clio.turn.status", turn_status), ("clio.rollout.ring", rollout_ring))
            self._turn_durations[turn_key].append(duration_s)
            if include_traces:
                attrs = {
                    "gen_ai.conversation.id": hashlib.blake2b(
                        f"conv:{event.session_id}".encode(), digest_size=8
                    ).hexdigest(),
                    "clio.turn.status": turn_status,
                    "clio.usage.total_tokens": event.total_tokens,
                    "clio.usage.cost_usd": event.cost_usd,
                    "clio.rollout.ring": rollout_ring,
                    "error.type": event.error_code,
                }
                self._spans.append(
                    {
                        "traceId": trace_id,
                        "spanId": span_id,
                        "parentSpanId": parent_span_id,
                        "name": "clio.turn",
                        "kind": 1,
                        "startTimeUnixNano": str(start_ns),
                        "endTimeUnixNano": str(end_ns),
                        "attributes": _attrs_dict_to_otlp(attrs),
                        "status": span_status,
                    }
                )
            return

        # 2. Per-call LM invocation (lm.call is the authoritative per-request event)
        if etype in {"lm.call", "lm.call.completed", "lm.call.failed"}:
            provider = event.provider_id or "unknown"
            model = event.response_model or event.request_model or "unknown"
            base_dims: list[tuple[str, str]] = [
                ("gen_ai.provider.name", provider),
                ("gen_ai.request.model", model),
            ]
            if org_unit:
                base_dims.append(("clio.org.unit", org_unit))

            for token_type, count in (
                ("input", event.input_tokens),
                ("output", event.output_tokens),
                ("cache_read", event.cache_read_tokens),
                ("cache_creation", event.cache_creation_tokens),
                ("reasoning", event.reasoning_tokens),
            ):
                if count and count > 0:
                    key = tuple(sorted([*base_dims, ("gen_ai.token.type", token_type)]))
                    self._token_counts[key] += int(count)

            if event.cost_usd and event.cost_usd > 0:
                self._cost_sums[tuple(sorted(base_dims))] += float(event.cost_usd)

            op_dims = [
                ("gen_ai.operation.name", "chat"),
                ("gen_ai.provider.name", provider),
                ("gen_ai.request.model", model),
            ]
            if event.error_code:
                op_dims.append(("error.type", event.error_code))
            self._op_durations[tuple(sorted(op_dims))].append(duration_s)

            if include_traces:
                attrs = {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.conversation.id": hashlib.blake2b(
                        f"conv:{event.session_id}".encode(), digest_size=8
                    ).hexdigest(),
                    "gen_ai.provider.name": provider,
                    "gen_ai.request.model": event.request_model or model,
                    "gen_ai.response.model": event.response_model or model,
                    "gen_ai.usage.input_tokens": event.input_tokens,
                    "gen_ai.usage.output_tokens": event.output_tokens,
                    "gen_ai.usage.cache_read.input_tokens": event.cache_read_tokens,
                    "gen_ai.usage.cache_creation.input_tokens": event.cache_creation_tokens,
                    "clio.usage.reasoning_tokens": event.reasoning_tokens,
                    "clio.usage.cost_usd": event.cost_usd,
                    "error.type": event.error_code,
                }
                self._spans.append(
                    {
                        "traceId": trace_id,
                        "spanId": span_id,
                        "parentSpanId": parent_span_id,
                        "name": f"chat {model}",
                        "kind": 3,
                        "startTimeUnixNano": str(start_ns),
                        "endTimeUnixNano": str(end_ns),
                        "attributes": _attrs_dict_to_otlp(attrs),
                        "status": span_status,
                    }
                )
            return

        # 3. Tool / capability invocations
        if (
            etype.startswith("tool.")
            or etype.startswith("mcp_task.")
            or etype == "react.step.completed"
        ) and event.tool_name:
            cap_kind = "compute_adapter" if event.compute_adapter else "tool"
            cap_name = event.compute_adapter or event.tool_name
            cap_status = "error" if is_error else "ok"
            cap_dims = [
                ("clio.capability.kind", cap_kind),
                ("clio.capability.name", cap_name),
                ("clio.status", cap_status),
            ]
            if event.tool_family:
                cap_dims.append(("clio.tool.family", event.tool_family))
            if event.error_code:
                cap_dims.append(("error.type", event.error_code))
            self._capability_counts[tuple(sorted(cap_dims))] += 1

            op_dims = [
                ("gen_ai.operation.name", "execute_tool"),
                ("gen_ai.tool.name", event.tool_name),
            ]
            if event.error_code:
                op_dims.append(("error.type", event.error_code))
            self._op_durations[tuple(sorted(op_dims))].append(duration_s)

            if include_traces:
                attrs = {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": event.tool_name,
                    "clio.tool.family": event.tool_family,
                    "clio.compute.adapter": event.compute_adapter,
                    "error.type": event.error_code,
                }
                self._spans.append(
                    {
                        "traceId": trace_id,
                        "spanId": span_id,
                        "parentSpanId": parent_span_id,
                        "name": f"execute_tool {event.tool_name}",
                        "kind": 1,
                        "startTimeUnixNano": str(start_ns),
                        "endTimeUnixNano": str(end_ns),
                        "attributes": _attrs_dict_to_otlp(attrs),
                        "status": span_status,
                    }
                )
            return

        # 4. Agent / expert delegation invocations
        if (
            etype.startswith("agent.invocation.")
            or etype.startswith("expert.lifecycle.")
            or etype.startswith("delegation.")
        ) and event.agent_id:
            op_dims = [
                ("gen_ai.operation.name", "invoke_agent"),
                ("gen_ai.agent.id", event.agent_id),
            ]
            if event.error_code:
                op_dims.append(("error.type", event.error_code))
            self._op_durations[tuple(sorted(op_dims))].append(duration_s)
            if include_traces:
                attrs = {
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.id": event.agent_id,
                    "error.type": event.error_code,
                }
                self._spans.append(
                    {
                        "traceId": trace_id,
                        "spanId": span_id,
                        "parentSpanId": parent_span_id,
                        "name": f"invoke_agent {event.agent_id}",
                        "kind": 1,
                        "startTimeUnixNano": str(start_ns),
                        "endTimeUnixNano": str(end_ns),
                        "attributes": _attrs_dict_to_otlp(attrs),
                        "status": span_status,
                    }
                )

    def record_runtime_health(self, subsystem: str, posture: str) -> None:
        """Record a host subsystem posture gauge (``sandbox``, ``clio_core``, ``provenance_queue``)."""
        self._runtime_health[(subsystem, posture)] = 1

    def record_spool_bytes(self, queued_bytes: int, failed_batches: int) -> None:
        """Record OTLP spool self-observability gauges."""
        self._spool_bytes["queued"] = max(0, int(queued_bytes))
        self._spool_bytes["failed_batches"] = max(0, int(failed_batches))

    def record_lifecycle_log(self, event_name: str, attributes: dict[str, Any]) -> None:
        """Record one allow-listed out-of-session daemon/policy lifecycle log record."""
        if event_name not in ALLOWED_LIFECYCLE_LOG_EVENTS:
            return
        now_ns = str(time.time_ns())
        self._logs.append(
            {
                "timeUnixNano": now_ns,
                "observedTimeUnixNano": now_ns,
                "severityNumber": 9,
                "severityText": "INFO",
                "body": {"stringValue": event_name},
                "attributes": _attrs_dict_to_otlp({"event.name": event_name, **attributes}),
            }
        )

    def drain_otlp_payloads(
        self,
        resource_attributes: list[dict[str, Any]],
        *,
        signals: tuple[str, ...] = ("metrics", "traces", "logs"),
    ) -> dict[str, dict[str, Any]]:
        """Drain accumulated spans, metrics, and logs into OTLP/HTTP 1.3 JSON payloads."""
        now_ns = str(time.time_ns())
        out: dict[str, dict[str, Any]] = {}
        scope = {"name": "clio-agent.telemetry", "version": "1.0.0"}

        if "traces" in signals and self._spans:
            spans = self._spans
            self._spans = []
            out["traces"] = {
                "resourceSpans": [
                    {
                        "resource": {"attributes": resource_attributes},
                        "scopeSpans": [{"scope": scope, "spans": spans}],
                    }
                ]
            }
        else:
            self._spans = []

        metrics_list: list[dict[str, Any]] = []
        if "metrics" in signals:
            if self._token_counts:
                metrics_list.append(
                    {
                        "name": "gen_ai.client.token.usage",
                        "unit": "{token}",
                        "sum": {
                            "aggregationTemporality": 1,
                            "isMonotonic": True,
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr(k, v) for k, v in dims],
                                    "timeUnixNano": now_ns,
                                    "asInt": str(val),
                                }
                                for dims, val in self._token_counts.items()
                            ],
                        },
                    }
                )
            if self._cost_sums:
                metrics_list.append(
                    {
                        "name": "clio.turn.cost",
                        "unit": "USD",
                        "sum": {
                            "aggregationTemporality": 1,
                            "isMonotonic": True,
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr(k, v) for k, v in dims],
                                    "timeUnixNano": now_ns,
                                    "asDouble": round(val, 8),
                                }
                                for dims, val in self._cost_sums.items()
                            ],
                        },
                    }
                )
            if self._op_durations:
                metrics_list.append(
                    {
                        "name": "gen_ai.client.operation.duration",
                        "unit": "s",
                        "histogram": {
                            "aggregationTemporality": 1,
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr(k, v) for k, v in dims],
                                    "timeUnixNano": now_ns,
                                    "count": str(len(samples)),
                                    "sum": round(sum(samples), 6),
                                    "explicitBounds": list(DURATION_BUCKETS_S),
                                    "bucketCounts": _histogram_bucket_counts(
                                        samples, DURATION_BUCKETS_S
                                    ),
                                }
                                for dims, samples in self._op_durations.items()
                            ],
                        },
                    }
                )
            if self._turn_durations:
                metrics_list.append(
                    {
                        "name": "clio.turn.duration",
                        "unit": "s",
                        "histogram": {
                            "aggregationTemporality": 1,
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr(k, v) for k, v in dims],
                                    "timeUnixNano": now_ns,
                                    "count": str(len(samples)),
                                    "sum": round(sum(samples), 6),
                                    "explicitBounds": list(DURATION_BUCKETS_S),
                                    "bucketCounts": _histogram_bucket_counts(
                                        samples, DURATION_BUCKETS_S
                                    ),
                                }
                                for dims, samples in self._turn_durations.items()
                            ],
                        },
                    }
                )
            if self._capability_counts:
                metrics_list.append(
                    {
                        "name": "clio.capability.invocations",
                        "unit": "{call}",
                        "sum": {
                            "aggregationTemporality": 1,
                            "isMonotonic": True,
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr(k, v) for k, v in dims],
                                    "timeUnixNano": now_ns,
                                    "asInt": str(val),
                                }
                                for dims, val in self._capability_counts.items()
                            ],
                        },
                    }
                )
            if self._runtime_health:
                metrics_list.append(
                    {
                        "name": "clio.runtime.health",
                        "unit": "1",
                        "gauge": {
                            "dataPoints": [
                                {
                                    "attributes": [
                                        _otlp_attr("clio.subsystem", sub),
                                        _otlp_attr("clio.posture", pos),
                                    ],
                                    "timeUnixNano": now_ns,
                                    "asInt": str(val),
                                }
                                for (sub, pos), val in self._runtime_health.items()
                            ]
                        },
                    }
                )
            if self._spool_bytes:
                metrics_list.append(
                    {
                        "name": "clio.telemetry.spool.bytes",
                        "unit": "By",
                        "gauge": {
                            "dataPoints": [
                                {
                                    "attributes": [_otlp_attr("clio.spool.state", st)],
                                    "timeUnixNano": now_ns,
                                    "asInt": str(val),
                                }
                                for st, val in self._spool_bytes.items()
                            ]
                        },
                    }
                )

        self._token_counts.clear()
        self._cost_sums.clear()
        self._capability_counts.clear()
        self._op_durations.clear()
        self._turn_durations.clear()
        self._runtime_health.clear()

        if metrics_list:
            out["metrics"] = {
                "resourceMetrics": [
                    {
                        "resource": {"attributes": resource_attributes},
                        "scopeMetrics": [{"scope": scope, "metrics": metrics_list}],
                    }
                ]
            }

        if "logs" in signals and self._logs:
            logs = self._logs
            self._logs = []
            out["logs"] = {
                "resourceLogs": [
                    {
                        "resource": {"attributes": resource_attributes},
                        "scopeLogs": [{"scope": scope, "logRecords": logs}],
                    }
                ]
            }
        else:
            self._logs = []

        return out
