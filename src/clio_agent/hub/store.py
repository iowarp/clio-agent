"""Hub WAL SQLite hot rollup store + daily PyArrow Parquet archive."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import pyarrow as pa
import pyarrow.parquet as pq
from clio_schemas.telemetry import (
    FleetClientRow,
    HostOsType,
    RuntimePosture,
)

from clio_agent import paths
from clio_agent.policy.loader import active_managed_policy
from clio_agent.telemetry.local_store import OperationalRollupStore, _iso_utc, parse_window

logger = logging.getLogger(__name__)

_HUB_LOCK = threading.Lock()
_HUB_SINGLETON: HubTelemetryStore | None = None


class HubTelemetryStore(OperationalRollupStore):
    """Organization-scope operational rollup store with fleet tracking and Parquet archive."""

    def __init__(self, db_path: Path, *, parquet_dir: Path) -> None:
        super().__init__(db_path, scope="organization")
        self._parquet_dir = parquet_dir

    @property
    def parquet_dir(self) -> Path:
        return self._parquet_dir

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        super()._init_schema(conn)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS fleet_clients (
                seat_id TEXT PRIMARY KEY,
                org_unit TEXT NOT NULL DEFAULT '',
                client_version TEXT NOT NULL DEFAULT '0.0.0',
                os_type TEXT NOT NULL DEFAULT 'linux',
                host_arch TEXT NOT NULL DEFAULT '',
                rollout_ring TEXT NOT NULL DEFAULT 'general',
                policy_profile_id TEXT NOT NULL DEFAULT '',
                policy_version TEXT NOT NULL DEFAULT '',
                sandbox_posture TEXT NOT NULL DEFAULT 'healthy',
                clio_core_posture TEXT NOT NULL DEFAULT 'healthy',
                provenance_queue_posture TEXT NOT NULL DEFAULT 'healthy',
                spool_queued_bytes INTEGER NOT NULL DEFAULT 0,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS lifecycle_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                occurred_ts REAL NOT NULL,
                seat_id TEXT NOT NULL,
                org_unit TEXT NOT NULL DEFAULT '',
                event_name TEXT NOT NULL,
                reason_code TEXT NOT NULL DEFAULT '',
                blocked_key TEXT NOT NULL DEFAULT '',
                profile_id TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_lifecycle_ts ON lifecycle_logs(occurred_ts);
            """
        )
        conn.commit()

    def upsert_fleet_client(
        self,
        *,
        seat_id: str,
        org_unit: str,
        client_version: str,
        os_type: str,
        host_arch: str,
        rollout_ring: str,
        policy_profile_id: str,
        policy_version: str,
        spool_queued_bytes: int | None = None,
        subsystem_postures: dict[str, str] | None = None,
    ) -> None:
        if not seat_id:
            return
        now = _iso_utc(datetime.now(UTC))
        norm_os = os_type if os_type in {"windows", "darwin", "linux"} else "linux"
        norm_ring = rollout_ring if rollout_ring in {"canary", "pilot", "general"} else "general"
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT sandbox_posture, clio_core_posture, provenance_queue_posture, "
                "spool_queued_bytes FROM fleet_clients WHERE seat_id = ?",
                (seat_id,),
            ).fetchone()
            sb = str(existing["sandbox_posture"]) if existing else "healthy"
            cc = str(existing["clio_core_posture"]) if existing else "healthy"
            pq_p = str(existing["provenance_queue_posture"]) if existing else "healthy"
            sp_bytes = int(existing["spool_queued_bytes"]) if existing else 0

            if subsystem_postures:
                if "sandbox" in subsystem_postures:
                    sb = subsystem_postures["sandbox"]
                if "clio_core" in subsystem_postures:
                    cc = subsystem_postures["clio_core"]
                if "provenance_queue" in subsystem_postures:
                    pq_p = subsystem_postures["provenance_queue"]
            if spool_queued_bytes is not None:
                sp_bytes = max(0, int(spool_queued_bytes))

            conn.execute(
                """
                INSERT INTO fleet_clients (
                    seat_id, org_unit, client_version, os_type, host_arch, rollout_ring,
                    policy_profile_id, policy_version, sandbox_posture, clio_core_posture,
                    provenance_queue_posture, spool_queued_bytes, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(seat_id) DO UPDATE SET
                    org_unit = excluded.org_unit,
                    client_version = excluded.client_version,
                    os_type = excluded.os_type,
                    host_arch = excluded.host_arch,
                    rollout_ring = excluded.rollout_ring,
                    policy_profile_id = excluded.policy_profile_id,
                    policy_version = excluded.policy_version,
                    sandbox_posture = excluded.sandbox_posture,
                    clio_core_posture = excluded.clio_core_posture,
                    provenance_queue_posture = excluded.provenance_queue_posture,
                    spool_queued_bytes = excluded.spool_queued_bytes,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    seat_id,
                    org_unit,
                    client_version or "0.0.0",
                    norm_os,
                    host_arch,
                    norm_ring,
                    policy_profile_id,
                    policy_version,
                    sb,
                    cc,
                    pq_p,
                    sp_bytes,
                    now,
                ),
            )
            conn.commit()

    def insert_turn_row(
        self,
        *,
        occurred_at: str,
        occurred_ts: float,
        seat_id: str,
        session_id: str,
        org_unit: str,
        rollout_ring: str,
        status: str,
        duration_ms: float,
        total_tokens: int,
        cost_usd: float,
        error_type: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO turn_rollups (
                    occurred_at, occurred_ts, seat_id, session_id, org_unit,
                    rollout_ring, status, duration_ms, total_tokens, cost_usd, error_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    occurred_at,
                    occurred_ts,
                    seat_id,
                    session_id,
                    org_unit,
                    rollout_ring,
                    status,
                    max(0.0, duration_ms),
                    max(0, total_tokens),
                    max(0.0, cost_usd),
                    error_type,
                ),
            )
            if error_type or status == "failed":
                conn.execute(
                    """
                    INSERT INTO failure_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        error_code, operation_name, provider_id, model_id,
                        capability_name, duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        occurred_at,
                        occurred_ts,
                        seat_id,
                        "",
                        org_unit,
                        error_type or "turn_failed",
                        "clio.turn",
                        "",
                        "",
                        "",
                        max(0.0, duration_ms),
                    ),
                )
            conn.commit()

    def insert_llm_row(
        self,
        *,
        occurred_at: str,
        occurred_ts: float,
        seat_id: str,
        session_id: str,
        org_unit: str,
        provider_id: str,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int,
        cache_creation_tokens: int,
        reasoning_tokens: int,
        cost_usd: float,
        duration_ms: float,
        is_error: bool,
        error_type: str,
    ) -> None:
        with self._lock, self._connect() as conn:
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
                    occurred_at,
                    occurred_ts,
                    seat_id,
                    session_id,
                    org_unit,
                    provider_id or "unknown",
                    model_id or "unknown",
                    max(0, input_tokens),
                    max(0, output_tokens),
                    max(0, cache_read_tokens),
                    max(0, cache_creation_tokens),
                    max(0, reasoning_tokens),
                    max(0.0, cost_usd),
                    max(0.0, duration_ms),
                    1 if is_error else 0,
                    error_type,
                ),
            )
            if is_error or error_type:
                conn.execute(
                    """
                    INSERT INTO failure_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        error_code, operation_name, provider_id, model_id,
                        capability_name, duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        occurred_at,
                        occurred_ts,
                        seat_id,
                        "",
                        org_unit,
                        error_type or "llm_error",
                        "chat",
                        provider_id or "unknown",
                        model_id or "unknown",
                        "",
                        max(0.0, duration_ms),
                    ),
                )
            conn.commit()

    def insert_capability_row(
        self,
        *,
        occurred_at: str,
        occurred_ts: float,
        seat_id: str,
        org_unit: str,
        capability_kind: str,
        capability_name: str,
        tool_family: str,
        duration_ms: float,
        is_error: bool,
        error_type: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO capability_rollups (
                    occurred_at, occurred_ts, seat_id, session_id, org_unit,
                    capability_kind, capability_name, tool_family,
                    duration_ms, is_error, error_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    occurred_at,
                    occurred_ts,
                    seat_id,
                    "",
                    org_unit,
                    capability_kind or "tool",
                    capability_name or "unknown",
                    tool_family,
                    max(0.0, duration_ms),
                    1 if is_error else 0,
                    error_type,
                ),
            )
            if is_error or error_type:
                conn.execute(
                    """
                    INSERT INTO failure_rollups (
                        occurred_at, occurred_ts, seat_id, session_id, org_unit,
                        error_code, operation_name, provider_id, model_id,
                        capability_name, duration_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        occurred_at,
                        occurred_ts,
                        seat_id,
                        "",
                        org_unit,
                        error_type or "tool_error",
                        "execute_tool",
                        "",
                        "",
                        capability_name or "unknown",
                        max(0.0, duration_ms),
                    ),
                )
            conn.commit()

    def insert_lifecycle_log(
        self,
        *,
        occurred_at: str,
        occurred_ts: float,
        seat_id: str,
        org_unit: str,
        event_name: str,
        reason_code: str = "",
        blocked_key: str = "",
        profile_id: str = "",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lifecycle_logs (
                    occurred_at, occurred_ts, seat_id, org_unit,
                    event_name, reason_code, blocked_key, profile_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    occurred_at,
                    occurred_ts,
                    seat_id,
                    org_unit,
                    event_name,
                    reason_code,
                    blocked_key,
                    profile_id,
                ),
            )
            conn.commit()

    def query_fleet_clients(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
        org_unit: str | None = None,
        rollout_ring: str | None = None,
    ) -> list[FleetClientRow]:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        s_ts, e_ts = start_dt.timestamp(), end_dt.timestamp()
        target_env = active_managed_policy()
        target_id = target_env.profile.profile_id if target_env is not None else ""
        target_ver = target_env.profile.version if target_env is not None else ""

        where: list[str] = []
        params: list[Any] = []
        if org_unit:
            where.append("org_unit = ?")
            params.append(org_unit)
        if rollout_ring:
            where.append("rollout_ring = ?")
            params.append(rollout_ring)
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        with self._lock, self._connect() as conn:
            clients = conn.execute(
                f"SELECT * FROM fleet_clients {where_sql} ORDER BY last_seen_at DESC",
                params,
            ).fetchall()
            turn_counts = {
                str(r["seat_id"]): int(r["cnt"])
                for r in conn.execute(
                    "SELECT seat_id, COUNT(*) AS cnt FROM turn_rollups "
                    "WHERE occurred_ts >= ? AND occurred_ts <= ? GROUP BY seat_id",
                    (s_ts, e_ts),
                ).fetchall()
            }

        out: list[FleetClientRow] = []
        for r in clients:
            seat = str(r["seat_id"])
            os_val = str(r["os_type"])
            norm_os: HostOsType = cast(
                HostOsType,
                os_val if os_val in {"windows", "darwin", "linux"} else "linux",
            )
            ring_val = str(r["rollout_ring"])
            norm_ring: Literal["canary", "pilot", "general"] = cast(
                Literal["canary", "pilot", "general"],
                ring_val if ring_val in {"canary", "pilot", "general"} else "general",
            )
            drift = bool(
                target_id
                and (
                    str(r["policy_profile_id"]) != target_id
                    or str(r["policy_version"]) != target_ver
                )
            )
            out.append(
                FleetClientRow(
                    seat_id=seat,
                    org_unit=str(r["org_unit"]),
                    client_version=str(r["client_version"] or "0.0.0"),
                    os_type=norm_os,
                    host_arch=str(r["host_arch"]),
                    rollout_ring=norm_ring,
                    policy_profile_id=str(r["policy_profile_id"]),
                    policy_version=str(r["policy_version"]),
                    policy_drift=drift,
                    sandbox_posture=cast(RuntimePosture, str(r["sandbox_posture"] or "healthy")),
                    clio_core_posture=cast(
                        RuntimePosture, str(r["clio_core_posture"] or "healthy")
                    ),
                    provenance_queue_posture=cast(
                        RuntimePosture, str(r["provenance_queue_posture"] or "healthy")
                    ),
                    spool_queued_bytes=max(0, int(r["spool_queued_bytes"] or 0)),
                    turns_in_window=turn_counts.get(seat, 0),
                    last_seen_at=str(r["last_seen_at"]),
                )
            )
        return out

    def query_cohorts(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        start_dt, end_dt, _ = parse_window(window, start=start, end=end)
        s_ts, e_ts = start_dt.timestamp(), end_dt.timestamp()
        with self._lock, self._connect() as conn:
            turns = conn.execute(
                "SELECT org_unit, seat_id, status, total_tokens, cost_usd FROM turn_rollups "
                "WHERE occurred_ts >= ? AND occurred_ts <= ?",
                (s_ts, e_ts),
            ).fetchall()
            llms = conn.execute(
                "SELECT org_unit, input_tokens, output_tokens, cache_read_tokens, "
                "cache_creation_tokens, reasoning_tokens, cost_usd "
                "FROM llm_rollups WHERE occurred_ts >= ? AND occurred_ts <= ?",
                (s_ts, e_ts),
            ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for r in turns:
            ou = str(r["org_unit"] or "unassigned")
            g = grouped.setdefault(
                ou,
                {
                    "turns": 0,
                    "failed": 0,
                    "seats": set(),
                    "tokens": 0,
                    "turn_tokens": 0,
                    "cost": 0.0,
                    "turn_cost": 0.0,
                },
            )
            g["turns"] += 1
            if r["status"] == "failed":
                g["failed"] += 1
            if r["seat_id"]:
                g["seats"].add(r["seat_id"])
            g["turn_tokens"] += int(r["total_tokens"])
            g["turn_cost"] += float(r["cost_usd"])
        for r in llms:
            ou = str(r["org_unit"] or "unassigned")
            g = grouped.setdefault(
                ou,
                {
                    "turns": 0,
                    "failed": 0,
                    "seats": set(),
                    "tokens": 0,
                    "turn_tokens": 0,
                    "cost": 0.0,
                    "turn_cost": 0.0,
                },
            )
            g["tokens"] += (
                int(r["input_tokens"])
                + int(r["output_tokens"])
                + int(r["cache_read_tokens"])
                + int(r["cache_creation_tokens"])
                + int(r["reasoning_tokens"])
            )
            g["cost"] += float(r["cost_usd"])
        return [
            {
                "org_unit": ou,
                "active_seats": len(g["seats"]),
                "turns": g["turns"],
                "failed_turns": g["failed"],
                "total_tokens": g["tokens"] if g["tokens"] > 0 else g["turn_tokens"],
                "estimated_cost_usd": round(g["cost"] if g["cost"] > 0.0 else g["turn_cost"], 6),
            }
            for ou, g in sorted(grouped.items(), key=lambda kv: kv[1]["turns"], reverse=True)
        ]

    def query_rollouts(
        self,
        *,
        window: str = "7d",
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        clients = self.query_fleet_clients(window=window, start=start, end=end)
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for c in clients:
            key = (c.rollout_ring, c.client_version)
            g = grouped.setdefault(
                key,
                {
                    "rollout_ring": c.rollout_ring,
                    "client_version": c.client_version,
                    "seats": 0,
                    "turns": 0,
                    "policy_drift_seats": 0,
                    "degraded_seats": 0,
                },
            )
            g["seats"] += 1
            g["turns"] += c.turns_in_window
            if c.policy_drift:
                g["policy_drift_seats"] += 1
            if "degraded" in {
                c.sandbox_posture,
                c.clio_core_posture,
                c.provenance_queue_posture,
            } or "error" in {
                c.sandbox_posture,
                c.clio_core_posture,
                c.provenance_queue_posture,
            }:
                g["degraded_seats"] += 1
        return sorted(grouped.values(), key=lambda x: (x["rollout_ring"], x["client_version"]))

    def export_daily_parquet(self, *, day_utc: str | None = None) -> dict[str, str]:
        """Export operational rollup tables to daily PyArrow Parquet files (zero content columns)."""
        day = day_utc or datetime.now(UTC).strftime("%Y-%m-%d")
        written: dict[str, str] = {}
        tables = ("turn_rollups", "llm_rollups", "capability_rollups", "failure_rollups")
        with self._lock, self._connect() as conn:
            for table in tables:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                if not rows:
                    continue
                cols: dict[str, list[Any]] = {k: [] for k in rows[0].keys()}
                for r in rows:
                    for k in cols:
                        cols[k].append(r[k])
                pa_table = pa.table(cols)
                out_dir = self._parquet_dir / table
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / f"{day}.parquet"
                pq.write_table(pa_table, out_path, compression="zstd")
                written[table] = str(out_path)
        return written


def get_hub_store() -> HubTelemetryStore:
    """Return the process-wide ``HubTelemetryStore`` singleton."""
    global _HUB_SINGLETON  # noqa: PLW0603
    with _HUB_LOCK:
        if _HUB_SINGLETON is None:
            hub_dir = paths.user_data_dir() / "hub"
            _HUB_SINGLETON = HubTelemetryStore(
                hub_dir / "org_rollups.sqlite",
                parquet_dir=hub_dir / "parquet",
            )
        return _HUB_SINGLETON
