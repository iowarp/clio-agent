"""In-process WAL SQLite operational rollup store for ``This CLIO`` scope.

Fed by the exact same ``ProjectedMetadataEvent`` stream as the OTLP exporter.
Works 100% offline even when ``telemetry.enabled = false``, and answers
``/v1/telemetry/*`` queries in <15ms without scanning raw JSONL journals.
Zero prompts, paths, tool args/outputs, or artifact lineage edges are stored.
"""

from __future__ import annotations

import math
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from clio_schemas.telemetry import (
    CapabilityKind,
    CapabilityUsageRow,
    FailureHotspotRow,
    ModelUsageRow,
    RuntimePosture,
    TelemetryScope,
    TelemetrySummary,
    TelemetryTimeseriesPoint,
)

from clio_agent.gact.provenance.tiers import ProjectedMetadataEvent


def percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile ``pct`` (0..100) over ``values``."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(ordered[low])
    weight = rank - low
    return float(ordered[low] * (1.0 - weight) + ordered[high] * weight)


def parse_window(
    window: str = "7d",
    *,
    start: str | None = None,
    end: str | None = None,
) -> tuple[datetime, datetime, int]:
    """Return ``(start_dt, end_dt, bucket_seconds)`` for a query window."""
    now = datetime.now(UTC)
    end_dt = _parse_iso(end) if end else now
    if start:
        start_dt = _parse_iso(start)
    else:
        key = (window or "7d").strip().lower()
        deltas = {
            "1h": timedelta(hours=1),
            "6h": timedelta(hours=6),
            "24h": timedelta(hours=24),
            "1d": timedelta(days=1),
            "7d": timedelta(days=7),
            "14d": timedelta(days=14),
            "30d": timedelta(days=30),
            "90d": timedelta(days=90),
        }
        start_dt = end_dt - deltas.get(key, timedelta(days=7))
    span_s = max(60.0, (end_dt - start_dt).total_seconds())
    if span_s <= 6 * 3600:
        bucket_s = 300  # 5m
    elif span_s <= 48 * 3600:
        bucket_s = 3600  # 1h
    else:
        bucket_s = 86400  # 1d
    return start_dt, end_dt, bucket_s


def _parse_iso(ts: str) -> datetime:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _worst_posture(postures: list[str]) -> RuntimePosture:
    if "error" in postures:
        return "error"
    if "degraded" in postures:
        return "degraded"
    return "healthy"


