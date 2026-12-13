"""Focused tests for Finding 41: origin attribution & linking of shared traces."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from clio_agent.gact import trace_attribution
from clio_agent.gact.artifacts import ingest_edges
from clio_agent.gact.provenance.child_projection import project_child_execution
from clio_agent.gact.runtime import globals as gact_globals
from clio_agent.gact.runtime import grants
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend
from clio_agent.runtime.net_chokepoint import EgressRecord


def _app_with_workspace(tmp_path: Path) -> tuple[FastAPI, str, Path]:
    app = FastAPI()
    ws_root = tmp_path / "wing"
    ws_root.mkdir(parents=True, exist_ok=True)
    wid = "ws_986d0cfd3fd8"
    ws = SimpleNamespace(id=wid, root_path=str(ws_root))
    app.state.workspaces = SimpleNamespace(
        list=lambda: [ws],
        get=lambda key: ws if key == wid else None,
    )
    sessions_map: dict[str, Any] = {}
    app.state.sessions = SimpleNamespace(
        get=lambda sid: sessions_map.get(sid),
        ids=lambda _q=None: [],
        _map=sessions_map,
    )
    return app, wid, ws_root


def test_file_backend_never_writes_empty_session_file(tmp_path: Path) -> None:
    backend = FileSemanticTraceBackend(tmp_path)
    try:
        ev_system = SemanticEvent(
            event_type="context.mode", session_id="", workspace_id="", trace_id="tr_boot"
        )
        ev_ws = SemanticEvent(
            event_type="boundary.granted",
            session_id="",
            workspace_id="ws_986d0cfd3fd8",
            trace_id="tr_ws",
        )
        backend.emit(ev_system)
        backend.emit(ev_ws)
        backend.flush()
    finally:
        backend.close()

    assert not (tmp_path / ".semantic.jsonl").exists()
    assert (tmp_path / "system.semantic.jsonl").is_file()
    assert (tmp_path / "ws_986d0cfd3fd8.semantic.jsonl").is_file()


def test_record_egress_attributes_to_workspace_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, wid, ws_root = _app_with_workspace(tmp_path)
    captured: list[dict[str, Any]] = []

    def _capture(app_, sid, event_type, **kw):
        captured.append({"sid": sid, "event_type": event_type, **kw})
        return {}

    monkeypatch.setattr(gact_globals, "_emit_semantic_event", _capture)

    rec = EgressRecord(
        child_id="child_24e12bc1d70c",
        host="frps.jcernuda.com",
        port=443,
        resolved_ip="1.2.3.4",
        transport="connect",
        mechanism="proxy-enforced-external",
        workspace_root=str(ws_root),
        at="2026-12-13T13:01:00+00:00",
    )
    ingest_edges.record_egress(app, rec)

    assert len(captured) == 1
    ev = captured[0]
    assert ev["event_type"] == "net.egress"
    assert ev["sid"] == wid
    assert ev["workspace_id"] == wid
    assert ev["payload"]["workspace_id"] == wid
    assert ev["subject"]["workspace_id"] == wid


def test_boundary_granted_without_active_session_uses_workspace_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, wid, ws_root = _app_with_workspace(tmp_path)
    captured: list[dict[str, Any]] = []

    def _capture(app_, sid, event_type, **kw):
        captured.append({"sid": sid, "event_type": event_type, **kw})
        return {}

    monkeypatch.setattr(gact_globals, "_emit_semantic_event", _capture)

    grants.emit_boundary_granted(
        app,
        kind=grants.KIND_ROOT,
        scope=grants.SCOPE_WORKSPACE,
        grantor="user",
        pattern=str(ws_root),
        workspace_id=wid,
    )

    assert len(captured) == 1
    assert captured[0]["sid"] == wid
    assert captured[0]["workspace_id"] == wid


def test_session_links_to_shared_child_and_provenance_recognizes_workspace_spans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, wid, _ws_root = _app_with_workspace(tmp_path)
    app.state.sessions._map["sess_wing_1"] = SimpleNamespace(
        id="sess_wing_1", workspace_id=wid, title="Wing"
    )
    app.state.sessions._map["sess_page"] = SimpleNamespace(
        id="sess_page", workspace_id="ws_default", title="Compute"
    )
    captured: list[dict[str, Any]] = []

    def _capture(app_, sid, event_type, **kw):
        captured.append({"sid": sid, "event_type": event_type, **kw})
        return {}

    monkeypatch.setattr(gact_globals, "_emit_semantic_event", _capture)

    # Linking twice for the same (session, child, namespace) emits one durable trace.linked event.
    t1 = trace_attribution.link_session_to_shared_child(
        app, "sess_wing_1", "child_24e12bc1d70c", namespace="relay"
    )
    t2 = trace_attribution.link_session_to_shared_child(
        app, "sess_wing_1", "child_24e12bc1d70c", namespace="relay"
    )
    assert t1 == wid and t2 == wid
    assert len(captured) == 1
    assert captured[0]["event_type"] == trace_attribution.TRACE_LINKED_EVENT
    assert captured[0]["sid"] == "sess_wing_1"
    assert captured[0]["payload"]["linked_trace_id"] == wid

    # Cross-workspace link (e.g. Compute page borrowing Wing's fleet) appears in linked traces.
    trace_attribution.link_session_to_workspace_trace(
        app, "sess_page", wid, namespace="relay", reason="borrowed_page_fleet"
    )
    page_links = trace_attribution.linked_trace_ids_for_session(app, "sess_page")
    assert "ws_default" in page_links
    assert wid in page_links

    # Provenance child projection tags shared workspace spans cleanly without false degradation.
    projected = project_child_execution(
        app,
        "sess_wing_1",
        {
            "spans": [
                {
                    "span_id": "sp_egress",
                    "session_id": wid,
                    "event_type": "net.egress",
                    "name": "net.egress",
                }
            ],
            "degradations": [],
        },
        include_children=True,
    )
    assert projected["spans"][0]["attribution"] == trace_attribution.WORKSPACE_SHARED_ATTRIBUTION
    assert not projected["degradations"]
