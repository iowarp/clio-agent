"""#800 — /v1/health is the ONE doctor: the RuntimeProbe engine.

Since the "one front door" unification, ``GET /v1/health`` delegates to the same
:func:`clio_agent.runtime.status.collect_runtime_status` probe engine the CLI
renders, instead of hand-rolling five rows off ``app.state``. These tests pin the
new richer rows, the 503-on-``unavailable`` contract *through the gact surface*,
and the cached-LM-handshake fold — driving the deterministic probe branches via
the ``RuntimeProbe`` injection points and swapping the engine into the route with
monkeypatch.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.providers.handshake.model import (
    AuthState,
    ConnectivityState,
    DiscoveredModel,
    HandshakeReport,
)
from clio_agent.runtime import health_wording
from clio_agent.runtime.status import (
    IntegrationState,
    IntegrationStatus,
    RuntimeProbe,
    RuntimeReport,
)

HDF5_CAPS = [
    {"name": "hdf5_list_datasets"},
    {"name": "hdf5_analyze_dataset"},
]
PARQUET_CAPS = [
    {"name": "parquet_analyze_schema"},
    {"name": "parquet_query_data"},
]


class _FakeResponse:
    def __init__(self, body: object, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code

    def json(self) -> object:
        return self._body


def _patch_engine(monkeypatch: pytest.MonkeyPatch, probe: RuntimeProbe) -> None:
    """Swap the route's probe engine for one built from injected fakes.

    The health handler calls ``collect_runtime_status(api_state=..., lm_timeout=...)``;
    this replacement funnels that into a pre-wired ``RuntimeProbe`` so a down clio-core
    daemon / unreachable dependency is deterministic in-process.
    """

    def _fake(
        *,
        api_state: Any = None,
        api_error: str | None = None,
        env: Any = None,
        lm_timeout: float = 1.0,
        include_process_census: bool = True,
    ):
        return probe.collect(
            api_state=api_state, api_error=api_error, include_process_census=include_process_census
        )

    monkeypatch.setattr("clio_agent.gact.routes.system.collect_runtime_status", _fake)


def _ready_probe(tmp_path: Path, **overrides: Any) -> RuntimeProbe:
    """A fully-ready probe (clio-core installed + listening, models loaded, tools mounted)."""

    kwargs: dict[str, Any] = {
        "env": {"CLIO_DATA_DIR": str(tmp_path), "CLIO_ARC_STORE": "cte"},
        "http_get": lambda *a, **k: _FakeResponse({"data": [{"id": "granite"}]}),
        "gateway_lister": lambda: HDF5_CAPS + PARQUET_CAPS,
        "module_checker": lambda name: name in {"h5py", "pyarrow.parquet", "iowarp_core"},
        "port_checker": lambda port: True,
        "clio_runtime_dir": tmp_path / "clio-home",
    }
    kwargs.update(overrides)
    return RuntimeProbe(**kwargs)


def _health(app: Any, monkeypatch: pytest.MonkeyPatch, probe: RuntimeProbe):
    # A user-selected provider: an unselected one is reported ``unconfigured`` instead
    # of probed (see test_health_does_not_treat_an_unselected_provider_as_an_outage).
    monkeypatch.setenv("CLIO_LM_PROVIDER", "lm_studio")
    _patch_engine(monkeypatch, probe)
    return TestClient(app).get("/v1/health")


def _rows(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["name"]: r for r in body["integrations"]}


def test_health_probes_the_runtime_provider_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runtime Codex selection replaces the boot LM Studio doctor inputs."""

    observed: dict[str, str] = {}

    def _capture(**kwargs: Any) -> RuntimeReport:
        observed.update(kwargs["env"])
        return RuntimeReport(
            integrations=[
                IntegrationStatus(
                    name="api",
                    state=IntegrationState.READY,
                    summary="ready",
                )
            ]
        )

    monkeypatch.setattr("clio_agent.gact.routes.system.collect_runtime_status", _capture)
    app = build_app(sessions_path=tmp_path / "s.json")
    app.state.lm_config = {
        "provider": "codex",
        "api_base": "codex://direct",
        "model": "gpt-5.6-luna",
    }

    response = TestClient(app).get("/v1/health")

    assert response.status_code == 200
    assert observed["CLIO_LM_PROVIDER"] == "codex"
    assert observed["CLIO_LM_API_BASE"] == "codex://direct"
    assert observed["CLIO_LM_MODEL"] == "gpt-5.6-luna"


