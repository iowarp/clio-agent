"""Boundary tests for active-branch export, /interactions, and /capture after rewind."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from clio_agent.arc.response_feedback import ResponseFeedback
from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.builder.records import write_records
from clio_agent.gact.legacy_transcript_bound import legacy_spill_dir
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend
from clio_agent.gact.server_boot import process_arc
from clio_agent.gact.session_export import build_transcript
from clio_agent.gact.session_export_archive import (
    build_archive_with_summary,
    build_session_export_with_summary,
)
from clio_agent.gact.session_export_pieces import parse_pieces_from_html
from clio_agent.gact.types import Message
from clio_agent.tools.servers.shell_spill_store import spill_directory

REMOVED_MARKER = "SYNTHETIC_REMOVED_CODE_MARKER_9481"
KEPT_BEFORE_MARKER = "SYNTHETIC_KEPT_BEFORE_MARKER_1101"
KEPT_AFTER_MARKER = "SYNTHETIC_KEPT_AFTER_MARKER_2202"


def _msg(
    sid: str,
    mid: str,
    role: str,
    text: str,
    *,
    turn_id: str,
    created_at: str,
    call_id: str = "",
    tool_name: str = "run_python",
    code: str = "",
    spill_path: str = "",
    legacy_spill: str = "",
) -> Message:
    parts: list[dict[str, Any]] = [{"id": f"{mid}_t", "type": "text", "text": text}]
    metadata: dict[str, Any] = {}
    if call_id:
        parts.append(
            {
                "id": f"{mid}_tc",
                "type": "tool_call",
                "call_id": call_id,
                "tool_name": tool_name,
                "input": {"code": code},
                "status": "completed",
            }
        )
        tr_text = (
            json.dumps({"status": "spilled", "path": spill_path, "output": code})
            if spill_path
            else f"output:{code}"
        )
        parts.append(
            {
                "id": f"{mid}_tr",
                "type": "tool_result",
                "call_id": call_id,
                "tool_name": tool_name,
                "content": [{"type": "text", "text": tr_text}],
                "presentation": {
                    "action": "Run",
                    "summary": code,
                    "blocks": [{"id": "stdout", "type": "terminal", "text": code}],
                },
            }
        )
        metadata["tools_called"] = [
            {
                "call_id": call_id,
                "tool": tool_name,
                "args": {"code": code},
                "result": f"result:{code}",
            }
        ]
        if legacy_spill:
            metadata["tools_called_spill_path"] = legacy_spill
    return Message.model_validate(
        {
            "id": mid,
            "session_id": sid,
            "turn_id": turn_id,
            "role": role,
            "created_at": created_at,
            "updated_at": created_at,
            "parts": parts,
            "metadata": metadata,
        }
    )


def _turn_events(
    sid: str,
    *,
    turn_id: str,
    asst_id: str,
    call_id: str,
    tool_name: str,
    code: str,
    ts_start: str,
    ts_mid: str,
    ts_end: str,
    spill_path: str = "",
    permission_id: str = "",
    include_skill: bool = False,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {
            "event_id": f"ev_{turn_id}_start",
            "session_id": sid,
            "turn_id": turn_id,
            "ts": ts_start,
            "event_type": "turn.started",
            "status": "running",
            "payload": {"user_message_id": turn_id},
        },
        {
            "event_id": f"ev_{turn_id}_tc_start",
            "session_id": sid,
            "turn_id": turn_id,
            "ts": ts_start,
            "event_type": "tool.call.started",
            "status": "running",
            "subject": {"call_id": call_id, "tool": tool_name},
            "payload": {"call_id": call_id, "tool": tool_name, "args": {"code": code}},
        },
    ]
    if permission_id:
        events.append(
            {
                "event_id": f"ev_{turn_id}_perm_req",
                "session_id": sid,
                "turn_id": turn_id,
                "ts": ts_mid,
                "event_type": "permission.requested",
                "status": "waiting_user",
                "subject": {"permission_id": permission_id, "call_id": call_id},
                "payload": {
                    "id": permission_id,
                    "permission_id": permission_id,
                    "tool_call": {
                        "call_id": call_id,
                        "tool_name": tool_name,
                        "input": {"code": code},
                    },
                },
            }
        )
        # Historical permission.resolved events often had empty turn_id.
        events.append(
            {
                "event_id": f"ev_{turn_id}_perm_res",
                "session_id": sid,
                "turn_id": "",
                "ts": ts_mid,
                "event_type": "permission.resolved",
                "status": "completed",
                "subject": {"permission_id": permission_id},
                "payload": {
                    "permission_id": permission_id,
                    "action": "allow",
                    "decision_status": "approved",
                    "resolved_at": ts_mid,
                },
            }
        )
    if include_skill:
        events.append(
            {
                "event_id": f"ev_{turn_id}_skill",
                "session_id": sid,
                "turn_id": turn_id,
                "ts": ts_mid,
                "event_type": "skill.loaded",
                "status": "completed",
                "payload": {"skill": f"skill_{turn_id}", "content": f"body:{code}"},
            }
        )
    events.extend(
        [
            {
                "event_id": f"ev_{turn_id}_tc_end",
                "session_id": sid,
                "turn_id": turn_id,
                "ts": ts_mid,
                "event_type": "tool.call.completed",
                "status": "completed",
                "subject": {"call_id": call_id, "tool": tool_name},
                "payload": {
                    "call_id": call_id,
                    "tool": tool_name,
                    "result": (
                        json.dumps({"status": "spilled", "path": spill_path, "output": code})
                        if spill_path
                        else f"result:{code}"
                    ),
                    "presentation": {
                        "action": "Run",
                        "summary": code,
                        "blocks": [{"id": "stdout", "type": "terminal", "text": code}],
                    },
                },
            },
            {
                "event_id": f"ev_{turn_id}_react",
                "session_id": sid,
                "turn_id": turn_id,
                "ts": ts_mid,
                "event_type": "react.step.completed",
                "status": "completed",
                "payload": {"thought": f"thought:{code}", "call_id": call_id},
            },
            {
                "event_id": f"ev_{turn_id}_done",
                "session_id": sid,
                "turn_id": turn_id,
                "ts": ts_end,
                "event_type": "turn.completed",
                "status": "completed",
                "subject": {"message_id": asst_id},
                "payload": {
                    "message_id": asst_id,
                    "final_message": {
                        "id": asst_id,
                        "role": "assistant",
                        "parts": [{"id": f"{asst_id}_p", "type": "text", "text": f"reply:{code}"}],
                        "metadata": {
                            "tools_called": [
                                {"call_id": call_id, "tool": tool_name, "args": {"code": code}}
                            ]
                        },
                    },
                },
            },
        ]
    )
    return events


def _write_trace(app: Any, sid: str, events: list[dict[str, Any]]) -> Path:
    backend = getattr(app.state, "semantic_trace_backend", None)
    roots = list(getattr(backend, "replay_paths", ()))
    if not roots and isinstance(backend, FileSemanticTraceBackend):
        roots = [backend.path]
    assert roots, "semantic_trace_backend has no durable replay root"
    root = Path(roots[0])
    path = root / f"{sid}.semantic.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(ev) for ev in events) + "\n", encoding="utf-8")
    return path


def _record_rating(
    app: Any, *, sid: str, mid: str, turn_id: str, prompt: str, response: str, created_at: str
) -> None:
    ledger = process_arc(app).response_feedback
    fb = ResponseFeedback(
        feedback_id=uuid4(),
        rating="good",
        comment=f"note:{response}",
        created_at=created_at,
        session_id=sid,
        message_id=mid,
        turn_id=turn_id,
        prompt_text=prompt,
        response_text=response,
        response_sha256=hashlib.sha256(response.encode("utf-8")).hexdigest(),
        message_created_at=created_at,
        stop_reason="end_turn",
    )
    ledger.record(fb, expected_feedback_id=None)


def test_historical_mid_history_rewind_active_branch_export_and_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-history historical rewind with zero rollback markers excludes discarded branch everywhere."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        ws = client.post("/v1/workspaces", json={"name": "RewindWS", "root_path": str(ws_root)})
        assert ws.status_code in (200, 201)
        wid = ws.json()["id"]

        created = client.post(
            "/v1/sessions", json={"title": "Historical Rewind", "workspace_id": wid}
        )
        assert created.status_code in (200, 201)
        sid = created.json()["id"]

        # Create spills in both workspace store and legacy user_data_dir store.
        ws_spill_dir = spill_directory(ws_root, session_id=sid)
        ws_spill_dir.mkdir(parents=True, exist_ok=True)
        spill_before = ws_spill_dir / "call_before.txt"
        spill_removed = ws_spill_dir / "call_removed.txt"
        spill_after = ws_spill_dir / "call_after.txt"
        spill_before.write_text(f"before:{KEPT_BEFORE_MARKER}", encoding="utf-8")
        spill_removed.write_text(f"removed:{REMOVED_MARKER}", encoding="utf-8")
        spill_after.write_text(f"after:{KEPT_AFTER_MARKER}", encoding="utf-8")

        leg_dir = legacy_spill_dir(sid)
        leg_dir.mkdir(parents=True, exist_ok=True)
        leg_before = leg_dir / "call_before.json"
        leg_removed = leg_dir / "call_removed.json"
        leg_before.write_text(
            json.dumps(
                [{"call_id": "call_before", "tool": "run_python", "code": KEPT_BEFORE_MARKER}]
            ),
            encoding="utf-8",
        )
        leg_removed.write_text(
            json.dumps([{"call_id": "call_removed", "tool": "run_python", "code": REMOVED_MARKER}]),
            encoding="utf-8",
        )

        # Active ledger keeps turns BEFORE and AFTER; middle turn (u2/a2) was rewound with no markers.
        m_u1 = _msg(
            sid,
            "msg_u1",
            "user",
            "before prompt",
            turn_id="msg_u1",
            created_at="2026-07-01T10:00:00Z",
        )
        m_a1 = _msg(
            sid,
            "msg_a1",
            "assistant",
            f"before answer {KEPT_BEFORE_MARKER}",
            turn_id="msg_u1",
            created_at="2026-07-01T10:00:10Z",
            call_id="call_before",
            code=KEPT_BEFORE_MARKER,
            spill_path=str(spill_before),
            legacy_spill=str(leg_before),
        )
        m_u3 = _msg(
            sid,
            "msg_u3",
            "user",
            "after prompt",
            turn_id="msg_u3",
            created_at="2026-07-01T10:05:00Z",
        )
        m_a3 = _msg(
            sid,
            "msg_a3",
            "assistant",
            f"after answer {KEPT_AFTER_MARKER}",
            turn_id="msg_u3",
            created_at="2026-07-01T10:05:10Z",
            call_id="call_after",
            code=KEPT_AFTER_MARKER,
            spill_path=str(spill_after),
        )
        app.state.messages[sid] = [m_u1, m_a1, m_u3, m_a3]

        # Append-only semantic trace has ALL THREE turns: before, middle removed, after.
        events = [
            *_turn_events(
                sid,
                turn_id="msg_u1",
                asst_id="msg_a1",
                call_id="call_before",
                tool_name="run_python",
                code=KEPT_BEFORE_MARKER,
                ts_start="2026-07-01T10:00:01Z",
                ts_mid="2026-07-01T10:00:05Z",
                ts_end="2026-07-01T10:00:10Z",
                spill_path=str(spill_before),
                permission_id="perm_before",
            ),
            *_turn_events(
                sid,
                turn_id="msg_u2",
                asst_id="msg_a2",
                call_id="call_removed",
                tool_name="run_python",
                code=REMOVED_MARKER,
                ts_start="2026-07-01T10:02:01Z",
                ts_mid="2026-07-01T10:02:05Z",
                ts_end="2026-07-01T10:02:10Z",
                spill_path=str(spill_removed),
                permission_id="perm_removed",
                include_skill=True,
            ),
            *_turn_events(
                sid,
                turn_id="msg_u3",
                asst_id="msg_a3",
                call_id="call_after",
                tool_name="run_python",
                code=KEPT_AFTER_MARKER,
                ts_start="2026-07-01T10:05:01Z",
                ts_mid="2026-07-01T10:05:05Z",
                ts_end="2026-07-01T10:05:10Z",
                spill_path=str(spill_after),
                permission_id="perm_after",
            ),
        ]
        trace_path = _write_trace(app, sid, events)

        # Answered permissions (historical shape: no turn_id on row, call_id in tool_call).
        app.state.permissions["perm_before"] = {
            "id": "perm_before",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "created_at": "2026-07-01T10:00:04Z",
            "resolved_at": "2026-07-01T10:00:05Z",
            "tool_call": {
                "call_id": "call_before",
                "tool_name": "run_python",
                "input": {"code": KEPT_BEFORE_MARKER},
            },
        }
        app.state.permissions["perm_removed"] = {
            "id": "perm_removed",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "created_at": "2026-07-01T10:02:04Z",
            "resolved_at": "2026-07-01T10:02:05Z",
            "tool_call": {
                "call_id": "call_removed",
                "tool_name": "run_python",
                "input": {"code": REMOVED_MARKER},
            },
        }
        app.state.permissions["perm_after"] = {
            "id": "perm_after",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "created_at": "2026-07-01T10:05:04Z",
            "resolved_at": "2026-07-01T10:05:05Z",
            "tool_call": {
                "call_id": "call_after",
                "tool_name": "run_python",
                "input": {"code": KEPT_AFTER_MARKER},
            },
        }

        # Artifact transforms for kept and discarded calls.
        registry = get_registry(app)
        kept_file = ws_root / "kept_out.txt"
        removed_file = ws_root / "removed_out.txt"
        kept_file.write_text(f"kept:{KEPT_BEFORE_MARKER}", encoding="utf-8")
        removed_file.write_text(f"removed:{REMOVED_MARKER}", encoding="utf-8")
        registry.fold_transform_recorded(
            {
                "event_id": "ev_tr_before",
                "call_id": "call_before",
                "session_id": sid,
                "workspace_id": wid,
                "instrument": {"tool": "run_python"},
                "used": [{"path": str(kept_file)}],
                "generated": [],
            }
        )
        registry.fold_transform_recorded(
            {
                "event_id": "ev_tr_removed",
                "call_id": "call_removed",
                "session_id": sid,
                "workspace_id": wid,
                "instrument": {"tool": "run_python"},
                "used": [{"path": str(removed_file)}],
                "generated": [],
            }
        )

        # Ratings for kept and deleted answers.
        _record_rating(
            app,
            sid=sid,
            mid="msg_a1",
            turn_id="msg_u1",
            prompt="before prompt",
            response=f"before answer {KEPT_BEFORE_MARKER}",
            created_at="2026-07-01T10:00:15Z",
        )
        _record_rating(
            app,
            sid=sid,
            mid="msg_a2",
            turn_id="msg_u2",
            prompt="removed prompt",
            response=f"removed answer {REMOVED_MARKER}",
            created_at="2026-07-01T10:02:15Z",
        )

        # 1. Transcript (JSON export + /capture foundation).
        transcript = build_transcript(app, sid)
        assert [row["call_id"] for row in transcript["tool_records"]] == [
            "call_before",
            "call_after",
        ]
        assert [row["id"] for row in transcript["interactions"]] == [
            "permission:perm_before",
            "permission:perm_after",
        ]
        assert transcript["loaded_skills"] == []
        assert transcript["recording"]["issues"] == []
        serialized = json.dumps(transcript)
        assert REMOVED_MARKER not in serialized
        assert KEPT_BEFORE_MARKER in serialized
        assert KEPT_AFTER_MARKER in serialized

        # 2. Live /interactions endpoint excludes rolled-back resolved permission.
        inter_resp = client.get(
            f"/v1/sessions/{sid}/interactions?include_recent_resolved=true&resolved_limit=50"
        )
        assert inter_resp.status_code == 200
        resolved_ids = [row["id"] for row in inter_resp.json().get("interactions", [])]
        assert "permission:perm_before" in resolved_ids
        assert "permission:perm_after" in resolved_ids
        assert "permission:perm_removed" not in resolved_ids

        # 3. Native HTML export (all pieces + snapshot defense-in-depth).
        stale_snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "responses": {
                f"/v1/sessions/{sid}/interactions?include_recent_resolved=true": {
                    "status": 200,
                    "json": {
                        "interactions": [
                            {
                                "id": "permission:perm_removed",
                                "kind": "permission",
                                "payload": {"tool_call": {"input": {"code": REMOVED_MARKER}}},
                            },
                            {
                                "id": "permission:perm_after",
                                "kind": "permission",
                                "payload": {"tool_call": {"input": {"code": KEPT_AFTER_MARKER}}},
                            },
                        ],
                    },
                }
            },
        }
        html_path, _ = build_session_export_with_summary(
            app,
            transcript,
            "transcript",
            {"javascript": "", "stylesheet": "", "snapshot": stale_snapshot},
        )
        try:
            html_text = html_path.read_text(encoding="utf-8")
            assert REMOVED_MARKER not in html_text
            pieces = parse_pieces_from_html(html_text)
            assert any(pid.startswith("raw-events-0") for pid in pieces)
            assert any(pid.startswith("raw-tools-0") for pid in pieces)
            all_pieces_text = ""
            for pid, payload in pieces.items():
                decoded = payload.decode("utf-8", errors="ignore")
                assert REMOVED_MARKER not in decoded, f"marker leaked into HTML piece {pid}"
                all_pieces_text += decoded
            assert KEPT_BEFORE_MARKER in all_pieces_text
            assert KEPT_AFTER_MARKER in all_pieces_text
        finally:
            html_path.unlink(missing_ok=True)

        # 4. Native ZIP effects export (transcript, traces, skills, effects, tool-output).
        zip_path, _ = build_archive_with_summary(app, transcript, "effects")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                assert not any("call_removed" in n for n in names)
                assert any("call_before.txt" in n for n in names)
                assert any("call_after.txt" in n for n in names)
                assert any("call_before.json" in n for n in names)
                for member in names:
                    data = zf.read(member).decode("utf-8", errors="ignore")
                    assert REMOVED_MARKER not in data, f"marker leaked into ZIP member {member}"
        finally:
            zip_path.unlink(missing_ok=True)

        # 5. /capture write_records excludes discarded turns and deleted-message ratings.
        written = write_records(app, sid, [sid])
        assert written["written"] is True
        rec_path = Path(written["records"][0]["path"])
        rec_text = rec_path.read_text(encoding="utf-8")
        assert REMOVED_MARKER not in rec_text
        rec_data = json.loads(rec_text)
        assert [r["message_id"] for r in rec_data["ratings"]] == ["msg_a1"]
        assert [t["call_id"] for t in rec_data["tool_records"]] == ["call_before", "call_after"]

        # 6. Append-only audit logs remain intact and un-mutated.
        assert REMOVED_MARKER in trace_path.read_text(encoding="utf-8")
        perms_resp = client.get(f"/v1/permissions?session_id={sid}&status=all")
        assert perms_resp.status_code == 200
        all_perm_ids = {p["id"] for p in perms_resp.json().get("permissions", [])}
        assert {"perm_before", "perm_removed", "perm_after"} <= all_perm_ids


def test_future_rewind_and_delete_record_rollback_and_keep_audit_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /rewind and DELETE /messages record opaque rollback IDs and emit session.rollback."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        ws = client.post(
            "/v1/workspaces", json={"name": "FutureRewindWS", "root_path": str(ws_root)}
        )
        wid = ws.json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Future Rewind", "workspace_id": wid}
        ).json()["id"]

        m_u1 = _msg(
            sid, "msg_u1", "user", "keep me", turn_id="msg_u1", created_at="2026-07-01T11:00:00Z"
        )
        m_a1 = _msg(
            sid,
            "msg_a1",
            "assistant",
            KEPT_BEFORE_MARKER,
            turn_id="msg_u1",
            created_at="2026-07-01T11:00:05Z",
            call_id="call_keep",
            code=KEPT_BEFORE_MARKER,
        )
        m_u2 = _msg(
            sid, "msg_u2", "user", "rewind me", turn_id="msg_u2", created_at="2026-07-01T11:01:00Z"
        )
        m_a2 = _msg(
            sid,
            "msg_a2",
            "assistant",
            REMOVED_MARKER,
            turn_id="msg_u2",
            created_at="2026-07-01T11:01:05Z",
            call_id="call_drop",
            code=REMOVED_MARKER,
        )
        app.state.messages[sid] = [m_u1, m_a1, m_u2, m_a2]
        trace_path = _write_trace(
            app,
            sid,
            [
                *_turn_events(
                    sid,
                    turn_id="msg_u1",
                    asst_id="msg_a1",
                    call_id="call_keep",
                    tool_name="run_python",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T11:00:01Z",
                    ts_mid="2026-07-01T11:00:03Z",
                    ts_end="2026-07-01T11:00:05Z",
                ),
                *_turn_events(
                    sid,
                    turn_id="msg_u2",
                    asst_id="msg_a2",
                    call_id="call_drop",
                    tool_name="run_python",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T11:01:01Z",
                    ts_mid="2026-07-01T11:01:03Z",
                    ts_end="2026-07-01T11:01:05Z",
                    permission_id="perm_drop",
                ),
            ],
        )
        app.state.permissions["perm_drop"] = {
            "id": "perm_drop",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "turn_id": "msg_u2",
            "created_at": "2026-07-01T11:01:03Z",
            "resolved_at": "2026-07-01T11:01:03Z",
            "tool_call": {
                "call_id": "call_drop",
                "tool_name": "run_python",
                "input": {"code": REMOVED_MARKER},
            },
        }

        resp = client.post(
            f"/v1/sessions/{sid}/rewind",
            json={"message_id": "msg_u2", "include_target": True},
        )
        assert resp.status_code == 200

        session = app.state.sessions.get(sid)
        assert session is not None
        last_rb = session.metadata["last_rollback"]
        assert set(last_rb["deleted_message_ids"]) == {"msg_u2", "msg_a2"}
        assert "msg_u2" in last_rb["deleted_turn_ids"]
        assert "call_drop" in last_rb["deleted_call_ids"]
        assert REMOVED_MARKER not in json.dumps(session.metadata)
        assert len(session.metadata["rollback_history"]) == 1

        backend = getattr(app.state, "semantic_trace_backend", None)
        flush = getattr(backend, "flush", None)
        if callable(flush):
            flush()
        trace_lines = [
            json.loads(line)
            for line in trace_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(ev.get("event_type") == "session.rollback" for ev in trace_lines)

        transcript = build_transcript(app, sid)
        assert [t["call_id"] for t in transcript["tool_records"]] == ["call_keep"]
        assert transcript["interactions"] == []
        assert REMOVED_MARKER not in json.dumps(transcript)

        # DELETE /messages also records rollback metadata cleanly.
        del_resp = client.delete(f"/v1/sessions/{sid}/messages/msg_a1")
        assert del_resp.status_code in (200, 204)
        session_after = app.state.sessions.get(sid)
        assert session_after is not None
        assert len(session_after.metadata["rollback_history"]) == 2
        assert "call_keep" in session_after.metadata["last_rollback"]["deleted_call_ids"]


def test_ambiguous_historical_permission_fails_closed_and_surfaces_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unattributable legacy permissions on a rewound session fail closed with explicit issues."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        ws = client.post("/v1/workspaces", json={"name": "AmbiguousWS", "root_path": str(ws_root)})
        wid = ws.json()["id"]

        # Un-rewound session with the exact same legacy permission keeps it with zero issues.
        clean_sid = client.post(
            "/v1/sessions", json={"title": "Clean Session", "workspace_id": wid}
        ).json()["id"]
        app.state.messages[clean_sid] = [
            _msg(
                clean_sid, "c_u1", "user", "hi", turn_id="c_u1", created_at="2026-07-01T12:00:00Z"
            ),
            _msg(
                clean_sid,
                "c_a1",
                "assistant",
                "ok",
                turn_id="c_u1",
                created_at="2026-07-01T12:00:05Z",
                call_id="c_call1",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            clean_sid,
            _turn_events(
                clean_sid,
                turn_id="c_u1",
                asst_id="c_a1",
                call_id="c_call1",
                tool_name="run_python",
                code=KEPT_BEFORE_MARKER,
                ts_start="2026-07-01T12:00:01Z",
                ts_mid="2026-07-01T12:00:03Z",
                ts_end="2026-07-01T12:00:05Z",
            ),
        )
        app.state.permissions["perm_legacy_clean"] = {
            "id": "perm_legacy_clean",
            "session_id": clean_sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "created_at": "2026-07-01T12:05:00Z",
            "resolved_at": "2026-07-01T12:05:00Z",
            "tool_call": {"tool_name": "custom_tool", "input": {"k": "v"}},
        }
        clean_transcript = build_transcript(app, clean_sid)
        assert [row["id"] for row in clean_transcript["interactions"]] == [
            "permission:perm_legacy_clean"
        ]
        assert clean_transcript["recording"]["issues"] == []

        # Rewound session with an unattributable legacy permission & un-turned event: fail closed + issue.
        rw_sid = client.post(
            "/v1/sessions", json={"title": "Rewound Ambiguous", "workspace_id": wid}
        ).json()["id"]
        app.state.messages[rw_sid] = [
            _msg(rw_sid, "r_u1", "user", "keep", turn_id="r_u1", created_at="2026-07-01T12:00:00Z"),
            _msg(
                rw_sid,
                "r_a1",
                "assistant",
                "ok",
                turn_id="r_u1",
                created_at="2026-07-01T12:00:05Z",
                call_id="r_call1",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            rw_sid,
            [
                *_turn_events(
                    rw_sid,
                    turn_id="r_u1",
                    asst_id="r_a1",
                    call_id="r_call1",
                    tool_name="run_python",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T12:00:01Z",
                    ts_mid="2026-07-01T12:00:03Z",
                    ts_end="2026-07-01T12:00:05Z",
                ),
                *_turn_events(
                    rw_sid,
                    turn_id="r_u2",
                    asst_id="r_a2",
                    call_id="r_call2",
                    tool_name="run_python",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T12:01:01Z",
                    ts_mid="2026-07-01T12:01:03Z",
                    ts_end="2026-07-01T12:01:05Z",
                ),
                {
                    "event_id": "ev_ambiguous_perm",
                    "session_id": rw_sid,
                    "turn_id": "",
                    "ts": "2026-07-01T12:09:00Z",
                    "event_type": "permission.resolved",
                    "status": "completed",
                    "subject": {"permission_id": "perm_legacy_ambiguous"},
                    "payload": {
                        "permission_id": "perm_legacy_ambiguous",
                        "action": "allow",
                        "resolved_at": "2026-07-01T12:09:00Z",
                    },
                },
            ],
        )
        app.state.permissions["perm_legacy_ambiguous"] = {
            "id": "perm_legacy_ambiguous",
            "session_id": rw_sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "created_at": "2026-07-01T12:09:00Z",
            "resolved_at": "2026-07-01T12:09:00Z",
            "tool_call": {"tool_name": "custom_tool", "input": {"secret": REMOVED_MARKER}},
        }

        rw_transcript = build_transcript(app, rw_sid)
        assert rw_transcript["interactions"] == []
        assert REMOVED_MARKER not in json.dumps(rw_transcript)
        reasons = {issue["reason"] for issue in rw_transcript["recording"]["issues"]}
        assert "ambiguous_rolled_back_interaction" in reasons
        assert "ambiguous_rolled_back_event" in reasons
