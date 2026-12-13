"""Kept frames and typed closed-view records for ended MCP Apps and service-backed files."""

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.mcp_app_cleanup import APP_CLOSED_EVENT
from clio_agent.gact.mcp_app_closed_views import (
    erase_session_app_frames,
    save_view_frame,
)
from clio_agent.gact.mcp_apps import MCPAppRecord, _registry
from clio_agent.gact.relay_run_view_evidence import RelayRunViews, RunViewEntry


def _png(width: int, height: int, fill: tuple[int, int, int]) -> bytes:
    """Build a minimal valid RGB PNG with distinct bytes per ``fill``."""

    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return (
            struct.pack(">I", len(payload))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(fill) * width
    idat = zlib.compress(row * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _app(tmp_path: Path) -> Any:
    return build_app(sessions_path=tmp_path / "sessions.json", agent=cast(Any, SimpleNamespace()))


def _attach_run_view(app: Any, rec: MCPAppRecord, *, operation: str, site: str) -> None:
    rv = getattr(app.state, "relay_run_views", None)
    if rv is None:
        rv = RelayRunViews()
        app.state.relay_run_views = rv
    rv._entries[(operation, "ionic-live")] = RunViewEntry(
        session_id=rec.session_id,
        handle=f"task_{operation}",
        relay_server="relay",
        operation_id=operation,
        output_name="ionic-live",
        kind="paraview",
        site=site,
        app_instance_id=rec.app_instance_id,
        descriptor={"path": "/scratch/ares/cu100/ionic-live.pvd"},
    )


def _register_paraview(app: Any, sid: str) -> MCPAppRecord:
    return _registry(app).register(
        session_id=sid,
        source_namespace="paraview",
        tool_name="paraview_open_view",
        resource_uri="ui://paraview/view",
        tool_input={"path": "/scratch/ares/cu100/ionic-live.pvd"},
        tool_result={"content": [{"type": "text", "text": "opened"}]},
    )


def test_closed_view_keeps_frames_with_cap_and_capability_check(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("CLIO_MCP_APP_MAX_KEPT_FRAMES", "2")
    app = _app(tmp_path)
    client = TestClient(app, base_url="http://127.0.0.1")
    sid = client.post("/v1/sessions", json={"title": "closed-view"}).json()["id"]

    rec = _register_paraview(app, sid)
    _attach_run_view(app, rec, operation="op_cu100_01", site="ares")

    events: list[Any] = []
    orig_publish = app.state.bus.publish

    def _capture(ev: Any) -> Any:
        events.append(ev)
        return orig_publish(ev)

    app.state.bus.publish = _capture

    png1 = _png(8, 6, (10, 20, 30))
    png2 = _png(8, 6, (40, 50, 60))
    png3 = _png(8, 6, (70, 80, 90))
    for raw in (png1, png2, png2, png3):  # png2 repeated -> deduplicated; png1 evicted by cap=2
        resp = client.post(
            f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/frames",
            params={"data_ref": rec.data_ref},
            json={"image": base64.b64encode(raw).decode("ascii"), "mime_type": "image/png"},
        )
        assert resp.status_code == 200, resp.text

    # Close the view as a finished compute run (registry.remove triggers app_closed via on_close).
    _registry(app).remove(rec.app_instance_id, reason="run_ended")

    # Closed event carries the typed ClosedViewRecord.
    closed_events = [e for e in events if getattr(e, "type", None) == APP_CLOSED_EVENT]
    assert len(closed_events) == 1
    ev_cv = closed_events[0].payload["closed_view"]
    assert ev_cv["service_name"] == "paraview"
    assert ev_cv["site"] == "ares"
    assert ev_cv["run_id"] == "op_cu100_01"
    assert ev_cv["data_paths"] == ["/scratch/ares/cu100/ionic-live.pvd"]
    assert ev_cv["reason"] == "run_ended"
    assert ev_cv["reason_code"] == "mcp_app_run_ended"
    assert "allocated for certain periods of time" in ev_cv["message"]
    assert ev_cv["frames_cap"] == 2
    assert ev_cv["frames_dropped"] == 1
    assert len(ev_cv["frames"]) == 2
    assert ev_cv["last_frame"]["width"] == 8
    assert ev_cv["last_frame"]["height"] == 6

    # GET .../closed returns the same record with valid capability.
    closed_resp = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/closed",
        params={"data_ref": rec.data_ref},
    )
    assert closed_resp.status_code == 200
    cv = closed_resp.json()["closed_view"]
    assert cv["app_instance_id"] == rec.app_instance_id
    assert cv["last_frame"]["frame_id"] == ev_cv["last_frame"]["frame_id"]

    # Frame bytes stay readable after close.
    frame_resp = client.get(cv["last_frame"]["url"])
    assert frame_resp.status_code == 200
    assert frame_resp.headers["content-type"].startswith("image/png")
    assert frame_resp.content == png3

    # Closed app GET returns 404 with details.closed_view.
    dead_resp = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}",
        params={"data_ref": rec.data_ref},
    )
    assert dead_resp.status_code == 404
    err = dead_resp.json()["error"]
    assert err["error"] == "mcp_app_run_ended"
    assert err["details"]["closed_view"]["run_id"] == "op_cu100_01"

    # Capability check: wrong data_ref gets plain not_found everywhere.
    wrong_ref = "wrong_ref_token"
    for url in (
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}",
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/closed",
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/frames/{cv['last_frame']['frame_id']}",
    ):
        bad = client.get(url, params={"data_ref": wrong_ref})
        assert bad.status_code == 404
        assert bad.json()["error"]["error"] == "not_found"
        assert "closed_view" not in (bad.json()["error"].get("details") or {})

    # Session frame cleanup removes the session's frame directory.
    assert erase_session_app_frames(app, sid) == 1
    assert not (tmp_path / "mcp-app-frames" / sid).exists()