def test_health_probes_the_persisted_provider_bound_to_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider loaded at boot must not fall back to the LM Studio probe."""

    observed: dict[str, str] = {}

    def _capture(**kwargs: Any) -> RuntimeReport:
        observed.update(kwargs["env"])
        return RuntimeReport(
            integrations=[
                IntegrationStatus(
                    name="api",
                    state=IntegrationState.READY,
                    summary="ready",
                )
            ]
        )

    monkeypatch.setattr("clio_agent.gact.routes.system.collect_runtime_status", _capture)
    agent = SimpleNamespace(
        _provider_config=SimpleNamespace(
            provider="codex",
            api_base="codex://direct",
            model="gpt-5.6-sol",
            codex_transport="websocket",
        )
    )
    app = build_app(sessions_path=tmp_path / "s.json", agent=agent)

    response = TestClient(app).get("/v1/health")

    assert response.status_code == 200
    assert app.state.lm_config is None
    assert observed["CLIO_LM_PROVIDER"] == "codex"
    assert observed["CLIO_LM_API_BASE"] == "codex://direct"
    assert observed["CLIO_LM_MODEL"] == "gpt-5.6-sol"


def test_health_does_not_treat_an_unselected_provider_as_an_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any fresh server (desktop or a headless remote host) selects its provider later."""

    monkeypatch.delenv("CLIO_LM_PROVIDER", raising=False)
    monkeypatch.delenv("CLIO_DESKTOP_BOOT_HEARTBEAT", raising=False)

    def _unselected_provider(**kwargs: Any) -> RuntimeReport:
        return RuntimeReport(
            integrations=[
                IntegrationStatus(
                    name="lm_provider",
                    state=IntegrationState.UNAVAILABLE,
                    summary="LM Studio is not reachable.",
                    config_source="default:lm_studio",
                    next_action="Start LM Studio.",
                    required=True,
                ),
                IntegrationStatus(
                    name="api",
                    state=IntegrationState.READY,
                    summary="ready",
                    config_source="in-process",
                    next_action="No action required.",
                ),
            ]
        )

    monkeypatch.setattr(
        "clio_agent.gact.routes.system.collect_runtime_status",
        _unselected_provider,
    )
    app = build_app(sessions_path=tmp_path / "s.json")

    response = TestClient(app).get("/v1/health")

    assert response.status_code == 200
    lm = _rows(response.json())["lm_provider"]
    assert lm["status"] == "ready"
    assert lm["required"] is False
    assert lm["summary"] == "Choose a language model when starting a session."
    assert lm["reason"] == "lm_provider_unconfigured"


