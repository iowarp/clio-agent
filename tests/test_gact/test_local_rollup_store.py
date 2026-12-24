"""Boundary contract tests for deterministic SQLite handle release in operational rollup stores."""

from __future__ import annotations

import gc
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.provenance.tiers import ProjectedMetadataEvent
from clio_agent.hub.store import HubTelemetryStore
from clio_agent.telemetry import exporter as telemetry_exporter
from clio_agent.telemetry.local_store import OperationalRollupStore


@contextmanager
def _without_cyclic_gc() -> Iterator[None]:
    """Pause cyclic GC so leaked sqlite3 connections stay open instead of being collected."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _turn_event(
    *,
    event_type: str = "turn.completed",
    session_id: str = "sess-1",
    status: str = "ok",
    error_code: str = "",
) -> ProjectedMetadataEvent:
    return ProjectedMetadataEvent(
        schema_version="1.0",
        event_id=f"evt-{session_id}",
        event_type=event_type,
        session_id=session_id,
        turn_id=f"turn-{session_id}",
        trace_id="0123456789abcdef0123456789abcdef",
        span_id="0123456789abcdef",
        parent_span_id="",
        occurred_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        status=status,
        duration_ms=12.5,
        total_tokens=42,
        cost_usd=0.001,
        error_code=error_code,
    )


def _assert_no_wal_sidecars(db_path: Path) -> None:
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()


def test_operational_rollup_store_releases_handles_after_write_and_read(tmp_path: Path) -> None:
    """Every write and read closes its sqlite3 handle immediately without waiting for GC."""
    write_dir = tmp_path / "write_only"
    write_db = write_dir / "local_rollups.sqlite"
    with _without_cyclic_gc():
        store = OperationalRollupStore(write_db)
        store.record_host_health("seat-1", "secret_store", "healthy")
        store.record_metadata_event(_turn_event(), seat_id="seat-1")
        assert write_db.exists()
        _assert_no_wal_sidecars(write_db)
        shutil.rmtree(write_dir)
    assert not write_dir.exists()

    rw_dir = tmp_path / "read_write"
    rw_db = rw_dir / "local_rollups.sqlite"
    with _without_cyclic_gc():
        store = OperationalRollupStore(rw_db)
        store.record_host_health("seat-1", "secret_store", "degraded")
        store.record_metadata_event(_turn_event(), seat_id="seat-1")
        summary = store.query_summary(window="7d")
        assert summary.total_turns == 1
        assert summary.host_posture == "degraded"
        assert len(store.query_timeseries(window="7d")) == 1
        assert store.query_models(window="7d") == []
        assert store.query_capabilities(window="7d") == []
        assert store.query_failures(window="7d") == []
        _assert_no_wal_sidecars(rw_db)
        shutil.rmtree(rw_dir)
    assert not rw_dir.exists()

    hub_dir = tmp_path / "hub_store"
    hub_db = hub_dir / "org_rollups.sqlite"
    with _without_cyclic_gc():
        hub = HubTelemetryStore(hub_db, parquet_dir=hub_dir / "parquet")
        hub.upsert_fleet_client(
            seat_id="seat-1",
            org_unit="eng",
            client_version="1.0.0",
            os_type="windows",
            host_arch="amd64",
            rollout_ring="general",
            policy_profile_id="",
            policy_version="",
        )
        assert len(hub.query_fleet_clients(window="7d")) == 1
        _assert_no_wal_sidecars(hub_db)
        shutil.rmtree(hub_dir)
    assert not hub_dir.exists()


def test_operational_rollup_store_rolls_back_and_releases_handle_on_failure(
    tmp_path: Path,
) -> None:
    """Mid-transaction and init failures roll back cleanly and still release the OS handle."""
    tx_dir = tmp_path / "tx_failure"
    tx_db = tx_dir / "local_rollups.sqlite"
    store = OperationalRollupStore(tx_db)
    store.record_metadata_event(_turn_event(session_id="sess-ok"), seat_id="seat-1")

    setup_conn = sqlite3.connect(str(tx_db))
    try:
        setup_conn.execute(
            """
            CREATE TRIGGER abort_failure_rollup
            BEFORE INSERT ON failure_rollups
            BEGIN
                SELECT RAISE(ABORT, 'injected_failure_rollup_abort');
            END;
            """
        )
        setup_conn.commit()
    finally:
        setup_conn.close()

    with _without_cyclic_gc():
        with pytest.raises(sqlite3.IntegrityError, match="injected_failure_rollup_abort"):
            store.record_metadata_event(
                _turn_event(
                    event_type="turn.failed",
                    session_id="sess-rolled-back",
                    status="failed",
                    error_code="boom",
                ),
                seat_id="seat-1",
            )
        summary = store.query_summary(window="7d")
        assert summary.total_turns == 1
        assert summary.failed_turns == 0
        assert store.query_failures(window="7d") == []
        _assert_no_wal_sidecars(tx_db)
        shutil.rmtree(tx_dir)
    assert not tx_dir.exists()

    init_dir = tmp_path / "init_failure"
    init_dir.mkdir(parents=True)
    init_db = init_dir / "local_rollups.sqlite"
    init_db.write_bytes(b"not a valid sqlite database")
    corrupt_store = OperationalRollupStore(init_db)
    with _without_cyclic_gc():
        with pytest.raises(sqlite3.DatabaseError):
            corrupt_store.record_host_health("seat-1", "secret_store", "healthy")
        init_db.unlink()
        corrupt_store.record_host_health("seat-1", "secret_store", "healthy")
        assert corrupt_store.query_summary(window="7d").host_posture == "healthy"
        _assert_no_wal_sidecars(init_db)
        shutil.rmtree(init_dir)
    assert not init_dir.exists()


def test_session_detail_closes_and_releases_local_rollups_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing the session-detail app leaves local_rollups.sqlite immediately removable."""
    monkeypatch.setattr(telemetry_exporter, "_SERVICE_SINGLETON", None)
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with _without_cyclic_gc():
        with TestClient(app) as client:
            created = client.post(
                "/v1/sessions", json={"title": "Reviewer", "mode": "plan", "approval_mode": "ask"}
            )
            assert created.status_code == 200
            sid = created.json()["id"]
            detail = client.get(f"/v1/sessions/{sid}", headers={"X-GACT-Version": "0.3"})
            assert detail.status_code == 200
            db_path = telemetry_exporter.get_telemetry_service().local_store.db_path
        assert db_path.is_relative_to(tmp_path)
        assert db_path.exists()
        _assert_no_wal_sidecars(db_path)
        shutil.rmtree(db_path.parent)
    assert not db_path.parent.exists()