def test_cached_service_image_and_missing_reference_fallback(tmp_path: Path) -> None:
    app = _app(tmp_path)
    client = TestClient(app, base_url="http://127.0.0.1")
    sid = client.post("/v1/sessions", json={"title": "service-cache"}).json()["id"]

    rec = _register_paraview(app, sid)
    _attach_run_view(app, rec, operation="op_cu100_02", site="ares")
    img = _png(4, 4, (120, 180, 240))
    save_view_frame(
        app,
        sid,
        rec.app_instance_id,
        data=img,
        mime_type="image/png",
        source="service",
        service_path="/renders/latest.png",
        data_ref=rec.data_ref,
    )

    _registry(app).remove(rec.app_instance_id, reason="server_stopped")

    # Service-served image remains readable from CLIO's copy after disconnect.
    cached = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/service/{rec.data_ref}/renders/latest.png"
    )
    assert cached.status_code == 200
    assert cached.headers.get("x-clio-cached-frame") == "true"
    assert cached.content == img

    # Wrong capability on service route gets plain not_found.
    bad_svc = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/service/wrong_cap/renders/latest.png"
    )
    assert bad_svc.status_code == 404
    assert bad_svc.json()["error"]["error"] == "not_found"

    # Uncached service path gets 404 with details.closed_view.
    miss_svc = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/service/{rec.data_ref}/api/state"
    )
    assert miss_svc.status_code == 404
    assert miss_svc.json()["error"]["details"]["closed_view"]["service_name"] == "paraview"

    # Missing reference resolve for the ended view's path carries closed_view + readable frame URL.
    ws_id = client.get(f"/v1/sessions/{sid}").json()["workspace_id"]
    ref_resp = client.get(
        f"/v1/sessions/{sid}/references/resolve",
        params={"uri": f"artifact://{ws_id}/ionic-live.pvd"},
    )
    assert ref_resp.status_code == 404
    ref_cv = ref_resp.json()["error"]["details"]["closed_view"]
    assert ref_cv["service_name"] == "paraview"
    assert ref_cv["site"] == "ares"
    assert ref_cv["last_frame"]["url"].startswith(f"/v1/sessions/{sid}/references/closed-frames/")
    ref_frame = client.get(ref_cv["last_frame"]["url"])
    assert ref_frame.status_code == 200
    assert ref_frame.content == img