def test_health_returns_probe_engine_rows_not_hand_rolled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rich probe rows replace the old api/sessions/agent/memory/lm five."""
    resp = _health(
        build_app(sessions_path=tmp_path / "s.json"),
        monkeypatch,
        _ready_probe(tmp_path),
    )
    assert resp.status_code == 200
    body = resp.json()
    rows = _rows(body)
    # The unified doctor's rich set:
    assert {"lm_provider", "arc", "file_policy", "gateway", "api"} <= set(rows)
    # Data backends mounted on the (injected) gateway are probed too:
    assert {"hdf5", "parquet"} <= set(rows)
    # The old hand-rolled rows are gone:
    assert "sessions" not in rows
    assert "agent" not in rows
    assert "memory" not in rows
    # clio-core is installed and its daemon listening: ARC is ready. (The overall
    # status also folds host rows such as the sandbox, which vary by machine.)
    assert rows["arc"]["status"] == "ready"
    assert body["healthy"] is True


def test_widened_rows_carry_full_doctor_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every row exposes the render_doctor_report columns (summary/source/action)."""
    resp = _health(
        build_app(sessions_path=tmp_path / "s.json"),
        monkeypatch,
        _ready_probe(tmp_path),
    )
    rows = _rows(resp.json())
    fp = rows["file_policy"]
    # Back-compat triple + additive richer fields (no probe detail lost).
    assert fp["status"] == "ready"
    # The person reads one plain sentence; the probe's own text is the technical detail.
    assert fp["summary"] == health_wording.ROWS["file_policy"].ready
    assert fp["detail"] and fp["detail"] != fp["summary"]
    assert fp["config_source"]
    assert fp["next_action"] == health_wording.NO_ACTION
    assert fp["summary_key"] == "health.file_policy.ready"
    assert fp["next_action_key"] == health_wording.NO_ACTION_KEY
    assert fp["next_action_params"] is None
    arc = rows["arc"]
    assert arc["endpoint"]  # the clio-core daemon address surfaces as endpoint


def _row(name: str, state: IntegrationState, **details: Any) -> IntegrationStatus:
    return IntegrationStatus(
        name=name,
        state=state,
        summary="engineer text",
        config_source="/etc/clio/mcp.yaml",
        next_action="Inspect the gact server logs.",
        details=details,
    )


def test_a_remedy_naming_values_carries_its_key_and_typed_params() -> None:
    """The key is stable; the values the text names travel as params, not inside the key."""
    from clio_agent.gact.routes.health_projection import integration_to_wire

    lm = integration_to_wire(
        _row(
            "lm_provider",
            IntegrationState.UNAVAILABLE,
            provider="lm_studio",
            reason="lm_endpoint_unreachable",
        )
    )
    assert lm.next_action_key == "health.next.lm_start_provider"
    assert lm.next_action_params == {"provider": "LM Studio"}
    assert lm.next_action is not None and lm.next_action.startswith("Start LM Studio,")
    assert "Inspect the gact server logs." in lm.detail

    yaml_row = integration_to_wire(_row("mcp_yaml", IntegrationState.DEGRADED))
    assert yaml_row.next_action_key == "health.next.fix_settings_file"
    assert yaml_row.next_action_params == {"path": "/etc/clio/mcp.yaml"}

    kit = integration_to_wire(
        _row(
            "mcp_launcher:clio-kit",
            IntegrationState.UNAVAILABLE,
            command="clio-kit",
            install_command="uv tool install clio-kit==2.14.0",
        )
    )
    assert kit.summary_key == "health.mcp_launcher.unavailable"
    assert kit.next_action_key == "health.next.install_clio_kit"
    assert kit.next_action_params == {"command": "uv tool install clio-kit==2.14.0"}


def test_a_remedy_missing_its_data_or_catalog_entry_keeps_the_probe_text_keyless() -> None:
    from clio_agent.gact.routes.health_projection import integration_to_wire

    # The remedy names the provider, but this probe did not record one.
    lm = integration_to_wire(
        _row("lm_provider", IntegrationState.UNAVAILABLE, reason="lm_endpoint_unreachable")
    )
    assert lm.next_action == "Inspect the gact server logs."
    assert lm.next_action_key is None and lm.next_action_params is None

    unknown = integration_to_wire(_row("brand_new_row", IntegrationState.DEGRADED))
    assert unknown.summary_key == "health.unknown.degraded"
    assert unknown.next_action_key is None


