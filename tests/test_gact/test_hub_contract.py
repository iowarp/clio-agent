"""Boundary contract tests for Hub OTLP bearer auth, token stripping, and Vault posture."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

from clio_schemas.vault import Bearer, Credential, SignedInOrigin, Upkeep
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.hub.ingest import ingest_otlp_metrics
from clio_agent.hub.routes import register_hub_routes
from clio_agent.hub.store import HubTelemetryStore
from clio_agent.telemetry.config import load_telemetry_config, resolve_seat_id
from clio_agent.vault import get_vault, reset_vault


def _make_jwt(payload: dict[str, str]) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256","typ":"JWT"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig-placeholder"


def test_hub_otlp_ingest_and_policy_enforce_bearer_auth(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLIO_HUB_ENABLED", "true")
    monkeypatch.setenv("CLIO_HUB_INGEST_TOKEN", "ingest-secret-token-xyz")
    monkeypatch.setenv("CLIO_HUB_ENROLLMENT_TOKEN", "enroll-secret-token-xyz")
    monkeypatch.setenv("CLIO_SECRET_STORE", "memory")
    reset_vault()

    app = FastAPI()
    register_hub_routes(app)
    client = TestClient(app)

    assert client.post("/v1/otel/v1/traces", json={"resourceSpans": []}).status_code == 401
    assert (
        client.post(
            "/v1/otel/v1/traces",
            json={"resourceSpans": []},
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )
    ok_resp = client.post(
        "/v1/otel/v1/traces",
        json={"resourceSpans": []},
        headers={"Authorization": "Bearer ingest-secret-token-xyz"},
    )
    assert ok_resp.status_code == 200

    assert client.get("/v1/org/policy").status_code == 401
    policy_resp = client.get(
        "/v1/org/policy",
        headers={"Authorization": "Bearer enroll-secret-token-xyz"},
    )
    assert policy_resp.status_code == 200
    reset_vault()


def test_hub_ingest_strips_secret_attrs_and_records_secret_store_posture(tmp_path: Path) -> None:
    store = HubTelemetryStore(db_path=tmp_path / "hub.sqlite3", parquet_dir=tmp_path / "parquet")
    payload = {
        "resourceMetrics": [
            {
                "resource": {
                    "attributes": [
                        {"key": "clio.seat.id", "value": {"stringValue": "seat_test_01"}},
                        {"key": "authorization", "value": {"stringValue": "Bearer leaked"}},
                        {"key": "access_token", "value": {"stringValue": "ghp_leaked_token"}},
                    ]
                },
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": "clio.runtime.health",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "attributes": [
                                                {
                                                    "key": "clio.subsystem",
                                                    "value": {"stringValue": "secret_store"},
                                                },
                                                {
                                                    "key": "clio.posture",
                                                    "value": {"stringValue": "error"},
                                                },
                                            ],
                                            "asInt": "1",
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                ],
            }
        ]
    }
    res = ingest_otlp_metrics(store, payload)
    assert res["stripped_forbidden_attributes"] == 2
    summary = store.query_summary(window="7d")
    assert summary.host_posture == "error"
    assert summary.degraded_hosts == 1


def test_telemetry_config_reads_bearer_and_verified_oidc_sub_from_vault(
    tmp_path: Path,
    monkeypatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(home))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    monkeypatch.setenv("CLIO_TELEMETRY_IDENTITY_MODE", "attributed")
    monkeypatch.setenv("CLIO_TELEMETRY_SUBJECT_ID", "spoofed-config-user")
    monkeypatch.delenv("CLIO_TELEMETRY_AUTH_TOKEN", raising=False)
    reset_vault()

    vault = get_vault()
    vault.set_secret("telemetry/otlp_bearer_token", "otlp-secret-from-store")
    jwt_val = _make_jwt({"iss": "https://auth.globus.org", "sub": "user-uuid-42"})
    vault.put(
        Credential(
            id="ndp/default",
            provider="ndp",
            kind="oauth",
            account="default",
            secret=Bearer(token="ndp-access-token", extra={"id_token": jwt_val}),
            upkeep=Upkeep.NOTHING,
            origin=SignedInOrigin(),
            updated_at=datetime.now(UTC),
        )
    )
    reset_vault()

    cfg = load_telemetry_config()
    assert cfg.auth_token == "otlp-secret-from-store"
    seat_id = resolve_seat_id(cfg.identity_mode, org_unit=cfg.org_unit, subject_id=cfg.subject_id)
    assert seat_id.startswith("oidc_")
    assert "spoofed-config-user" not in seat_id
    assert jwt_val not in seat_id
    reset_vault()


def test_console_otlp_middleware_records_stats_and_avoids_base_http_wrapper(
    tmp_path: Path,
) -> None:
    import traceback  # noqa: PLC0415

    from clio_dashboard.console_api import register_console_api  # noqa: PLC0415

    app = FastAPI()
    stats = register_console_api(
        app,
        storage_dir=str(tmp_path),
        ingest_token="console-secret",
    )

    @app.post("/v1/otel/v1/traces")
    async def _otlp_traces() -> dict[str, int]:
        return {"accepted_spans": 7, "stripped_forbidden_attributes": 2}

    @app.get("/v1/probe-traceback")
    async def _probe_traceback_route() -> dict[str, str]:
        raise RuntimeError("sentinel-route-failure")

    client = TestClient(app, raise_server_exceptions=True)

    assert client.post("/v1/otel/v1/traces", json={}).status_code == 401
    assert stats.rejected_auth_requests == 1

    ok = client.post(
        "/v1/otel/v1/traces",
        json={},
        headers={"Authorization": "Bearer console-secret", "X-CLIO-Collector": "edge-1"},
    )
    assert ok.status_code == 200
    assert stats.total_batches == 1
    assert stats.total_spans == 7
    assert stats.stripped_forbidden_attributes == 2

    try:
        client.get("/v1/probe-traceback")
        raise AssertionError("expected RuntimeError")
    except RuntimeError:
        tb_text = traceback.format_exc().replace("\\", "/")
        assert "_probe_traceback_route" in tb_text
        assert "starlette/middleware/base.py" not in tb_text