class OperationalRollupStore:
    """Shared WAL SQLite rollup store used by local ``This CLIO`` (and extended by Hub)."""

    def __init__(self, db_path: Path, *, scope: TelemetryScope = "local") -> None:
        self._db_path = db_path
        self._scope: TelemetryScope = scope
        self._lock = threading.Lock()
        self._initialized = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        try:
            conn.row_factory = sqlite3.Row
            if not self._initialized:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                self._init_schema(conn)
                self._initialized = True
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS turn_rollups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                occurred_ts REAL NOT NULL,
                seat_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                org_unit TEXT NOT NULL DEFAULT '',
                rollout_ring TEXT NOT NULL DEFAULT 'general',
                status TEXT NOT NULL,
                duration_ms REAL NOT NULL DEFAULT 0.0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                error_type TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_turn_ts ON turn_rollups(occurred_ts);

            CREATE TABLE IF NOT EXISTS llm_rollups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                occurred_ts REAL NOT NULL,
                seat_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                org_unit TEXT NOT NULL DEFAULT '',
                provider_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
                reasoning_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                duration_ms REAL NOT NULL DEFAULT 0.0,
                is_error INTEGER NOT NULL DEFAULT 0,
                error_type TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_llm_ts ON llm_rollups(occurred_ts);

            CREATE TABLE IF NOT EXISTS capability_rollups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                occurred_ts REAL NOT NULL,
                seat_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                org_unit TEXT NOT NULL DEFAULT '',
                capability_kind TEXT NOT NULL,
                capability_name TEXT NOT NULL,
                tool_family TEXT NOT NULL DEFAULT '',
                duration_ms REAL NOT NULL DEFAULT 0.0,
                is_error INTEGER NOT NULL DEFAULT 0,
                error_type TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_cap_ts ON capability_rollups(occurred_ts);

            CREATE TABLE IF NOT EXISTS failure_rollups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                occurred_ts REAL NOT NULL,
                seat_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                org_unit TEXT NOT NULL DEFAULT '',
                error_code TEXT NOT NULL,
                operation_name TEXT NOT NULL DEFAULT '',
                provider_id TEXT NOT NULL DEFAULT '',
                model_id TEXT NOT NULL DEFAULT '',
                capability_name TEXT NOT NULL DEFAULT '',
                duration_ms REAL NOT NULL DEFAULT 0.0
            );
            CREATE INDEX IF NOT EXISTS idx_fail_ts ON failure_rollups(occurred_ts);

            CREATE TABLE IF NOT EXISTS host_health (
                seat_id TEXT NOT NULL,
                subsystem TEXT NOT NULL,
                posture TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (seat_id, subsystem)
            );
            """
        )
        conn.commit()

    def record_metadata_event(
        self,
        event: ProjectedMetadataEvent,
        *,
        seat_id: str,
        org_unit: str = "",
        rollout_ring: str = "general",
    ) -> None:
        """Persist one constructive ``ProjectedMetadataEvent`` into local rollup tables."""
        dt = _parse_iso(event.occurred_at)
        iso = _iso_utc(dt)
        ts = dt.timestamp()
        etype = event.event_type
        duration_ms = max(0.0, float(event.duration_ms or 0.0))
        is_error = bool(event.error_code) or etype.endswith(".failed") or event.status == "failed"

        with self._lock, self._connect() as conn:
            if etype in {"turn.completed", "turn.failed", "turn.cancelled"}:
                turn_status = (
                    "cancelled"
                    if etype == "turn.cancelled" or event.status == "cancelled"
                    else ("failed" if is_error else "ok")
                )
                conn.execute(
                    """
                    INSERT INTO turn_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        rollout_ring, status, duration_ms, total_tokens, cost_usd, error_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        iso,
                        ts,
                        seat_id,
                        event.session_id,
                        org_unit,
                        rollout_ring,
                        turn_status,
                        duration_ms,
                        max(0, int(event.total_tokens or 0)),
                        max(0.0, float(event.cost_usd or 0.0)),
                        event.error_code or "",
                    ),
                )
                if is_error:
                    conn.execute(
                        """
                        INSERT INTO failure_rollups (
                            occurred_at, occurred_ts, seat_id, session_id, org_unit,
                            error_code, operation_name, provider_id, model_id,
                            capability_name, duration_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            iso,
                            ts,
                            seat_id,
                            event.session_id,
                            org_unit,
                            event.error_code or "turn_failed",
                            "clio.turn",
                            event.provider_id or "",
                            event.response_model or event.request_model or "",
                            "",
                            duration_ms,
                        ),
                    )
            elif etype in {"lm.call", "lm.call.completed", "lm.call.failed"}:
                provider = event.provider_id or "unknown"
                model = event.response_model or event.request_model or "unknown"
                conn.execute(
                    """
                    INSERT INTO llm_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        provider_id, model_id, input_tokens, output_tokens,
                        cache_read_tokens, cache_creation_tokens, reasoning_tokens,
                        cost_usd, duration_ms, is_error, error_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        iso,
                        ts,
                        seat_id,
                        event.session_id,
                        org_unit,
                        provider,
                        model,
                        max(0, int(event.input_tokens or 0)),
                        max(0, int(event.output_tokens or 0)),
                        max(0, int(event.cache_read_tokens or 0)),
                        max(0, int(event.cache_creation_tokens or 0)),
                        max(0, int(event.reasoning_tokens or 0)),
                        max(0.0, float(event.cost_usd or 0.0)),
                        duration_ms,
                        1 if is_error else 0,
                        event.error_code or "",
                    ),
                )
                if is_error:
                    conn.execute(
                        """
                        INSERT INTO failure_rollups (
                            occurred_at, occurred_ts, seat_id, session_id, org_unit,
                            error_code, operation_name, provider_id, model_id,
                            capability_name, duration_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            iso,
                            ts,
                            seat_id,
                            event.session_id,
                            org_unit,
                            event.error_code or "llm_error",
                            "chat",
                            provider,
                            model,
                            "",
                            duration_ms,
                        ),
                    )
            elif (
                etype.startswith("tool.")
                or etype.startswith("mcp_task.")
                or etype == "react.step.completed"
            ) and event.tool_name:
                cap_kind = "compute_adapter" if event.compute_adapter else "tool"
                cap_name = event.compute_adapter or event.tool_name
                conn.execute(
                    """
                    INSERT INTO capability_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        capability_kind, capability_name, tool_family,
                        duration_ms, is_error, error_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        iso,
                        ts,
                        seat_id,
                        event.session_id,
                        org_unit,
                        cap_kind,
                        cap_name,
                        event.tool_family or "",
                        duration_ms,
                        1 if is_error else 0,
                        event.error_code or "",
                    ),
                )
                if is_error:
                    conn.execute(
                        """
                        INSERT INTO failure_rollups (
                            occurred_at, occurred_ts, seat_id, session_id, org_unit,
                            error_code, operation_name, provider_id, model_id,
                            capability_name, duration_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            iso,
                            ts,
                            seat_id,
                            event.session_id,
                            org_unit,
                            event.error_code or "tool_error",
                            "execute_tool",
                            "",
                            "",
                            cap_name,
                            duration_ms,
                        ),
                    )
            conn.commit()

    def record_host_health(self, seat_id: str, subsystem: str, posture: str) -> None:
        now = _iso_utc(datetime.now(UTC))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO host_health (seat_id, subsystem, posture, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(seat_id, subsystem) DO UPDATE SET
                    posture = excluded.posture,
                    updated_at = excluded.updated_at
                """,
                (seat_id, subsystem, posture, now),
            )
            conn.commit()

    def query_summary(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        rollout_ring: str | None = None,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> TelemetrySummary:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        s_ts, e_ts = start_dt.timestamp(), end_dt.timestamp()

        with self._lock, self._connect() as conn:
            t_where = ["occurred_ts >= ?", "occurred_ts <= ?"]
            t_params: list[Any] = [s_ts, e_ts]
            if org_unit:
                t_where.append("org_unit = ?")
                t_params.append(org_unit)
            if rollout_ring:
                t_where.append("rollout_ring = ?")
                t_params.append(rollout_ring)
            turn_rows = conn.execute(
                f"SELECT status, duration_ms, seat_id, session_id, cost_usd, total_tokens "
                f"FROM turn_rollups WHERE {' AND '.join(t_where)}",
                t_params,
            ).fetchall()

            l_where = ["occurred_ts >= ?", "occurred_ts <= ?"]
            l_params: list[Any] = [s_ts, e_ts]
            if org_unit:
                l_where.append("org_unit = ?")
                l_params.append(org_unit)
            if provider_id:
                l_where.append("provider_id = ?")
                l_params.append(provider_id)
            if model_id:
                l_where.append("model_id = ?")
                l_params.append(model_id)
            llm_rows = conn.execute(
                f"SELECT input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, "
                f"reasoning_tokens, cost_usd, duration_ms, seat_id, session_id "
                f"FROM llm_rollups WHERE {' AND '.join(l_where)}",
                l_params,
            ).fetchall()

            health_rows = conn.execute("SELECT seat_id, posture FROM host_health").fetchall()

        total_turns = len(turn_rows)
        successful_turns = sum(1 for r in turn_rows if r["status"] == "ok")
        failed_turns = sum(1 for r in turn_rows if r["status"] == "failed")
        cancelled_turns = sum(1 for r in turn_rows if r["status"] == "cancelled")

        seats = {r["seat_id"] for r in turn_rows if r["seat_id"]} | {
            r["seat_id"] for r in llm_rows if r["seat_id"]
        }
        sessions = {r["session_id"] for r in turn_rows if r["session_id"]} | {
            r["session_id"] for r in llm_rows if r["session_id"]
        }

        input_tokens = sum(int(r["input_tokens"]) for r in llm_rows)
        output_tokens = sum(int(r["output_tokens"]) for r in llm_rows)
        cache_read = sum(int(r["cache_read_tokens"]) for r in llm_rows)
        cache_create = sum(int(r["cache_creation_tokens"]) for r in llm_rows)
        reasoning = sum(int(r["reasoning_tokens"]) for r in llm_rows)
        total_tokens = input_tokens + output_tokens + cache_read + cache_create + reasoning
        if total_tokens == 0 and turn_rows:
            total_tokens = sum(int(r["total_tokens"]) for r in turn_rows)

        cost_usd = sum(float(r["cost_usd"]) for r in llm_rows)
        if cost_usd == 0.0 and turn_rows:
            cost_usd = sum(float(r["cost_usd"]) for r in turn_rows)

        denom_prompt = input_tokens + cache_read
        cache_hit_ratio = (cache_read / denom_prompt) if denom_prompt > 0 else 0.0

        turn_durs = [float(r["duration_ms"]) for r in turn_rows]
        llm_durs = [float(r["duration_ms"]) for r in llm_rows]
        success_rate = (successful_turns / total_turns) if total_turns > 0 else 1.0

        postures = [str(r["posture"]) for r in health_rows]
        degraded_seats = {
            r["seat_id"] for r in health_rows if r["posture"] in {"degraded", "error"}
        }

        return TelemetrySummary(
            scope=self._scope,
            window_start=_iso_utc(start_dt),
            window_end=_iso_utc(end_dt),
            total_turns=total_turns,
            successful_turns=successful_turns,
            failed_turns=failed_turns,
            cancelled_turns=cancelled_turns,
            active_seats=len(seats),
            active_sessions=len(sessions),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_creation_tokens=cache_create,
            reasoning_tokens=reasoning,
            total_tokens=total_tokens,
            estimated_cost_usd=round(cost_usd, 6),
            cache_hit_ratio=round(min(1.0, max(0.0, cache_hit_ratio)), 4),
            turn_latency_p50_ms=round(percentile(turn_durs, 50.0), 2),
            turn_latency_p95_ms=round(percentile(turn_durs, 95.0), 2),
            llm_latency_p50_ms=round(percentile(llm_durs, 50.0), 2),
            llm_latency_p95_ms=round(percentile(llm_durs, 95.0), 2),
            success_rate=round(min(1.0, max(0.0, success_rate)), 4),
            host_posture=_worst_posture(postures),
            degraded_hosts=len(degraded_seats),
        )

    def query_timeseries(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
    ) -> list[TelemetryTimeseriesPoint]:
        start_dt, end_dt, bucket_s = parse_window(window, start=start, end=end)
        s_ts, e_ts = start_dt.timestamp(), end_dt.timestamp()
        with self._lock, self._connect() as conn:
            t_where = ["occurred_ts >= ?", "occurred_ts <= ?"]
            params: list[Any] = [s_ts, e_ts]
            if org_unit:
                t_where.append("org_unit = ?")
                params.append(org_unit)
            where_sql = " AND ".join(t_where)
            turns = conn.execute(
                f"SELECT occurred_ts, status, duration_ms, seat_id, cost_usd FROM turn_rollups WHERE {where_sql}",
                params,
            ).fetchall()
            llms = conn.execute(
                f"SELECT occurred_ts, input_tokens, output_tokens, cache_read_tokens, "
                f"reasoning_tokens, cost_usd, seat_id FROM llm_rollups WHERE {where_sql}",
                params,
            ).fetchall()
            fails = conn.execute(
                f"SELECT occurred_ts, error_code FROM failure_rollups WHERE {where_sql}",
                params,
            ).fetchall()

        buckets: dict[int, dict[str, Any]] = {}

        def _slot(ts: float) -> dict[str, Any]:
            idx = int(ts // bucket_s) * bucket_s
            slot = buckets.get(idx)
            if slot is None:
                slot = {
                    "turns": 0,
                    "failed_turns": 0,
                    "seats": set(),
                    "input": 0,
                    "output": 0,
                    "cache_read": 0,
                    "reasoning": 0,
                    "cost": 0.0,
                    "turn_cost": 0.0,
                    "durs": [],
                    "errors": 0,
                    "rate_limits": 0,
                }
                buckets[idx] = slot
            return slot

        for r in turns:
            slot = _slot(float(r["occurred_ts"]))
            slot["turns"] += 1
            if r["status"] == "failed":
                slot["failed_turns"] += 1
            if r["seat_id"]:
                slot["seats"].add(r["seat_id"])
            slot["durs"].append(float(r["duration_ms"]))
            slot["turn_cost"] += float(r["cost_usd"])

        for r in llms:
            slot = _slot(float(r["occurred_ts"]))
            if r["seat_id"]:
                slot["seats"].add(r["seat_id"])
            slot["input"] += int(r["input_tokens"])
            slot["output"] += int(r["output_tokens"])
            slot["cache_read"] += int(r["cache_read_tokens"])
            slot["reasoning"] += int(r["reasoning_tokens"])
            slot["cost"] += float(r["cost_usd"])

        for r in fails:
            slot = _slot(float(r["occurred_ts"]))
            slot["errors"] += 1
            code = str(r["error_code"]).lower()
            if "429" in code or "rate_limit" in code:
                slot["rate_limits"] += 1

        points: list[TelemetryTimeseriesPoint] = []
        for idx in sorted(buckets):
            slot = buckets[idx]
            b_start = datetime.fromtimestamp(idx, tz=UTC)
            b_end = datetime.fromtimestamp(idx + bucket_s, tz=UTC)
            points.append(
                TelemetryTimeseriesPoint(
                    bucket_start=_iso_utc(b_start),
                    bucket_end=_iso_utc(b_end),
                    turns=slot["turns"],
                    failed_turns=slot["failed_turns"],
                    active_seats=len(slot["seats"]),
                    input_tokens=slot["input"],
                    output_tokens=slot["output"],
                    cache_read_tokens=slot["cache_read"],
                    reasoning_tokens=slot["reasoning"],
                    estimated_cost_usd=round(
                        slot["cost"] if slot["cost"] > 0.0 else slot["turn_cost"], 6
                    ),
                    turn_latency_p50_ms=round(percentile(slot["durs"], 50.0), 2),
                    turn_latency_p95_ms=round(percentile(slot["durs"], 95.0), 2),
                    error_count=slot["errors"],
                    rate_limit_errors=slot["rate_limits"],
                )
            )
        return points

    def query_models(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        provider_id: str | None = None,
    ) -> list[ModelUsageRow]:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        where = ["occurred_ts >= ?", "occurred_ts <= ?"]
        params: list[Any] = [start_dt.timestamp(), end_dt.timestamp()]
        if org_unit:
            where.append("org_unit = ?")
            params.append(org_unit)
        if provider_id:
            where.append("provider_id = ?")
            params.append(provider_id)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT provider_id, model_id, org_unit, input_tokens, output_tokens, "
                f"cache_read_tokens, cache_creation_tokens, reasoning_tokens, cost_usd, "
                f"duration_ms, is_error FROM llm_rollups WHERE {' AND '.join(where)}",
                params,
            ).fetchall()

        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in rows:
            key = (str(r["provider_id"]), str(r["model_id"]), str(r["org_unit"]))
            g = grouped.setdefault(
                key,
                {
                    "req": 0,
                    "err": 0,
                    "in": 0,
                    "out": 0,
                    "cr": 0,
                    "cc": 0,
                    "reas": 0,
                    "cost": 0.0,
                    "durs": [],
                },
            )
            g["req"] += 1
            g["err"] += int(r["is_error"])
            g["in"] += int(r["input_tokens"])
            g["out"] += int(r["output_tokens"])
            g["cr"] += int(r["cache_read_tokens"])
            g["cc"] += int(r["cache_creation_tokens"])
            g["reas"] += int(r["reasoning_tokens"])
            g["cost"] += float(r["cost_usd"])
            g["durs"].append(float(r["duration_ms"]))

        out: list[ModelUsageRow] = []
        for (prov, model, ou), g in sorted(
            grouped.items(), key=lambda kv: kv[1]["cost"], reverse=True
        ):
            denom = g["in"] + g["cr"]
            ratio = (g["cr"] / denom) if denom > 0 else 0.0
            out.append(
                ModelUsageRow(
                    provider_id=prov,
                    model_id=model,
                    org_unit=ou,
                    request_count=g["req"],
                    error_count=g["err"],
                    input_tokens=g["in"],
                    output_tokens=g["out"],
                    cache_read_tokens=g["cr"],
                    cache_creation_tokens=g["cc"],
                    reasoning_tokens=g["reas"],
                    estimated_cost_usd=round(g["cost"], 6),
                    cache_hit_ratio=round(min(1.0, max(0.0, ratio)), 4),
                    latency_p50_ms=round(percentile(g["durs"], 50.0), 2),
                    latency_p95_ms=round(percentile(g["durs"], 95.0), 2),
                )
            )
        return out

    def query_capabilities(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        capability_kind: str | None = None,
    ) -> list[CapabilityUsageRow]:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        where = ["occurred_ts >= ?", "occurred_ts <= ?"]
        params: list[Any] = [start_dt.timestamp(), end_dt.timestamp()]
        if org_unit:
            where.append("org_unit = ?")
            params.append(org_unit)
        if capability_kind:
            where.append("capability_kind = ?")
            params.append(capability_kind)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT capability_kind, capability_name, tool_family, org_unit, "
                f"duration_ms, is_error, seat_id FROM capability_rollups WHERE {' AND '.join(where)}",
                params,
            ).fetchall()

        grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for r in rows:
            kind = str(r["capability_kind"])
            if kind not in {"tool", "skill", "viewer", "compute_adapter"}:
                kind = "tool"
            key = (kind, str(r["capability_name"]), str(r["tool_family"]), str(r["org_unit"]))
            g = grouped.setdefault(key, {"inv": 0, "fail": 0, "durs": [], "seats": set()})
            g["inv"] += 1
            g["fail"] += int(r["is_error"])
            g["durs"].append(float(r["duration_ms"]))
            if r["seat_id"]:
                g["seats"].add(r["seat_id"])

        out: list[CapabilityUsageRow] = []
        for (kind, name, fam, ou), g in sorted(
            grouped.items(), key=lambda kv: kv[1]["inv"], reverse=True
        ):
            succ = max(0, g["inv"] - g["fail"])
            rate = (succ / g["inv"]) if g["inv"] > 0 else 1.0
            out.append(
                CapabilityUsageRow(
                    capability_kind=cast(CapabilityKind, kind),
                    capability_name=name,
                    tool_family=fam,
                    org_unit=ou,
                    invocations=g["inv"],
                    success_count=succ,
                    failure_count=g["fail"],
                    success_rate=round(min(1.0, max(0.0, rate)), 4),
                    duration_p50_ms=round(percentile(g["durs"], 50.0), 2),
                    duration_p95_ms=round(percentile(g["durs"], 95.0), 2),
                    active_seats=len(g["seats"]),
                )
            )
        return out

    def query_failures(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        error_code: str | None = None,
    ) -> list[FailureHotspotRow]:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        where = ["occurred_ts >= ?", "occurred_ts <= ?"]
        params: list[Any] = [start_dt.timestamp(), end_dt.timestamp()]
        if org_unit:
            where.append("org_unit = ?")
            params.append(org_unit)
        if error_code:
            where.append("error_code = ?")
            params.append(error_code)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT error_code, operation_name, provider_id, model_id, capability_name, "
                f"org_unit, duration_ms, seat_id, session_id, occurred_at "
                f"FROM failure_rollups WHERE {' AND '.join(where)}",
                params,
            ).fetchall()

        grouped: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
        for r in rows:
            key = (
                str(r["error_code"]),
                str(r["operation_name"]),
                str(r["provider_id"]),
                str(r["model_id"]),
                str(r["capability_name"]),
                str(r["org_unit"]),
            )
            g = grouped.setdefault(
                key,
                {
                    "occ": 0,
                    "seats": set(),
                    "durs": [],
                    "first": str(r["occurred_at"]),
                    "last": str(r["occurred_at"]),
                    "sample_session": None,
                },
            )
            g["occ"] += 1
            if r["seat_id"]:
                g["seats"].add(r["seat_id"])
            g["durs"].append(float(r["duration_ms"]))
            ts_str = str(r["occurred_at"])
            if ts_str < g["first"]:
                g["first"] = ts_str
            if ts_str > g["last"]:
                g["last"] = ts_str
            if self._scope == "local" and r["session_id"]:
                g["sample_session"] = str(r["session_id"])

        out: list[FailureHotspotRow] = []
        for (code, op, prov, model, cap, ou), g in sorted(
            grouped.items(), key=lambda kv: kv[1]["occ"], reverse=True
        ):
            out.append(
                FailureHotspotRow(
                    error_code=code,
                    operation_name=op,
                    provider_id=prov,
                    model_id=model,
                    capability_name=cap,
                    org_unit=ou,
                    occurrences=g["occ"],
                    affected_seats=len(g["seats"]),
                    latency_p99_ms=round(percentile(g["durs"], 99.0), 2),
                    first_seen_at=g["first"],
                    last_seen_at=g["last"],
                    sample_session_id=g["sample_session"] if self._scope == "local" else None,
                )
            )
        return out