def test_down_clio_core_daemon_turns_health_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """clio-core backend + installed pkg + a crashed daemon -> arc red -> 503."""
    from clio_agent.arc.runtime_crash import crash_record_path

    clio_home = tmp_path / "clio-home"
    clio_home.mkdir()
    crash_record_path(clio_home).write_text('{"exit_code": 3221225477}', encoding="utf-8")
    probe = _ready_probe(
        tmp_path,
        env={"CLIO_ARC_STORE": "cte"},
        module_checker=lambda name: name == "iowarp_core",
        port_checker=lambda port: False,  # daemon down
        clio_runtime_dir=clio_home,
    )
    resp = _health(build_app(sessions_path=tmp_path / "s.json"), monkeypatch, probe)
    assert resp.status_code == 503
    body = resp.json()
    assert body["overall_status"] == "unavailable"
    assert body["healthy"] is False
    rows = _rows(body)
    assert rows["arc"]["status"] == "unavailable"
    assert rows["clio_core"]["status"] == "unavailable"


def test_a_cold_server_before_clio_core_starts_is_degraded_not_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found live: a fresh server answered 503 until its first agent build started
    clio-core. Not running yet (no failed attach, no crash) is DEGRADED, 200."""
    from clio_agent.arc import clio_core_attach
    from clio_agent.runtime import clio_core_health

    idle = clio_core_attach.ClioCoreAttachState(
        phase=clio_core_attach.ClioCoreAttachPhase.IDLE, reason="clio_core_not_started"
    )
    monkeypatch.setattr(clio_core_health, "attach_state_snapshot", lambda: idle)
    clio_home = tmp_path / "clio-home"
    clio_home.mkdir()
    probe = _ready_probe(
        tmp_path,
        port_checker=lambda port: False,
        clio_runtime_dir=clio_home,
    )
    resp = _health(build_app(sessions_path=tmp_path / "s.json"), monkeypatch, probe)
    down = [
        (r["name"], r.get("summary", "")[:140])
        for r in resp.json()["integrations"]
        if r["status"] == "unavailable"
    ]
    assert resp.status_code == 200, down
    rows = _rows(resp.json())
    assert rows["arc"]["status"] == rows["clio_core"]["status"] == "degraded"


def test_unreachable_lm_dependency_turns_health_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A required dependency going UNAVAILABLE reds the surface (503)."""

    def _refused(*a: Any, **k: Any):
        raise requests.ConnectionError("connection refused")

    probe = _ready_probe(tmp_path, http_get=_refused)
    resp = _health(build_app(sessions_path=tmp_path / "s.json"), monkeypatch, probe)
    assert resp.status_code == 503
    body = resp.json()
    assert body["overall_status"] == "unavailable"
    assert _rows(body)["lm_provider"]["status"] == "unavailable"


def test_degraded_dependency_is_200_not_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No loaded models -> lm degraded, but nothing unavailable -> 200 degraded."""
    probe = _ready_probe(tmp_path, http_get=lambda *a, **k: _FakeResponse({"data": []}))
    resp = _health(build_app(sessions_path=tmp_path / "s.json"), monkeypatch, probe)
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall_status"] == "degraded"
    assert body["healthy"] is True
    assert _rows(body)["lm_provider"]["status"] == "degraded"


def test_lm_row_carries_cached_handshake_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached handshake folds into the lm_provider row (never runs one)."""
    app = build_app(sessions_path=tmp_path / "s.json")
    app.state.lm_handshake_report = HandshakeReport(
        provider_id="lm_studio",
        provider_kind="lm_studio",
        connectivity=ConnectivityState.OK,
        auth=AuthState.NOT_REQUIRED,
        models=(DiscoveredModel(id="qwen"), DiscoveredModel(id="granite")),
    )
    resp = _health(app, monkeypatch, _ready_probe(tmp_path))
    assert resp.status_code == 200
    lm = _rows(resp.json())["lm_provider"]
    assert lm["detail"] == "2 model(s) discovered"
    assert lm["config_source"] == "handshake"


