"""Tests for workbench.reveal and the show_in_workbench native tool (Finding #13)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from clio_agent.gact import context as gact_context
from clio_agent.gact.app import build_app
from clio_agent.gact.browser import service as browser_service
from clio_agent.gact.workbench_reveal import (
    WORKBENCH_REVEAL,
    _present_show_in_workbench,
    build_show_in_workbench_tool,
    show_in_workbench,
)
from clio_agent.tools.result_errors import ToolFailure


def _bind_session(app: Any, workspace_root: Path | None = None) -> tuple[str, Any, Any]:
    if workspace_root is not None:
        ws = app.state.workspaces.create(name="workbench-test", root_path=str(workspace_root))
        ws_id = ws.id
    else:
        ws = app.state.workspaces.create(name="workbench-test")
        ws_id = ws.id
    session = app.state.sessions.create(workspace_id=ws_id, title="Workbench test")
    tok_app = gact_context._ACTIVE_APP.set(app)
    tok_sid = gact_context._ACTIVE_SESSION_ID.set(session.id)
    return session.id, tok_app, tok_sid


def _unbind_session(tok_app: Any, tok_sid: Any) -> None:
    gact_context._ACTIVE_SESSION_ID.reset(tok_sid)
    gact_context._ACTIVE_APP.reset(tok_app)


def test_show_in_workbench_browser_emits_workbench_reveal_event(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "s.json")
    events: list[Any] = []
    orig_publish = app.state.bus.publish
    app.state.bus.publish = lambda evt: (events.append(evt), orig_publish(evt))[1]

    session_id, tok_app, tok_sid = _bind_session(app)
    fake_page = SimpleNamespace(
        id="p7",
        session_id=session_id,
        closed=False,
        label="Blender Download",
        title="Download — blender.org",
        url=lambda: "https://www.blender.org/download/",
    )
    svc = browser_service.service()
    svc.pages["p7"] = fake_page  # type: ignore[assignment]
    try:
        res = show_in_workbench(kind="browser")
    finally:
        _unbind_session(tok_app, tok_sid)
        svc.pages.pop("p7", None)

    assert res["shown"] is True
    assert res["kind"] == "browser"
    assert res["target"] == "p7"
    reveal_events = [e for e in events if e.type == WORKBENCH_REVEAL]
    assert len(reveal_events) == 1
    assert reveal_events[0].session_id == session_id
    assert reveal_events[0].payload["kind"] == "browser"
    assert reveal_events[0].payload["page_id"] == "p7"


def test_show_in_workbench_workspace_file_and_folder_validate_and_emit(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    doc = ws_dir / "report.docx"
    doc.write_bytes(b"PK\x03\x04fake-docx")
    sub = ws_dir / "outputs"
    sub.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")

    app = build_app(sessions_path=tmp_path / "s.json")
    events: list[Any] = []
    orig_publish = app.state.bus.publish
    app.state.bus.publish = lambda evt: (events.append(evt), orig_publish(evt))[1]

    _session_id, tok_app, tok_sid = _bind_session(app, workspace_root=ws_dir)
    try:
        res_file = show_in_workbench(path="report.docx", line=12, find="Summary")
        res_dir = show_in_workbench(path="outputs")
        res_outside = show_in_workbench(path=str(outside))
        res_missing = show_in_workbench(path="does_not_exist.docx")
    finally:
        _unbind_session(tok_app, tok_sid)

    assert isinstance(res_outside, ToolFailure)
    assert res_outside["error"] == "workbench_outside_workspace"
    assert isinstance(res_missing, ToolFailure)
    assert res_missing["error"] == "workbench_target_not_found"
    assert res_file == {
        "shown": True,
        "kind": "workspace-file",
        "target": "report.docx",
        "label": "report.docx",
    }
    assert res_dir["kind"] == "workspace-folder"
    reveal_events = [e for e in events if e.type == WORKBENCH_REVEAL]
    assert len(reveal_events) == 2
    assert reveal_events[0].payload["kind"] == "workspace-file"
    assert reveal_events[0].payload["path"] == "report.docx"
    assert reveal_events[0].payload["line"] == 12
    assert reveal_events[0].payload["find"] == "Summary"
    assert reveal_events[1].payload["kind"] == "workspace-folder"
    assert reveal_events[1].payload["path"] == "outputs"


def test_show_in_workbench_tool_is_read_only_and_has_human_presentation() -> None:
    from clio_agent.gact.runtime.grant_resolver import is_read_only

    tool = build_show_in_workbench_tool()
    assert tool.name == "show_in_workbench"
    assert is_read_only("tool", "show_in_workbench", {}, {}) is True

    pres = _present_show_in_workbench(
        {"kind": "browser", "page_id": "p7"},
        {
            "shown": True,
            "kind": "browser",
            "target": "p7",
            "label": "Blender",
            "url": "https://www.blender.org/",
        },
        None,
    )
    assert pres["action"] == "Show in workbench"
    assert pres["subject"] == "Blender"
    assert pres["blocks"][0]["type"] == "link"
    assert pres["blocks"][0]["uri"] == "https://www.blender.org/"