def test_closed_view_extracts_nested_data_paths_supporting_files_and_details(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    client = TestClient(app, base_url="http://127.0.0.1")
    sid = client.post("/v1/sessions", json={"title": "nested-provenance"}).json()["id"]

    # Nested viewer input (primary data + supporting geometry with label + view details).
    rec = _registry(app).register(
        session_id=sid,
        source_namespace="paraview",
        tool_name="paraview_open_view",
        resource_uri="ui://paraview/view",
        tool_input={
            "pvserver": "127.0.0.1:63738",
            "scene": "wing-pilot-2n-v3-live",
            "view": {
                "path": "/mnt/common/runs/wing-pilot-2n-v3/data.bp5",
                "reader": "ADIOS2VTXReader",
                "color_by": "ux",
                "geometry": [
                    {
                        "label": "Wing STL",
                        "path": "/mnt/common/runs/wing-pilot-2n-v3/wing_solver_m.stl",
                    }
                ],
            },
        },
        tool_result={"content": [{"type": "text", "text": "opened"}]},
    )
    _registry(app).remove(rec.app_instance_id, reason="server_stopped")

    closed = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec.app_instance_id}/closed",
        params={"data_ref": rec.data_ref},
    )
    assert closed.status_code == 200
    cv = closed.json()["closed_view"]
    assert cv["data_paths"] == ["/mnt/common/runs/wing-pilot-2n-v3/data.bp5"]
    assert cv["supporting_files"] == [
        {
            "path": "/mnt/common/runs/wing-pilot-2n-v3/wing_solver_m.stl",
            "label": "Wing STL",
        }
    ]
    assert cv["view_details"] == {"reader": "ADIOS2VTXReader", "color_by": "ux"}

    # Generic non-ParaView tool with nested inputs list, overlays, and ui:// URI ignored.
    rec_generic = _registry(app).register(
        session_id=sid,
        source_namespace="plotter",
        tool_name="plot_open",
        resource_uri="ui://plotter/chart",
        tool_input={
            "uri": "ui://plotter/chart",
            "spec": {
                "inputs": [{"file": "/data/exp_07/series.parquet"}],
                "overlays": [{"name": "Baseline", "file": "/data/exp_07/ref.csv"}],
                "column": "temperature",
            },
        },
        tool_result={"content": [{"type": "text", "text": "opened"}]},
    )
    _registry(app).remove(rec_generic.app_instance_id, reason="closed")
    cv_gen = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec_generic.app_instance_id}/closed",
        params={"data_ref": rec_generic.data_ref},
    ).json()["closed_view"]
    assert cv_gen["data_paths"] == ["/data/exp_07/series.parquet"]
    assert cv_gen["supporting_files"] == [{"path": "/data/exp_07/ref.csv", "label": "Baseline"}]
    assert cv_gen["view_details"] == {"column": "temperature"}

    # Mesh-only tool promotes supporting container path to data_paths when no primary path exists.
    rec_mesh = _registry(app).register(
        session_id=sid,
        source_namespace="cad",
        tool_name="cad_open",
        resource_uri="ui://cad/mesh",
        tool_input={"mesh": {"path": "/data/parts/wing.stl"}},
        tool_result={"content": [{"type": "text", "text": "opened"}]},
    )
    _registry(app).remove(rec_mesh.app_instance_id, reason="closed")
    cv_mesh = client.get(
        f"/v1/sessions/{sid}/mcp-apps/{rec_mesh.app_instance_id}/closed",
        params={"data_ref": rec_mesh.data_ref},
    ).json()["closed_view"]
    assert cv_mesh["data_paths"] == ["/data/parts/wing.stl"]
    assert cv_mesh["supporting_files"] == []