def test_no_cached_handshake_leaves_probe_lm_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absent a cached handshake the env-probe lm row is used unchanged."""
    app = build_app(sessions_path=tmp_path / "s.json")
    # Ensure no cached report is present.
    if hasattr(app.state, "lm_handshake_report"):
        app.state.lm_handshake_report = None
    resp = _health(app, monkeypatch, _ready_probe(tmp_path))
    lm = _rows(resp.json())["lm_provider"]
    # The env probe's config_source, not the handshake's.
    assert lm["config_source"] != "handshake"
    assert lm["status"] == "ready"


def test_stale_ready_handshake_does_not_mask_live_down_lm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a cached handshake is a CACHE from an earlier successful bind — it must
    never flip a live-UNAVAILABLE lm_provider probe back to healthy. A stale READY handshake
    over a now-down provider keeps the live-down state (and the 503), instead of masking it."""

    def _refused(*a: Any, **k: Any):
        raise requests.ConnectionError("connection refused")

    app = build_app(sessions_path=tmp_path / "s.json")
    # An earlier successful bind cached a healthy handshake...
    app.state.lm_handshake_report = HandshakeReport(
        provider_id="lm_studio",
        provider_kind="lm_studio",
        connectivity=ConnectivityState.OK,
        auth=AuthState.NOT_REQUIRED,
        models=(DiscoveredModel(id="qwen"),),
    )
    # ...but the live probe now finds the provider unreachable.
    resp = _health(app, monkeypatch, _ready_probe(tmp_path, http_get=_refused))
    assert resp.status_code == 503  # NOT masked back to 200 by the stale handshake
    body = resp.json()
    assert body["overall_status"] == "unavailable"
    assert _rows(body)["lm_provider"]["status"] == "unavailable"


def test_handshake_enrichment_failure_is_logged_not_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Regression: if the cached handshake's to_integration_status() raises, the fold must LOG
    (non-silent) and fall back to the un-enriched probe lm_provider row — not vanish."""
    import logging

    class _BoomHandshake:
        def to_integration_status(self) -> Any:
            raise RuntimeError("handshake render exploded")

    app = build_app(sessions_path=tmp_path / "s.json")
    app.state.lm_handshake_report = _BoomHandshake()
    with caplog.at_level(logging.WARNING, logger="clio_agent.gact.routes.system"):
        resp = _health(app, monkeypatch, _ready_probe(tmp_path))
    assert resp.status_code == 200
    # The un-enriched env-probe row is served (config_source is not the handshake's).
    assert _rows(resp.json())["lm_provider"]["config_source"] != "handshake"
    # ...and the failure reached the logs rather than being swallowed.
    assert any("handshake enrichment failed" in r.message for r in caplog.records)


def test_probe_engine_failure_is_structured_not_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe-engine crash surfaces a structured degraded row (no bare 200)."""

    def _boom(**kwargs: Any):
        raise RuntimeError("probe engine exploded")

    monkeypatch.setattr("clio_agent.gact.routes.system.collect_runtime_status", _boom)
    resp = TestClient(build_app(sessions_path=tmp_path / "s.json")).get("/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["overall_status"] == "degraded"
    rows = _rows(body)
    assert rows["doctor"]["status"] == "degraded"
    assert "probe engine exploded" in rows["doctor"]["detail"]
    assert rows["doctor"]["summary"] == "CLIO couldn't check its services."


# Guard against accidentally re-introducing a blocking handshake in the polled
# health path: patch run_handshake to explode and assert /v1/health never calls it.
def test_health_never_runs_a_handshake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    called: dict[str, bool] = {"ran": False}

    def _forbidden(*a: Any, **k: Any):
        called["ran"] = True
        raise AssertionError("health must not run a live handshake")

    # run_handshake is imported lazily inside the providers route; patch the source.
    monkeypatch.setattr("clio_agent.providers.handshake.run_handshake", _forbidden, raising=False)
    resp = _health(
        build_app(sessions_path=tmp_path / "s.json"), monkeypatch, _ready_probe(tmp_path)
    )
    assert resp.status_code == 200
    assert called["ran"] is False
