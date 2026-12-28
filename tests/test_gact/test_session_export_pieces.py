"""Contract tests for the piece-backed single-file HTML session export."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
import zipfile
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.arc.batch_put import PutRecord
from clio_agent.arc.schema import Segment
from clio_agent.gact import context
from clio_agent.gact.agents.context_reader import model_context_segments
from clio_agent.gact.agents.native_presenters import native_presentation
from clio_agent.gact.events import EventBus
from clio_agent.gact.legacy_transcript_bound import bound_legacy_chunk_segments
from clio_agent.gact.routes.deps import GactDeps
from clio_agent.gact.routes.session_move import register_session_move_route
from clio_agent.gact.routes.sessions import register_sessions_routes
from clio_agent.gact.routes.workspaces import register_workspaces_routes
from clio_agent.gact.session_export_archive import include_tool_outputs
from clio_agent.gact.session_export_pieces import (
    ARCHIVE_PIECES_FORMAT,
    BLOB_STRING_MIN_CHARS,
    BlobCollector,
    decode_blobs,
    parse_pieces_from_html,
    reconstruct_export_from_html,
    viewer_loader_script,
)
from clio_agent.gact.session_export_viewer import write_archive_review
from clio_agent.gact.session_records import PageQuery
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.task_access import TaskAccessDenied
from clio_agent.gact.task_result_spill import save_task_result
from clio_agent.tools.servers.shell_spill_store import spill_directory


def test_archive_distinguishes_inline_sessions_from_missing_child_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLIO_AGENT_DATA_DIR", str(tmp_path / "data"))
    app = FastAPI()
    app.state.workspaces = {"ws": SimpleNamespace(root_path=str(tmp_path))}
    store = spill_directory(tmp_path, session_id="sess_child")
    payload = store / "search" / "results.json"
    transcript = {
        "session": {"id": "sess_root", "workspace_id": "ws"},
        "children": [{"session": {"id": "sess_child", "workspace_id": "ws"}}],
        "messages": [
            _make_message(
                "m",
                "assistant",
                "tool-output/sess_root/not-a-reference",
                extra_parts=[
                    {
                        "type": "tool_result",
                        "structured_content": {
                            "payload_file": str(payload),
                            "stdout": '{"status":"spilled","path":"tool-output/sess_root/fake"}',
                        },
                    }
                ],
            )
        ],
    }

    def export() -> tuple[list[dict[str, Any]], dict[str, bytes]]:
        manifest: dict[str, Any] = {"files": [], "omissions": []}
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            include_tool_outputs(archive, app, transcript, manifest)
            return manifest["omissions"], {key: archive.read(key) for key in archive.namelist()}

    omissions, files = export()
    assert not files
    assert [(item["session_id"], item["reason"]) for item in omissions] == [
        ("sess_child", "tool_output_store_unavailable")
    ]
    payload.parent.mkdir(parents=True)
    omissions, files = export()
    assert not files
    assert [(item["session_id"], item["reason"]) for item in omissions] == [
        ("sess_child", "tool_output_missing")
    ]
    payload.write_bytes(b'{"hits":[]}')
    assert export() == ([], {"tool-output/sess_child/search/results.json": b'{"hits":[]}'})


def test_saved_task_links_open_only_in_the_owning_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "project"
    root.mkdir()
    app = FastAPI()
    app.state.workspaces = {wid: SimpleNamespace(root_path=str(root)) for wid in ("ws", "other")}
    app.state.sessions = {"sess_root": SimpleNamespace(workspace_id="ws")}
    register_workspaces_routes(app, Mock(spec=GactDeps))
    value = {"score": 42}

    def save_link() -> Path:
        result = save_task_result(app, "sess_root", "task", value, json.dumps(value))
        presentation = native_presentation("task_output", {"handle": "task"}, result, result)
        return Path(next(b["uri"] for b in presentation["blocks"] if b.get("target") == "file"))

    with TestClient(app) as client:
        read = "/v1/workspaces/ws/files/read"
        first = save_link()
        response = client.get(
            read, params={"path": first.as_posix()}, headers={"Range": "bytes=0-524288"}
        )
        assert response.status_code == 206 and response.json() == value
        first.write_text("user edit", encoding="utf-8")
        current = save_link()
        assert current != first
        assert client.get(read, params={"path": str(current)}).json() == value
        other = "/v1/workspaces/other/files/read"
        assert client.get(other, params={"path": str(current)}).status_code == 403
        staging = first.parent.parent / ".partial-example"
        staging.write_bytes(b"pending")
        assert client.get(read, params={"path": str(staging)}).status_code == 403
        app.state.sessions.clear()
        assert client.get(read, params={"path": str(current)}).status_code == 403


def test_saved_result_follows_session_without_overwriting_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    app = FastAPI()
    app.state.bus = EventBus()
    app.state.sessions = SessionStore()
    app.state.workspaces = {}
    for wid in ("before", "after"):
        (tmp_path / wid).mkdir()
        app.state.workspaces[wid] = SimpleNamespace(root_path=str(tmp_path / wid))
    register_session_move_route(app)
    register_workspaces_routes(app, Mock(spec=GactDeps))
    sid = app.state.sessions.create(workspace_id="before").id
    result = save_task_result(app, sid, "task", "original", '"original"')
    value = {"detail": "line\n" * 500}
    report = save_task_result(app, sid, "report", value, json.dumps(value))
    sidecar = Path(report["result_file"]["text_files"]["detail"])
    sidecar.write_text("edited", encoding="utf-8")
    report = save_task_result(app, sid, "report", value, json.dumps(value))
    recorded = json.dumps(report)
    path = Path(result["result_file"]["path"])
    target = spill_directory(tmp_path / "after", session_id=sid) / path.name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"modified")
    move = f"/v1/sessions/{sid}/move"
    with TestClient(app) as client:
        refused = client.post(move, json={"workspace_id": "after"})
        assert refused.status_code == 409
        session = app.state.sessions.get(sid)
        assert session is not None and session.workspace_id == "before"
        assert path.read_bytes() == b"original" and target.read_bytes() == b"modified"
        target.unlink()
        assert client.post(move, json={"workspace_id": "after"}).status_code == 200
        assert not path.exists() and target.read_bytes() == b"original"
        params = {"path": path.as_posix()}
        assert client.get("/v1/workspaces/after/files/read", params=params).content == b"original"
        assert client.get("/v1/workspaces/before/files/read", params=params).status_code == 403

        observation = SimpleNamespace(
            id="obs",
            kind="observation",
            content={"call_id": "call", "task_read_handles": ["report"], "text": report},
        )
        history = Mock()
        history.committed_observations.return_value = {"obs"}
        token = context.set_app(app)
        try:
            shown = model_context_segments([observation], history, sid, "main")[0]
            history.committed_observations.return_value = set()
            assert model_context_segments([observation], history, sid, "main")[0].content[
                "is_error"
            ]
        finally:
            context.reset(token)
        saved = shown.content["text"]["result_file"]
        current = Path(saved["text_files"]["detail"])
        assert (
            current.parent == target.parent
            and current.read_text(encoding="utf-8") == value["detail"]
        )
        assert str(current) in saved["read_with"]
        assert json.loads(Path(saved["path"]).read_bytes()) == value
        assert json.dumps(observation.content["text"]) == recorded


def test_partial_family_move_preserves_outputs_and_retries_after_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    records: dict[str, bytes] = {}
    refused = ""
    delayed = ""
    entered, release = Event(), Event()

    def put_many(kind: str, batch: Sequence[PutRecord]) -> None:
        for item in batch:
            if delayed and item.name.endswith(delayed):
                entered.set()
                release.wait(5)
            if (
                refused
                and item.name.endswith(refused)
                and json.loads(item.data)["workspace_id"] == "b"
            ):
                raise OSError("child write refused after parent landed")
            records[item.name] = item.data

    store = SimpleNamespace(get=lambda kind, name: records.get(name), put_many=put_many)
    app = FastAPI()
    app.state.bus = EventBus()
    app.state.workspaces = {}
    for wid in ("a", "b"):
        (tmp_path / wid).mkdir()
        app.state.workspaces[wid] = SimpleNamespace(root_path=str(tmp_path / wid))
    register_session_move_route(app)
    sessions = app.state.sessions = SessionStore(store=store)
    parent = sessions.create(workspace_id="a")
    child = sessions.create(
        workspace_id="a", parent_session_id=parent.id, metadata={"side_session": True}
    )
    outputs = {
        row.id: Path(
            save_task_result(app, row.id, "task", row.id, json.dumps(row.id))["result_file"]["path"]
        )
        for row in (parent, child)
    }
    move = f"/v1/sessions/{parent.id}/move"
    with TestClient(app) as client:
        refused = f"row/{child.id}"
        with monkeypatch.context() as patch:
            patch.setattr("clio_agent.gact.session_records._WRITE_WAIT_SECONDS", 0.25)
            response = client.post(move, json={"workspace_id": "b"})
        refused = ""
        assert response.status_code == 503 and sessions.flush(5)
        reopened = app.state.sessions = SessionStore(store=store)
        assert set(reopened.index.select(PageQuery(workspace_id="a"))) == set(outputs)
        for sid, path in outputs.items():
            row = reopened.get(sid)
            assert row and row.workspace_id == "a" and "last_workspace_move" not in row.metadata
            assert path.read_bytes() == sid.encode()
        other = reopened.create(workspace_id="a")
        delayed = f"row/{parent.id}"
        with ThreadPoolExecutor(max_workers=1) as pool:
            retry = pool.submit(client.post, move, json={"workspace_id": "b"})
            try:
                assert entered.wait(5)
                # Stop persists this non-indexed edit even while a move is stalled.
                updated = reopened.update(other.id, metadata_patch={"composer_queue_paused": True})
                assert updated and updated.metadata["composer_queue_paused"]
                assert not retry.done() and not reopened.flush(0)
                assert all(path.exists() for path in outputs.values())
            finally:
                release.set()
            assert retry.result().status_code == 200
        reopened = SessionStore(store=store)
        saved = reopened.get(other.id)
        assert saved and saved.metadata["composer_queue_paused"] and saved.workspace_id == "a"
        assert set(reopened.index.select(PageQuery(workspace_id="b"))) == set(outputs)
        for sid, path in outputs.items():
            row = reopened.get(sid)
            assert row and row.workspace_id == "b" and not path.exists()
            target = spill_directory(tmp_path / "b", session_id=sid) / path.name
            assert target.read_bytes() == sid.encode()


@pytest.mark.parametrize("repair", [False, True])
def test_delete_split_family_retires_only_managed_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    app = FastAPI()
    app.state.bus = EventBus()
    app.state.workspaces = {
        wid: SimpleNamespace(root_path=str(tmp_path / wid)) for wid in ("a", "b")
    }
    sessions = app.state.sessions = SessionStore()
    register_session_move_route(app)
    register_sessions_routes(app, Mock())
    parent = sessions.create(workspace_id="a")
    original = spill_directory(tmp_path / "a", session_id=parent.id) / "result.txt"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"parent")
    url = f"/v1/sessions/{parent.id}"
    with TestClient(app) as client:
        assert client.post(url + "/move", json={"workspace_id": "b"}).status_code == 200
        # Cold snapshot: the parent row landed, the lookup row did not, and
        # both workspaces still have the staged names.
        child = sessions.create(
            workspace_id="a", parent_session_id=parent.id, metadata={"side_session": True}
        )
        current = spill_directory(tmp_path / "b", session_id=parent.id) / original.name
        original.parent.mkdir(exist_ok=True)
        original.hardlink_to(current)
        replacement = original.with_name("replacement.txt")
        replacement.write_bytes(b"same bytes")
        current.with_name(replacement.name).write_bytes(replacement.read_bytes())
        source = spill_directory(tmp_path / "a", session_id=child.id) / "result.txt"
        staged = spill_directory(tmp_path / "b", session_id=child.id) / source.name
        source.parent.mkdir()
        staged.parent.mkdir()
        source.write_bytes(b"lookup")
        staged.hardlink_to(source)
        if repair:
            assert client.post(url + "/move", json={"workspace_id": "b"}).status_code == 200
            assert not original.exists() and not source.exists()
            assert current.read_bytes() == b"parent" and staged.read_bytes() == b"lookup"
        else:
            staged.with_name("decoy").write_bytes(b"unrelated")

        app.state.turn_runner = Mock(
            settle_admission=AsyncMock(),
            drain_input_commit=AsyncMock(),
            busy=Mock(return_value=False),
        )
        app.state.task_history = Mock(tree_handles=Mock(return_value=[]))
        app.state.a2ui_catalogs = app.state.a2ui_store = Mock()
        monkeypatch.setattr("clio_agent.gact.routes.session_delete.erase_session_stores", Mock())
        assert client.delete(url).status_code == 204
        assert sessions.get(parent.id) is None and sessions.get(child.id) is None
        assert not any(path.exists() for path in (original, current, source, staged))
        assert replacement.read_bytes() == b"same bytes"
        if not repair:
            assert staged.with_name("decoy").read_bytes() == b"unrelated"


def test_export_preserves_distinct_task_reports_and_exact_line_endings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLIO_AGENT_DATA_DIR", str(tmp_path / "data"))
    app = FastAPI()
    app.state.workspaces = {"ws": SimpleNamespace(root_path=str(tmp_path))}
    app.state.sessions = {"sess_root": SimpleNamespace(workspace_id="ws")}
    prefix = "a shared report prefix longer than 24 characters"
    fields = {
        key: f"{key}\n" + "report \u2603\r\n" * 240
        for key in ("a:b", "a?b", "Summary", "summary", prefix + "1", prefix + "2")
    }

    def save(value: dict[str, str] | str) -> dict[str, Any]:
        return save_task_result(app, "sess_root", "task", value, json.dumps(value, sort_keys=True))

    report = save(fields)
    links = report["result_file"]["text_files"]
    assert links == save(dict(reversed(fields.items())))["result_file"]["text_files"]
    plain = save(fields["Summary"])
    edited = {}
    for path in (report["result_file"]["path"], links["a:b"], plain["result_file"]["path"]):
        target = Path(path)
        original = target.read_bytes()
        edited[target] = original.replace(b"report", b"edited")
        target.write_bytes(edited[target])
    report = save(fields)
    plain = save(fields["Summary"])
    assert save(fields) == report
    assert save(fields["Summary"]) == plain
    assert {path: path.read_bytes() for path in edited} == edited
    assert report["result_file"]["text_files"]["summary"] == links["summary"]
    links = report["result_file"]["text_files"]
    transcript = {
        "session": {"id": "sess_root", "workspace_id": "ws"},
        "tool_records": [{"output": report}, {"output": plain}],
    }
    manifest: dict[str, Any] = {"files": [], "omissions": []}
    with zipfile.ZipFile(io.BytesIO(), "w") as archive:
        include_tool_outputs(archive, app, transcript, manifest)
        assert not manifest["omissions"]

        def exported(path: str) -> bytes:
            return archive.read(f"tool-output/sess_root/{Path(path).name}")

        for key, text in fields.items():
            assert exported(links[key]) == text.encode()
        for row in (report, plain):
            saved = row["result_file"]
            assert len(exported(saved["path"])) == saved["bytes"]
        assert json.loads(exported(report["result_file"]["path"])) == fields
        assert exported(plain["result_file"]["path"]) == fields["Summary"].encode()


def test_refused_task_publication_leaves_only_previously_saved_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    app = FastAPI()
    app.state.workspaces = {"ws": SimpleNamespace(root_path=str(tmp_path))}
    app.state.sessions = {"sess_root": SimpleNamespace(workspace_id="ws")}
    folder = spill_directory(tmp_path, session_id="sess_root")

    @contextmanager
    def publication(allowed: bool) -> Iterator[None]:
        if not allowed:
            assert set(folder.iterdir()) == set(prior)
            raise TaskAccessDenied("Task result history changed")
        yield

    retained = {"body": "retained\n" * 500}
    save_task_result(
        app, "sess_root", "task", retained, json.dumps(retained), publication=publication(True)
    )
    prior = {file: file.read_bytes() for file in folder.iterdir()}
    assert len(prior) == 2
    discarded = {"body": "discarded\n" * 500}
    with pytest.raises(TaskAccessDenied):
        save_task_result(
            app,
            "sess_root",
            "task",
            discarded,
            json.dumps(discarded),
            publication=publication(False),
        )
    assert {file: file.read_bytes() for file in folder.parent.rglob("*") if file.is_file()} == prior


def _make_message(
    msg_id: str,
    role: str,
    text: str,
    *,
    extra_parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"id": f"{msg_id}_p0", "type": "text", "text": text}]
    if extra_parts:
        parts.extend(extra_parts)
    return {
        "id": msg_id,
        "role": role,
        "created_at": "2026-12-22T00:00:00Z",
        "parts": parts,
    }


def _make_session_row(
    sid: str,
    title: str,
    *,
    message_count: int,
    large_payload: str,
    relationship: dict[str, Any] | None = None,
    with_spawn: bool = False,
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    tool_records: list[dict[str, Any]] = []
    semantic_events: list[dict[str, Any]] = []

    for i in range(message_count):
        role = "user" if i % 2 == 0 else "assistant"
        extra_parts: list[dict[str, Any]] = []
        if i == 1:
            call_id = f"call_{sid}_large"
            sentinel_dict = {
                "__clio_blob__": "x",
                "nested_escaped": {"__clio_escaped__": {"__clio_blob__": large_payload}},
            }
            extra_parts.extend(
                [
                    {
                        "id": f"{sid}_tc_{i}",
                        "type": "tool_call",
                        "call_id": call_id,
                        "tool_name": "run_shell",
                        "input": {
                            "command": "python analyze.py",
                            "script": large_payload,
                            "sentinel": sentinel_dict,
                        },
                    },
                    {
                        "id": f"{sid}_tr_{i}",
                        "type": "tool_result",
                        "call_id": call_id,
                        "tool_name": "run_shell",
                        "content": [{"type": "text", "text": large_payload}],
                        "presentation": {
                            "action": "Run",
                            "summary": "analyze.py",
                            "blocks": [
                                {
                                    "id": "stdout",
                                    "type": "terminal",
                                    "text": large_payload,
                                    "content_ref": {
                                        "session_id": sid,
                                        "call_id": call_id,
                                        "block_id": "stdout",
                                        "cursor": 2048,
                                        "total_chars": len(large_payload),
                                    },
                                }
                            ],
                        },
                    },
                ]
            )
            tool_records.append(
                {
                    "call_id": call_id,
                    "source": "semantic_trace",
                    "tool": "run_shell",
                    "status": "completed",
                    "input": {
                        "command": "python analyze.py",
                        "script": large_payload,
                        "sentinel": sentinel_dict,
                    },
                    "output": {
                        "stdout": large_payload,
                        "sentinel": sentinel_dict,
                    },
                }
            )
            semantic_events.append(
                {
                    "event_id": f"ev_{sid}_{i}",
                    "session_id": sid,
                    "event_type": "tool.call.completed",
                    "payload": {
                        "call_id": call_id,
                        "tool": "run_shell",
                        "result": large_payload,
                    },
                }
            )
        if with_spawn and i == 3:
            spawn_call_id = f"call_{sid}_spawn"
            extra_parts.extend(
                [
                    {
                        "id": f"{sid}_spawn_tc",
                        "type": "tool_call",
                        "call_id": spawn_call_id,
                        "tool_name": "spawn_agent_task",
                        "input": {"agent": "analyst", "prompt": "Investigate branch"},
                    },
                    {
                        "id": f"{sid}_spawn_tr",
                        "type": "tool_result",
                        "call_id": spawn_call_id,
                        "tool_name": "spawn_agent_task",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"session_id": "sess_child_1", "handle": "h_1"}),
                            }
                        ],
                    },
                ]
            )
            tool_records.append(
                {
                    "call_id": spawn_call_id,
                    "source": "semantic_trace",
                    "tool": "spawn_agent_task",
                    "status": "completed",
                    "input": {"agent": "analyst", "prompt": "Investigate branch"},
                    "output": {"session_id": "sess_child_1", "handle": "h_1"},
                }
            )
        messages.append(
            _make_message(
                f"msg_{sid}_{i}",
                role,
                f"Message {i} in {sid}. Updated the station notes.",
                extra_parts=extra_parts,
            )
        )

    row: dict[str, Any] = {
        "session": {
            "id": sid,
            "title": title,
            "workspace_id": "ws_test",
        },
        "workspace": {"id": "ws_test", "name": "Test workspace"},
        "messages": messages,
        "context_files": [{"path": "/ws/data.csv"}],
        "semantic_events": semantic_events,
        "tool_records": tool_records,
        "loaded_skills": [
            {
                "event_id": f"skill_{sid}_0",
                "skill_id": "hdf5-analysis",
                "content": f"# Skill body for {sid}\n" + ("S" * (BLOB_STRING_MIN_CHARS + 512)),
            }
        ],
        "interactions": [],
        "recording": {"source": "durable_trace", "issues": []},
    }
    if relationship is not None:
        row["relationship"] = relationship
    return row


def test_compacted_tool_lists_recover_offline_and_report_missing_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    app = FastAPI()
    app.state.workspaces = {"ws_test": SimpleNamespace(root_path=str(tmp_path))}
    sid = "sess_study"
    counts = [92, 59, 29, 28]
    row = _make_session_row(sid, "Study", message_count=4, large_payload="inline")
    originals = [
        [{"name": "read", "index": i, "detail": "x" * 2500} for i in range(n)] for n in counts
    ]
    segments = []
    for i, (message, calls) in enumerate(zip(row["messages"], originals, strict=True)):
        message["metadata"] = {"tools_called": calls}
        segments.append(
            Segment(
                scope="_events/m",
                kind="observation",
                session_id=sid,
                step=i,
                logical_time=i,
                order=float(i),
                content={"message_id": message["id"], "message": message},
            )
        )
    compacted, _, _ = bound_legacy_chunk_segments(segments, session_id=sid)
    row["messages"] = [segment.content["message"] for segment in compacted]
    metadata = [message["metadata"] for message in row["messages"]]
    paths = [Path(item["tools_called_spill_path"]) for item in metadata]
    transcript = {"version": "1", "mode": "transcript", "children": [], **row}

    def export() -> tuple[dict[str, Any], bytes]:
        manifest: dict[str, Any] = {
            "session_id": sid,
            "files": [],
            "omissions": [],
            "delivery": "single_html",
            "artifacts": [],
            "skill_files": [],
            "workspace_folders": [],
            "mode": "transcript",
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            include_tool_outputs(archive, app, transcript, manifest)
            write_archive_review(
                archive,
                transcript,
                manifest,
                {"javascript": "void 0;", "stylesheet": "", "snapshot": {}},
            )
        return manifest, buf.getvalue()

    manifest, data = export()
    assert not manifest["omissions"]
    assert len(manifest["tool_output_files"]) == 4
    for path in paths:
        path.unlink()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        offline = reconstruct_export_from_html(archive.read("index.html").decode())
        for path, calls in zip(paths, originals, strict=True):
            raw = archive.read(f"tool-output/{sid}/legacy-spill/{path.name}")
            assert raw == offline["spilled_outputs"][str(path)]
            assert json.loads(raw) == calls

    # A surviving sentinel can locate the list without the metadata pointer.
    del metadata[0]["tools_called_spill_path"]
    omissions = export()[0]["omissions"]
    assert {item["path"] for item in omissions if item["reason"] == "tool_output_missing"} == {
        str(path) for path in paths
    }
    paths[0].parent.rmdir()
    metadata[0]["tools_called"] = [{"name": "_omitted"}]
    metadata[0]["tools_called_truncated"] = True
    metadata[2]["tools_called_spill_path"] = str(tmp_path / "unmanaged.json")
    omissions = export()[0]["omissions"]
    assert {item["reason"] for item in omissions} == {
        "tools_called_spill_path_missing",
        "tool_output_outside_session_store",
        "tool_output_store_unavailable",
    }


def test_blob_collector_is_strict_bijection() -> None:
    """BlobCollector deduplicates >= 16 KiB strings and preserves literal sentinel keys."""
    collector = BlobCollector()
    big = "A" * (BLOB_STRING_MIN_CHARS + 4096)
    original = {
        "plain": "short",
        "big_1": big,
        "big_2": big,
        "literal_blob": {"__clio_blob__": "x"},
        "literal_escaped": {"__clio_escaped__": {"__clio_blob__": big, "k": 1}},
        "list": [{"__clio_blob__": "y", "kind": "utf8", "chars": 1}, big],
    }
    encoded = collector.encode(original)
    pieces = parse_pieces_from_html("".join(collector.drain_pieces()))
    assert len(pieces) == 1
    assert encoded["big_1"]["__clio_blob__"] == encoded["big_2"]["__clio_blob__"]
    assert decode_blobs(encoded, pieces) == original


def test_piece_backed_export_round_trip_and_bounded_fallback() -> None:
    """Interactive export emits bounded static DOM, single CSP hash, and 100% lossless pieces."""
    large_text = "row_value_0123456789\n" * 1200  # ~25 KB > BLOB_STRING_MIN_CHARS
    root = _make_session_row(
        "sess_root",
        "Multi-session study",
        message_count=26,
        large_payload=large_text,
        with_spawn=True,
    )
    children = [
        _make_session_row(
            f"sess_child_{idx}",
            f"Child run {idx}",
            message_count=6,
            large_payload=large_text,
            relationship={"parent_session_id": "sess_root", "depth": 1, "index": idx},
        )
        for idx in range(1, 4)
    ]
    science_log: dict[str, Any] = {
        "in_study": True,
        "study": "e_000001",
        "entries": [
            {
                "id": "e_000001",
                "type": "question",
                "status": "open",
                "fields": {"statement": "Does the piece archive remain 100% lossless?"},
                "links": [],
            },
            {
                "id": "e_000002",
                "type": "conclusion",
                "status": "active",
                "fields": {
                    "answer": "Yes, every byte round-trips identically.",
                    "claims": [],
                    "unvalidated": [],
                },
                "links": [{"relation": "question", "to": "e_000001"}],
            },
        ],
        "stops": [],
    }
    transcript: dict[str, Any] = {
        "version": "1",
        "export_schema": "clio.session-export.v2",
        "mode": "transcript",
        "exported_at": "2026-12-22T03:00:00+00:00",
        "transforms": [],
        **root,
        "children": children,
        "science_log": science_log,
    }

    spilled_utf8_bytes = ("spilled line\n" * 2000).encode("utf-8")
    spilled_bin_bytes = bytes(range(256)) * 64  # non-UTF-8 binary payload
    manifest: dict[str, Any] = {
        "schema": "clio.session-export.manifest.v1",
        "mode": "transcript",
        "delivery": "single_html",
        "session_id": "sess_root",
        "files": [],
        "artifacts": [],
        "skill_files": [],
        "workspace_folders": [],
        "omissions": [],
        "tool_output_files": [
            {
                "archive_path": "tool-output/sess_root/out.txt",
                "source_path": "/ws/.clio/spill/sess_root/out.txt",
                "bytes": len(spilled_utf8_bytes),
                "session_id": "sess_root",
            },
            {
                "archive_path": "tool-output/sess_root/raw.bin",
                "source_path": "/ws/.clio/spill/sess_root/raw.bin",
                "bytes": len(spilled_bin_bytes),
                "session_id": "sess_root",
            },
        ],
    }

    large_resp_json = {
        "total": 400,
        "rows": [{"idx": i, "text": "x" * 200} for i in range(400)],
    }
    large_resp_bytes = b"\x89PNG\r\n\x1a\n" + (b"\xab\xcd" * 3000)
    large_table = {"columns": ["a", "b"], "rows": [[i, "v" * 200] for i in range(400)]}
    visual_review: dict[str, Any] = {
        "javascript": "console.log('clio archive viewer ready');",
        "stylesheet": "body { color: #111; }",
        "snapshot": {
            "responses": {
                "GET /v1/artifacts/art_1/bytes": {
                    "status": 200,
                    "bytes": base64.b64encode(large_resp_bytes).decode("ascii"),
                },
                "GET /v1/sessions/sess_root/tasks/query": {
                    "status": 200,
                    "json": large_resp_json,
                },
            },
            "sessions": {},
            "tables": {"tbl_big": large_table},
            "failures": [],
        },
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("tool-output/sess_root/out.txt", spilled_utf8_bytes)
        archive.writestr("tool-output/sess_root/raw.bin", spilled_bin_bytes)
        write_archive_review(archive, transcript, manifest, visual_review)

    with zipfile.ZipFile(buf, "r") as archive:
        index_html = archive.read("index.html").decode("utf-8")

    # 1. No monolithic window.CLIO_EXPORT_DATA script.
    assert "window.CLIO_EXPORT_DATA" not in index_html

    # 2. CSP hashes ONLY the single executable loader script (inert pieces are not hashed).
    csp_match = re.search(
        r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', index_html
    )
    assert csp_match is not None
    csp = html.unescape(csp_match.group(1))
    script_hashes = re.findall(r"'sha256-([^']+)'", csp)
    expected_loader_hash = base64.b64encode(
        hashlib.sha256(viewer_loader_script().encode("utf-8")).digest()
    ).decode("ascii")
    assert script_hashes == [expected_loader_hash]

    # 3. Static #archive-document is bounded: root prose present, no child articles or tool JSON.
    doc_section = index_html.split('<div id="archive-document">', 1)[1].split(
        '</div><div id="root"', 1
    )[0]
    assert "Message 0 in sess_root. Updated the station notes." in doc_section
    assert "Message 25 in sess_root." not in doc_section
    assert "Message 0 in sess_child_1." not in doc_section
    assert "Child sessions (3)" in doc_section
    assert "<pre>" not in doc_section
    assert "Does the piece archive remain 100% lossless?" in doc_section

    # 4. All pieces parse cleanly and index conforms to clio.archive-pieces.v1.
    pieces = parse_pieces_from_html(index_html)
    assert pieces["viewer-js"].decode("utf-8") == visual_review["javascript"]

    reconstructed = reconstruct_export_from_html(index_html)
    index = reconstructed["index"]
    assert index["format"] == ARCHIVE_PIECES_FORMAT
    assert index["in_study"] is True
    assert index["science_log_piece"] == "science-log"
    assert index["totals"]["sessions"] == 4
    assert len(index["sessions"]) == 4
    assert "tool_output_text" not in index["snapshot"]

    # Spawn tool index populated for root session with output retained.
    assert len(index["spawn_tools"]["sess_root"]) == 1
    assert index["spawn_tools"]["sess_root"][0]["output"] == {
        "session_id": "sess_child_1",
        "handle": "h_1",
    }

    # Deferred tool body pieces exist and hydrated presentation strips content_ref.
    root_tool_piece = index["tool_body_pieces"]["sess_root"]["call_sess_root_large"]
    assert root_tool_piece.startswith("tools-0-")
    root_tool_bucket = decode_blobs(json.loads(pieces[root_tool_piece].decode("utf-8")), pieces)
    hydrated_tool = root_tool_bucket["call_sess_root_large"]
    stdout_block = hydrated_tool["presentation"]["blocks"][0]
    assert stdout_block["text"] == large_text
    assert "content_ref" not in stdout_block

    # Large snapshot responses and tables were offloaded to pieces.
    art_entry = index["snapshot"]["responses"]["GET /v1/artifacts/art_1/bytes"]
    assert "bytes" not in art_entry
    assert pieces[art_entry["piece_bytes"]] == large_resp_bytes

    json_entry = index["snapshot"]["responses"]["GET /v1/sessions/sess_root/tasks/query"]
    assert "json" not in json_entry
    assert json_entry["total"] == 400
    assert (
        decode_blobs(json.loads(pieces[json_entry["piece_json"]].decode("utf-8")), pieces)
        == large_resp_json
    )

    table_entry = index["snapshot"]["tables"]["tbl_big"]
    assert (
        decode_blobs(json.loads(pieces[table_entry["piece_json"]].decode("utf-8")), pieces)
        == large_table
    )

    # 5. 100% lossless round-trip of transcript and spilled tool outputs.
    assert reconstructed["transcript"] == transcript
    assert reconstructed["spilled_outputs"] == {
        "/ws/.clio/spill/sess_root/out.txt": spilled_utf8_bytes,
        "/ws/.clio/spill/sess_root/raw.bin": spilled_bin_bytes,
    }
    assert index["embedded_tool_outputs"]["tool-output/sess_root/out.txt"] == {
        "encoding": "spilled_ref",
        "key": "/ws/.clio/spill/sess_root/out.txt",
    }
    bin_embedded = index["embedded_tool_outputs"]["tool-output/sess_root/raw.bin"]
    assert bin_embedded["encoding"] == "piece_bytes"
    assert pieces[bin_embedded["piece"]] == spilled_bin_bytes
