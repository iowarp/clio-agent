"""Boundary tests for active-branch export, /interactions, and /capture after rewind."""

from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from clio_agent.arc.response_feedback import ResponseFeedback
from clio_agent.arc.task_types import (
    AssignmentDetails,
    BackendReference,
    QuestionDefinition,
    QuestionReply,
    TaskKind,
    TaskOwner,
    TaskSnapshot,
)
from clio_agent.gact import connector_setup, context, task_operations
from clio_agent.gact import session_export as session_export_mod
from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.assignment_rewind import ExcludedFollowUps
from clio_agent.gact.builder.records import write_records
from clio_agent.gact.legacy_transcript_bound import legacy_spill_dir
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend
from clio_agent.gact.server_boot import process_arc
from clio_agent.gact.session_export import build_transcript
from clio_agent.gact.session_export_active import resolve_active_branch
from clio_agent.gact.session_export_archive import (
    build_archive_with_summary,
    build_session_export_with_summary,
)
from clio_agent.gact.session_export_pieces import parse_pieces_from_html
from clio_agent.gact.task_access import TaskAccessDenied, TaskCaller
from clio_agent.gact.task_result_spill import save_task_result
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


def test_clear_separates_unfinished_history_from_active_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receipt and subsequent activity survive, not old input, calls or late results."""
    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.artifacts.records import (
        ArtifactKind,
        Custody,
        EvidenceClass,
        IdentityEvidence,
        Mechanism,
    )
    from clio_agent.gact.artifacts.registry_index import patch_session_index

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "ClearWS", "root_path": str(workspace)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Clear history", "workspace_id": wid}
        ).json()["id"]
        before = utcnow_iso()
        registry = get_registry(app)

        def mint(turn_id: str, created_at: str) -> str:
            output = workspace / f"{turn_id}.txt"
            raw = turn_id.encode()
            output.write_bytes(raw)
            return registry.mint(
                workspace_id=wid,
                name=output.name,
                event_id=f"ev_{turn_id}",
                kind=ArtifactKind.OTHER,
                custody=Custody.WORKSPACE_REFERENCED,
                mechanism=Mechanism.HARNESS,
                evidence=IdentityEvidence(
                    evidence_class=EvidenceClass.HASHED_AT_USE,
                    sha256=hashlib.sha256(raw).hexdigest(),
                    size_bytes=len(raw),
                ),
                producer={"session_id": sid, "turn_id": turn_id, "designation": "pack-declared"},
                path=str(output),
                created_at=created_at,
                annotation="pack output",
                session_id=sid,
            ).version.artifact_id

        expired = mint("expired", before)
        app.state.messages[sid] = [
            _msg(sid, "pending", "user", REMOVED_MARKER, turn_id="pending", created_at=before)
        ]
        assert client.post(f"/v1/sessions/{sid}/commands/clear", json={}).status_code == 200
        receipt = build_transcript(app, sid)["messages"][-1]
        assert receipt["metadata"]["command"] == "/clear"
        after = utcnow_iso()
        late = mint("unfinished", after)
        fresh = mint("fresh", after)
        patch_session_index(app, sid, registry, wid)
        audit = [
            {
                "event_type": "session.mail.accepted",
                "payload": {"record": {"kind": "human", "id": "pending"}},
            },
            {
                "event_type": "tool.call.started",
                "turn_id": "unfinished",
                "payload": {"call_id": "old_call", "args": {"code": REMOVED_MARKER}},
            },
            {
                "event_type": "task.observed",
                "payload": {"record": {"handle": "old_task", "invocation_id": "pending"}},
            },
            {
                "event_type": "session.mail.accepted",
                "payload": {"record": {"kind": "task_result", "id": "late", "handle": "old_task"}},
            },
            {"event_type": "session.mail.accepted", "payload": {"record": {"id": "new"}}},
            {
                "event_type": "artifact.created",
                "turn_id": "unfinished",
                "subject": {"artifact_id": late},
            },
        ]
        path = _write_trace(
            app,
            sid,
            [
                {
                    **event,
                    "session_id": sid,
                    "event_id": f"event_{i}",
                    "occurred_at": before if i < 3 else utcnow_iso(),
                }
                for i, event in enumerate(audit)
            ],
        )
        transcript, scopes = session_export_mod.build_transcript_with_scopes(app, sid)
        assert transcript["messages"] == [receipt]
        assert [ev["event_id"] for ev in transcript["semantic_events"]] == ["event_4"]
        assert not transcript["tool_records"]
        assert "old_call" in scopes[sid].discarded_call_ids
        assert REMOVED_MARKER not in json.dumps(transcript)
        assert expired not in json.dumps(transcript)
        assert late not in json.dumps(transcript)
        assert fresh in json.dumps(transcript["session"]["metadata"]["artifacts"])
        archive, _ = build_archive_with_summary(app, transcript, "effects")
        try:
            with zipfile.ZipFile(archive) as exported:
                manifest = json.loads(exported.read("manifest.json"))
                assert [item["artifact_id"] for item in manifest["artifacts"]] == [fresh]
        finally:
            archive.unlink(missing_ok=True)
        assert registry.get_by_artifact_id(expired) is not None
        assert registry.get_by_artifact_id(late) is not None
        assert late in path.read_text(encoding="utf-8")
        assert REMOVED_MARKER in path.read_text(encoding="utf-8")
        assert "last_rollback" not in app.state.sessions.get(sid).metadata


def test_peer_recovery_is_not_parent_export_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery and its descendants stay local even without a rollback or command profile."""
    from urllib.parse import urlencode

    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.conversation_copy import create_branch
    from clio_agent.gact.external_agents.rewind import archive_continuation

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sessions = app.state.sessions
        binding = {"id": "peer", "rewind_seed": "PRIVATE_REWIND_EXCERPT"}
        parent = sessions.create(
            workspace_id="ws_default", title="Peer", metadata={"external_agent": binding}
        )
        sid = parent.id
        app.state.messages[sid] = [
            _msg(sid, "old", "user", REMOVED_MARKER, turn_id="old", created_at=utcnow_iso())
        ]
        copy_id = archive_continuation(app, sid, {"message_id": "old", "mode": "summary"})
        nested = create_branch(app, sessions.get(copy_id), title="Recovery child")
        app.state.gact_deps.replace_session_messages(
            app,
            sid,
            [_msg(sid, "new", "user", KEPT_AFTER_MARKER, turn_id="new", created_at=utcnow_iso())],
        )
        fork = create_branch(app, parent, title=sessions.get(copy_id).title)
        sessions.update(fork.id, archived=True)
        erased = create_branch(app, parent, title="Deleted after capture")

        def lookup(owner: str, uri: str) -> str:
            return f"GET /v1/sessions/{owner}/references/resolve?{urlencode({'uri': uri})}"

        rows = [sessions.get(key).to_wire() for key in (sid, copy_id, nested.id, fork.id)]
        old = "study://study_one/records/old"
        shared = "study://study_one/entries"
        resource = "/v1/workspaces/ws_default/resources/res_old/content"
        stream = "/v1/streams/stream_old/content"
        fallback = "/v1/workspaces/ws_default/files/read?path=old.png"
        image = "artifact://artifact_image"
        retained = "artifact://artifact_shared"
        retained_warning = {"path": shared, "message": "shared warning"}
        snapshot = {
            "sessions": {
                sid: [],
                copy_id: [{"dataUri": shared, "source": retained}],
                nested.id: [{"image": "res_old"}],
                erased.id: [],
                fork.id: [KEPT_BEFORE_MARKER],
            },
            "tables": {
                old: {"rows": [REMOVED_MARKER]},
                shared: {"rows": [1]},
                "artifact_old": {"rows": [REMOVED_MARKER]},
                "artifact_shared": {"rows": [2]},
            },
            "responses": {
                f"GET /v1/sessions/{sid}": {"json": rows[0]},
                "GET /v1/sessions": {"json": {"sessions": rows, "total": len(rows)}},
                f"GET /v1/sessions/{nested.id}/messages": {"json": [REMOVED_MARKER]},
                f"GET /v1/sessions/{fork.id}/dashboards/artifact_report": {
                    "json": {"dataUri": shared, "source": retained}
                },
                f"GET /v1/sessions/{erased.id}/dashboards/artifact_old": {"json": {"dataUri": old}},
                'POST /v1/studies/study_one/table-query {"source":"records/old"}': {
                    "json": [REMOVED_MARKER]
                },
                'POST /v1/studies/study_one/table-query {"source":"entries"}': {"json": [1]},
                lookup(nested.id, "res_old"): {"json": {"fetch_path": resource}},
                f"GET {resource}": {"bytes": "QUJD"},
                lookup(erased.id, image): {"json": {"artifact_id": "artifact_image"}},
                "GET /v1/artifacts/artifact_image/bytes": {
                    "error": {"code": "custody_not_cas", "details": {"fetch_via": fallback}}
                },
                f"GET {fallback}": {"bytes": "REVG"},
                lookup(copy_id, "artifact://artifact_stream"): {
                    "json": {"stream": {"content_path": stream}}
                },
                f"GET {stream}": {"json": {"content": REMOVED_MARKER}},
                "GET /v1/artifacts/artifact_old": {
                    "json": {"artifact_id": "artifact_old", "producer": {"session_id": nested.id}}
                },
                "GET /v1/artifacts/artifact_shared": {
                    "json": {"artifact_id": "artifact_shared", "producer": {"session_id": copy_id}}
                },
                "POST /v1/artifacts/artifact_shared/table-query {}": {"json": [2]},
            },
            "failures": [
                {"path": f"/v1/sessions/{copy_id}/tasks", "message": REMOVED_MARKER},
                {"path": old, "message": REMOVED_MARKER},
                {"path": image, "message": REMOVED_MARKER},
                retained_warning,
            ],
        }
        assert client.delete(f"/v1/sessions/{erased.id}").status_code == 204
        transcript, scopes = session_export_mod.build_transcript_with_scopes(app, sid)
        assert [child["session"]["id"] for child in transcript["children"]] == [fork.id]
        assert transcript["session"]["metadata"]["external_agent"] == {"id": "peer"}
        assert KEPT_AFTER_MARKER in json.dumps(transcript["messages"])
        assert REMOVED_MARKER not in json.dumps(transcript)
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        for mode in ("transcript", "effects"):
            path, _ = build_session_export_with_summary(
                app,
                transcript,
                mode,
                review,
                active_scopes=scopes if mode == "transcript" else None,
            )
            try:
                if mode == "transcript":
                    html = path.read_text(encoding="utf-8")
                else:
                    with zipfile.ZipFile(path) as archive:
                        html = archive.read("index.html").decode()
                        assert KEPT_AFTER_MARKER.encode() in archive.read("transcript.json")
                        assert not any(
                            REMOVED_MARKER.encode() in archive.read(n) for n in archive.namelist()
                        )
                pieces = parse_pieces_from_html(html)
                saved = json.loads(pieces["archive-index"])["snapshot"]
                assert saved["sessions"] == {sid: [], fork.id: [KEPT_BEFORE_MARKER]}
                assert saved["tables"] == {shared: {"rows": [1]}, "artifact_shared": {"rows": [2]}}
                assert saved["failures"] == [retained_warning]
                assert (
                    'POST /v1/studies/study_one/table-query {"source":"entries"}'
                    in saved["responses"]
                )
                assert "POST /v1/artifacts/artifact_shared/table-query {}" in saved["responses"]
                for url in (resource, stream, fallback, "/v1/artifacts/artifact_image/bytes"):
                    assert f"GET {url}" not in saved["responses"]
                assert saved["responses"][f"GET /v1/sessions/{sid}"]["json"]["id"] == sid
                listing = saved["responses"]["GET /v1/sessions"]["json"]
                assert [row["id"] for row in listing["sessions"]] == [sid, fork.id]
                assert listing["total"] == 2
                for marker in (
                    REMOVED_MARKER,
                    binding["rewind_seed"],
                    copy_id,
                    nested.id,
                    erased.id,
                ):
                    assert marker not in html
                    assert not any(marker.encode() in piece for piece in pieces.values())
            finally:
                path.unlink(missing_ok=True)
        assert sessions.get(sid).metadata["external_agent"] == binding
        assert REMOVED_MARKER in json.dumps(build_transcript(app, copy_id)["messages"])


def test_visual_capture_before_rewind_and_clear_uses_export_time_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both review caches follow the retained component fold and its shared dependencies."""
    from urllib.parse import quote

    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.a2ui_actions.record import ActionRecord
    from clio_agent.gact.a2ui_catalogs.builtin import workspace_catalog_id
    from clio_agent.gact.types import Part

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sid = app.state.sessions.create(workspace_id="ws_default", title="Review").id
        prefix = f"/v1/sessions/{sid}"
        store = app.state.a2ui_store

        def create(name: str) -> dict[str, Any]:
            return {
                "version": "v0.9.1",
                "createSurface": {"surfaceId": name, "catalogId": workspace_catalog_id()},
            }

        def text(value: str) -> dict[str, Any]:
            return {
                "version": "v0.9.1",
                "updateComponents": {
                    "surfaceId": "kept",
                    "components": [{"id": "root", "component": "Text", "text": value}],
                },
            }

        store.apply_batch(sid, [create("kept"), text(KEPT_BEFORE_MARKER)])
        owner = _msg(sid, "owner", "assistant", "answer", turn_id="run", created_at=utcnow_iso())

        def persist_tool_batch(part: Part) -> bool:
            owner.parts.append(part)
            app.state.gact_deps.replace_session_messages(
                app, sid, [*app.state.messages[sid], owner]
            )
            return True

        store.apply_batch(sid, [create("independent")])
        store.persist_action_part(
            sid,
            ActionRecord(id="kept_action", session_id=sid, surface_id="kept").to_part(),
        )
        store.apply_batch(sid, [text(REMOVED_MARKER)], persist_part=persist_tool_batch)
        # A rewind removes everything after its point, also what names no removed run.
        store.apply_batch(sid, [create("later")])
        click = ActionRecord(
            id="old_action",
            session_id=sid,
            surface_id="kept",
            envelope={"action": {"context": {"value": REMOVED_MARKER}}},
        )
        store.persist_action_part(sid, click.to_part())
        delivered = click.transition(state="delivered", correlation={"message_id": "owner"})
        store.persist_action_part(sid, delivered.to_part())
        store.apply_batch(sid, [create("run_owned")], run_id="run")
        stale_uri = "artifact://ws_default/old@latest"
        shared_uri = "artifact://artifact_shared"
        study_uri = "study://study_one/measurements"
        store.apply_batch(
            sid,
            [
                create("dropped"),
                {
                    "version": "v0.9.1",
                    "updateDataModel": {
                        "surfaceId": "dropped",
                        "value": {"dataUri": stale_uri, "image": shared_uri, "study": study_uri},
                    },
                },
            ],
            message_id="owner",
        )
        captured = client.get(f"{prefix}/a2ui/surfaces").json()
        assert REMOVED_MARKER in json.dumps(captured)
        key = f"GET {prefix}/a2ui/surfaces"
        dashboard = f"GET {prefix}/dashboards/artifact_report"
        snapshot = {
            "sessions": {sid: captured["surfaces"]},
            "responses": {
                key: {"json": captured},
                dashboard: {"json": {"surface": {"dataUri": shared_uri}}},
                f"GET {prefix}/references/resolve?uri={quote(stale_uri, safe='')}": {
                    "json": {"uri": stale_uri, "artifact_id": "artifact_old"}
                },
                "POST /v1/artifacts/artifact_old/table-query {}": {"json": [REMOVED_MARKER]},
                'POST /v1/studies/study_one/table-query {"source":"measurements"}': {
                    "json": [REMOVED_MARKER]
                },
                "GET /v1/artifacts/artifact_old/bytes": {"bytes": "QUJD"},
            },
            "tables": {
                "artifact_old": {"rows": [REMOVED_MARKER]},
                study_uri: {"rows": [REMOVED_MARKER]},
                "artifact_shared": {"rows": [1]},
            },
        }
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        response = client.post(
            f"{prefix}/rewind", json={"message_id": "owner", "include_target": True}
        )
        assert response.status_code == 200
        for mode in ("transcript", "effects"):
            if mode == "effects":
                assert client.post(f"{prefix}/commands/clear", json={}).status_code == 200
            transcript, scopes = session_export_mod.build_transcript_with_scopes(app, sid)
            assert REMOVED_MARKER not in json.dumps(transcript)
            path, _ = build_session_export_with_summary(
                app,
                transcript,
                mode,
                review,
                active_scopes=scopes if mode == "transcript" else None,
            )
            try:
                if mode == "transcript":
                    html = path.read_text(encoding="utf-8")
                else:
                    with zipfile.ZipFile(path) as archive:
                        html = archive.read("index.html").decode()
                        assert KEPT_BEFORE_MARKER.encode() not in archive.read("transcript.json")
                pieces = parse_pieces_from_html(html)
                saved = json.loads(pieces["archive-index"])["snapshot"]
                rows = saved["sessions"][sid]
                assert rows == saved["responses"][key]["json"]["surfaces"]
                if mode == "transcript":
                    assert {row["id"] for row in rows} == {"kept", "independent"}
                    assert KEPT_BEFORE_MARKER in json.dumps(rows)
                    assert "kept_action" in json.dumps(rows)
                    assert REMOVED_MARKER in json.dumps(store.list_wire(sid))
                else:
                    assert rows == []
                assert dashboard in saved["responses"]
                assert saved["tables"] == {"artifact_shared": {"rows": [1]}}
                assert "artifact_old" not in json.dumps(saved)
                assert not any(REMOVED_MARKER.encode() in piece for piece in pieces.values())
            finally:
                path.unlink(missing_ok=True)
        assert REMOVED_MARKER in json.dumps(snapshot)


def test_empty_visual_capture_replays_only_retained_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable batch leaves warnings even though it creates no surface."""
    from io import BytesIO

    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.types import Part

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sid = app.state.sessions.create(workspace_id="ws_default", title="Warnings").id
        prefix = f"/v1/sessions/{sid}"
        path = f"{prefix}/a2ui/surfaces"
        interactions = f"{prefix}/interactions?include_recent_resolved=true&resolved_limit=100"
        messages = []
        for mid, version in (("kept", "future"), ("removed", REMOVED_MARKER)):
            message = _msg(sid, mid, "assistant", "reply", turn_id=mid, created_at=utcnow_iso())
            message.parts.append(Part(id=f"part_{mid}", type="a2ui", a2ui_protocol_version=version))
            messages.append(message)
        app.state.gact_deps.replace_session_messages(app, sid, messages)
        captured = client.get(path).json()
        assert captured["surfaces"] == []
        issues = captured["degradations"]
        assert [row["part_id"] for row in issues] == ["part_kept", "part_removed"]
        attention = client.get(interactions).json()
        assert REMOVED_MARKER in json.dumps(attention["degradations"])
        unrelated = {"reason": "projection_limit", "owner_session_id": sid, "detail": "partial"}
        attention["degradations"].append(unrelated)
        controls = [
            {"path": f"{prefix}/dashboards/artifact_one", "message": "dashboard unavailable"},
            {"path": "/v1/sessions/other/a2ui/surfaces", "message": "other warning"},
        ]
        snapshot = {
            "sessions": {sid: []},
            "responses": {
                f"GET {path}": {"json": captured},
                f"GET {interactions}": {"json": attention},
            },
            "failures": [
                *controls,
                {"path": path, "message": "Live projection unavailable. " + json.dumps(issues)},
                *({"path": path, "message": json.dumps(issue)} for issue in issues),
            ],
        }
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        assert client.delete(f"{prefix}/messages/removed").status_code == 204
        for mode in ("transcript", "effects"):
            if mode == "effects":
                assert client.post(f"{prefix}/commands/clear", json={}).status_code == 200
            ticket = client.post(
                f"{prefix}/export-download", json={"mode": mode, "visual_review": review}
            )
            assert ticket.status_code == 200
            download = client.get(ticket.json()["download_path"])
            assert download.status_code == 200
            if mode == "transcript":
                html = download.text
            else:
                with zipfile.ZipFile(BytesIO(download.content)) as archive:
                    html = archive.read("index.html").decode()
            pieces = parse_pieces_from_html(html)
            saved = json.loads(pieces["archive-index"])["snapshot"]
            expected = issues[:1] if mode == "transcript" else []
            assert saved["responses"][f"GET {path}"]["json"]["degradations"] == expected
            warnings = saved["responses"][f"GET {interactions}"]["json"]["degradations"]
            assert unrelated in warnings
            assert [row["part_id"] for row in warnings if "part_id" in row] == [
                row["part_id"] for row in expected
            ]
            assert [row for row in saved["failures"] if row["path"] != path] == controls
            assert [
                json.loads(row["message"]) for row in saved["failures"] if row["path"] == path
            ] == expected
            assert "part_removed" not in json.dumps(saved)
            assert all(REMOVED_MARKER.encode() not in piece for piece in pieces.values())
            if mode == "transcript":
                assert REMOVED_MARKER in json.dumps(client.get(path).json())


def test_message_only_capture_retires_unlinked_reads_after_delete_and_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lookup belongs to its consumers, not necessarily to the turn that produced the file."""
    from base64 import b64encode
    from io import BytesIO
    from urllib.parse import urlencode

    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.types import Part

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sid = app.state.sessions.create(workspace_id="ws_default", title="Links").id
        prefix = f"/v1/sessions/{sid}"

        def lookup(uri: str) -> str:
            return f"GET {prefix}/references/resolve?{urlencode({'uri': uri})}"

        old = "artifact://ws_default/old+table@latest"
        image = "resource://ws_default/res_old"
        failed = "artifact://artifact_missing"
        shared = "artifact://artifact_shared"
        saved = "artifact://artifact_saved"
        kept_image = "https://example.invalid/image.png"
        messages = []
        for mid, text, url in (
            ("keep", f"[data]({shared})", kept_image),
            ("drop", f"[data]({old}) {failed} {shared} {saved}", image),
        ):
            message = _msg(sid, mid, "assistant", text, turn_id=mid, created_at=utcnow_iso())
            message.parts.append(Part(id=f"{mid}_image", type="image", url=url))
            messages.append(message)
        app.state.gact_deps.replace_session_messages(app, sid, messages)
        before = client.get(f"{prefix}/export-review").json()
        assert before["surfaces"] == []
        assert before["messages"][-1]["parts"][-1]["url"] == image
        resource = "/v1/workspaces/ws_default/resources/res_old/content"
        query = 'POST /v1/artifacts/artifact_table/table-query {"offset":0}'
        retained_failure = {"path": kept_image, "message": "unavailable"}
        snapshot = {
            "sessions": {sid: []},
            "responses": {
                f"GET {prefix}/a2ui/surfaces": {"json": {"surfaces": []}},
                f"GET {prefix}/dashboards/artifact_report": {"json": {"image": saved}},
                lookup(old): {"json": {"artifact_id": "artifact_table"}},
                query: {"json": {"rows": [REMOVED_MARKER]}},
                lookup(image): {"json": {"fetch_path": resource}},
                f"GET {resource}": {"bytes": b64encode(REMOVED_MARKER.encode() * 200).decode()},
                lookup(failed): {"error": {"message": REMOVED_MARKER}},
                lookup(kept_image): {"error": {"message": "unavailable"}},
                lookup(shared): {"json": {"artifact_id": "artifact_shared"}},
                "GET /v1/artifacts/artifact_shared/bytes": {"bytes": "QUJD"},
                lookup(saved): {"json": {"artifact_id": "artifact_saved"}},
                "GET /v1/artifacts/artifact_saved/bytes": {"bytes": "REVG"},
            },
            "tables": {"artifact_table": {"rows": [REMOVED_MARKER]}},
            "failures": [{"path": failed, "message": REMOVED_MARKER}, retained_failure],
        }
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        assert client.delete(f"{prefix}/messages/drop").status_code == 204
        for mode in ("transcript", "effects"):
            if mode == "effects":
                assert client.post(f"{prefix}/commands/clear", json={}).status_code == 200
            ticket = client.post(
                f"{prefix}/export-download", json={"mode": mode, "visual_review": review}
            )
            assert ticket.status_code == 200
            download = client.get(ticket.json()["download_path"])
            assert download.status_code == 200
            if mode == "transcript":
                html = download.text
            else:
                with zipfile.ZipFile(BytesIO(download.content)) as archive:
                    html = archive.read("index.html").decode()
            pieces = parse_pieces_from_html(html)
            captured = json.loads(pieces["archive-index"])["snapshot"]
            responses = captured["responses"]
            assert captured["tables"] == {}
            assert captured["failures"] == ([retained_failure] if mode == "transcript" else [])
            for key in (lookup(old), lookup(image), lookup(failed), query, f"GET {resource}"):
                assert key not in responses
            for key in (
                lookup(shared),
                lookup(kept_image),
                "GET /v1/artifacts/artifact_shared/bytes",
            ):
                assert (key in responses) == (mode == "transcript")
            assert lookup(saved) in responses
            assert "GET /v1/artifacts/artifact_saved/bytes" in responses
            assert REMOVED_MARKER not in html
            assert all(REMOVED_MARKER.encode() not in piece for piece in pieces.values())


def test_excluded_follow_up_requires_input_turn_attribution() -> None:
    """A prepared locator cannot establish which turn consumed an input on its own."""
    excluded = ExcludedFollowUps(turn_ids={"removed"})
    events = [
        {
            "event_id": identity,
            "event_type": "session.input.prepared",
            "payload": {"record": {"id": identity}},
        }
        for identity in ("first", "second", "unconfirmed")
    ]
    turns = {"first": SimpleNamespace(turn_id="kept"), "second": SimpleNamespace(turn_id="removed")}
    history = SimpleNamespace(recipient_input=lambda sid, identity: turns.get(identity))
    app = SimpleNamespace(state=SimpleNamespace())
    unavailable = resolve_active_branch(
        app, "child", session={}, messages=[], raw_events=events, excluded=excluded
    )
    assert not unavailable.active_events
    assert unavailable.discarded_events == tuple(events)
    assert {issue["event_id"] for issue in unavailable.ambiguous_issues} == {
        "first",
        "second",
        "unconfirmed",
    }

    app.state.task_history = history
    resolved = resolve_active_branch(
        app, "child", session={}, messages=[], raw_events=events, excluded=excluded
    )
    assert resolved.active_events == (events[0],)
    assert resolved.discarded_events == tuple(events[1:])
    assert [issue["event_id"] for issue in resolved.ambiguous_issues] == ["unconfirmed"]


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


def _record_task_snapshot(
    app: Any,
    *,
    handle: str,
    sid: str,
    kind: TaskKind,
    parent_handle: str | None = None,
    parent_turn_id: str | None = None,
    invocation_id: str = "",
    result: dict[str, Any] | None = None,
) -> TaskSnapshot:
    history = app.state.task_history
    details = (
        history.write_content(
            sid,
            AssignmentDetails(parent_turn_id=parent_turn_id).model_dump(mode="json"),
        )
        if parent_turn_id is not None
        else None
    )
    snap = TaskSnapshot(
        handle=handle,
        kind=kind,
        owner=TaskOwner(
            human_id=app.state.human_principal,
            session_id=sid,
            assignment_id=handle,
            parent_handle=parent_handle,
        ),
        label=handle,
        invocation_id=invocation_id,
        tool="spawn_agent_task" if parent_handle else "",
        created_at="2026-07-01T13:00:00Z",
        updated_at="2026-07-01T13:00:00Z",
        backend=BackendReference(owner="conversation", server="clio", session=sid, task_id=handle),
        raw_status="completed",
        status="completed",
        activity="stopped",
        terminal_at="2026-07-01T13:00:00Z" if result is not None else None,
        result=history.write_content(sid, result) if result is not None else None,
        details=details,
    )
    history.record_snapshot(snap, observation_id=uuid4().hex)
    return snap


def test_rewind_recovers_only_verified_sibling_science_log_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader disappears, but an independent writer and a nonmember remain in the family."""
    from io import BytesIO

    from clio_agent.arc.clock import utcnow_iso
    from clio_agent.gact.agents.resolution import pin_session_agent
    from clio_agent.gact.runtime.globals import _emit_semantic_event
    from clio_agent.gact.science_log.store import science_log

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sessions = app.state.sessions
        root = sessions.create(workspace_id="ws_default", title="Parent").id
        reader = sessions.create(
            workspace_id="ws_default", title=REMOVED_MARKER, parent_session_id=root
        ).id
        writer = sessions.create(
            workspace_id="ws_default", title="Writer", parent_session_id=root
        ).id
        other = sessions.create(workspace_id="ws_default", title="Other", parent_session_id=root).id
        # A conversation that has run is pinned to its agent before anything is captured.
        for sid in (root, reader, writer, other):
            pin_session_agent(app, sid)
        log = science_log(app)
        question = log.write(writer, "question", {"statement": KEPT_AFTER_MARKER}, [], "q")
        sessions.update(reader, metadata_patch={"side_session": {"study": question["study"]}})
        _record_task_snapshot(app, handle="root", sid=root, kind="Session")
        # Every turn records its start before it can delegate; a rewind reads that trace.
        for turn in ("keep", "drop"):
            _emit_semantic_event(
                app,
                root,
                "turn.started",
                turn_id=turn,
                status="running",
                actor={"role": "user"},
                subject={"message_id": turn},
                payload={"text": turn},
            )
        _record_task_snapshot(
            app,
            handle="reader",
            sid=reader,
            kind="Subagent",
            parent_handle="root",
            parent_turn_id="drop",
        )
        app.state.gact_deps.replace_session_messages(
            app,
            root,
            [
                _msg(root, mid, "user", mid, turn_id=mid, created_at=utcnow_iso())
                for mid in ("keep", "drop")
            ],
        )

        def key(sid: str) -> str:
            return f"GET /v1/sessions/{sid}/science-log"

        captured = client.get(key(reader).removeprefix("GET ")).json()
        assert writer in {row["session_id"] for row in captured["branches"]}
        assert REMOVED_MARKER in json.dumps(captured)
        # Even a captured roster claiming membership is not authority to read a study.
        captured["branches"].append({"session_id": other})
        responses = {
            key(reader): {"json": captured},
            key(writer): {"same_as": key(reader)},
            key(other): {"same_as": key(reader)},
        }
        snapshot = {
            "sessions": {sid: [] for sid in (root, reader, writer, other)},
            "responses": responses,
        }
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        prefix = f"/v1/sessions/{root}"
        rewind = client.post(
            f"{prefix}/rewind", json={"message_id": "drop", "include_target": True}
        )
        assert rewind.status_code == 200
        expected = client.get(key(writer).removeprefix("GET ")).json()
        assert expected["session_id"] == writer and expected["study"] == question["study"]

        def export_snapshot(mode: str) -> dict[str, Any]:
            ticket = client.post(
                f"{prefix}/export-download", json={"mode": mode, "visual_review": review}
            )
            assert ticket.status_code == 200
            download = client.get(ticket.json()["download_path"])
            assert download.status_code == 200
            if mode == "transcript":
                html = download.text
            else:
                with zipfile.ZipFile(BytesIO(download.content)) as archive:
                    html = archive.read("index.html").decode()
            pieces = parse_pieces_from_html(html)
            return json.loads(pieces["archive-index"])["snapshot"]

        for mode in ("transcript", "effects"):
            saved = export_snapshot(mode)
            assert key(reader) not in saved["responses"]
            assert saved["responses"][key(writer)] == {"json": expected}
            assert saved["responses"][key(other)]["error"]["code"] == "archive_content_unavailable"
            assert [failure["path"] for failure in saved["failures"]] == [
                key(other).removeprefix("GET ")
            ]
            assert REMOVED_MARKER not in json.dumps(saved)
        # The reader's branch was removed, so a live read no longer places it in the study.
        assert not client.get(key(reader).removeprefix("GET ")).json()["in_study"]

        source = responses.pop(key(reader))
        unverified = export_snapshot("transcript")["responses"][key(writer)]
        assert unverified["error"]["code"] == "archive_content_unavailable"
        responses[key(reader)] = source

        # What the removed reader writes afterwards stays out of the writer's view,
        # live and exported.
        log.write(reader, "question", {"statement": REMOVED_MARKER}, [], "q2")
        assert client.get(key(writer).removeprefix("GET ")).json() == expected
        saved = export_snapshot("transcript")
        assert saved["responses"][key(writer)] == {"json": expected}
        assert REMOVED_MARKER not in json.dumps(saved)


def test_retained_assignment_result_and_wait_follow_child_rewind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent can still read the child, but only its active calls, even by index."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sessions = app.state.sessions
        parent = sessions.create(workspace_id="ws_default", title="Parent")
        child = sessions.create(
            workspace_id="ws_default", title="Child", parent_session_id=parent.id
        )
        _record_task_snapshot(app, handle="root", sid=parent.id, kind="Session")
        removed = {"call_id": "call_1", "ok": False, "error": REMOVED_MARKER}
        kept = {"call_id": "call_10", "ok": True, "result": KEPT_AFTER_MARKER}
        original = {"answer": "done", "tools_called": [removed, kept]}
        task = _record_task_snapshot(
            app,
            handle="child",
            sid=child.id,
            kind="Subagent",
            parent_handle="root",
            result=original,
        )
        tasks = f"/v1/sessions/{parent.id}/tasks"
        url = f"{tasks}/child/result"
        assert client.get(url).json()["result"] == original
        rollback = {
            "occurred_at": "2026-07-01T13:01:00Z",
            "deleted_call_ids": ["call_1"],
            "deleted_turn_ids": ["removed_turn"],
        }
        sessions.update(child.id, metadata_patch={"rollback_history": [rollback]})

        active = {"answer": "done", "tools_called": [kept]}
        assert client.get(url).json()["result"] == active
        selected = client.get(url, params={"select": "/tools_called/0"}).json()
        assert selected["result"] == {"/tools_called/0": kept}
        waited = client.post(f"{tasks}/wait", json={"tasks": ["child"], "timeout_s": 1}).json()
        assert waited["outcomes"][0]["result"] == active
        assert app.state.task_history.read_content(task.result) == original


def test_parent_rollback_during_first_result_save_leaves_no_discarded_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Undo can discard a first assignment after the read, before its files are published."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        ws_root = tmp_path / "workspace"
        ws_root.mkdir()
        ws = client.post("/v1/workspaces", json={"name": "Spills", "root_path": str(ws_root)})
        wid = ws.json()["id"]
        sessions = app.state.sessions
        parent = sessions.create(workspace_id=wid, title="Parent")
        child = sessions.create(workspace_id=wid, title="Child", parent_session_id=parent.id)
        _record_task_snapshot(app, handle="root", sid=parent.id, kind="Session")
        kept = {"body": (KEPT_BEFORE_MARKER + "\n") * 200}
        sibling = sessions.create(workspace_id=wid, title="Retained", parent_session_id=parent.id)
        _record_task_snapshot(
            app,
            handle="retained",
            sid=sibling.id,
            kind="Subagent",
            parent_handle="root",
            invocation_id="keep",
            result=kept,
        )
        original = {"body": (REMOVED_MARKER + "\n") * 200}
        task = _record_task_snapshot(
            app,
            handle="child",
            sid=child.id,
            kind="Subagent",
            parent_handle="root",
            invocation_id="spawn",
            result=original,
        )

        def rollback_then_save(*args: Any, **kwargs: Any) -> dict[str, Any]:
            record = {"occurred_at": "2026-07-01T13:01:00Z", "deleted_call_ids": ["spawn"]}
            sessions.update(parent.id, metadata_patch={"rollback_history": [record]})
            return save_task_result(*args, **kwargs)

        caller = TaskCaller(parent.id, app.state.human_principal)
        token = context.set_react_window(128)
        try:
            with monkeypatch.context() as patch:
                patch.setattr(task_operations, "save_task_result", rollback_then_save)
                with pytest.raises(TaskAccessDenied):
                    app.state.task_operations.result(caller, task.handle)
            assert not list(spill_directory(ws_root, session_id=parent.id).glob("*"))
            saved = app.state.task_operations.result(caller, "retained")["result_file"]
            assert json.loads(Path(saved["path"]).read_bytes()) == kept
            assert Path(saved["text_files"]["body"]).read_bytes() == kept["body"].encode()
        finally:
            context.reset(token)
        assert app.state.task_history.read_content(task.result) == original


def test_child_result_notices_follow_spawn_not_arrival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retained result arrives during the removed turn; its sibling arrives after rewind."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json")
    with TestClient(app, base_url="http://127.0.0.1"):
        sessions = app.state.sessions
        sid = sessions.create(workspace_id="ws_default", title="Parent").id
        _record_task_snapshot(app, handle="root", sid=sid, kind="Session")
        app.state.messages[sid] = [
            _msg(sid, "kept", "user", "delegate", turn_id="kept", created_at="2026-07-01T13:00:01Z")
        ]
        events = _turn_events(
            sid,
            turn_id="removed",
            asst_id="reply_removed",
            call_id="call_removed",
            tool_name="spawn_agent_task",
            code="delegate",
            ts_start="2026-07-01T13:00:04Z",
            ts_mid="2026-07-01T13:00:05Z",
            ts_end="2026-07-01T13:00:06Z",
        )
        for turn, arrival in (("kept", "05"), ("removed", "08")):
            child = sessions.create(workspace_id="ws_default", title=turn, parent_session_id=sid)
            handle = f"task_{turn}"
            _record_task_snapshot(
                app,
                handle=handle,
                sid=child.id,
                kind="Subagent",
                parent_handle="root",
                parent_turn_id=turn if turn == "kept" else None,
                invocation_id="call_removed" if turn == "removed" else "",
            )
            record = {"kind": "task_result", "id": f"outcome:{handle}:{sid}", "handle": handle}
            events.append(
                {
                    "event_id": f"result_{turn}",
                    "session_id": sid,
                    "turn_id": "",
                    "ts": f"2026-07-01T13:00:{arrival}Z",
                    "event_type": "session.mail.accepted",
                    "status": "accepted",
                    "payload": {"record": record},
                }
            )
        path = _write_trace(app, sid, sorted(events, key=lambda event: event["ts"]))
        original = path.read_bytes()
        transcript = build_transcript(app, sid)
        ids = {event["event_id"] for event in transcript["semantic_events"]}
        assert "result_kept" in ids
        assert "result_removed" not in ids
        assert path.read_bytes().startswith(original)


def test_retained_child_rewind_excludes_discarded_grandchild_and_prefix_mentions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retained child that rewinds away a grandchild excludes it across export and /capture.

    Covers: non-rewound root, authoritative Core parent_turn_id exclusion + cascade to
    great-grandchildren, legacy fallback using exact structured IDs (never matching an
    ID-prefix sibling like task_gc_20 or later prose/code mentions), and valid siblings.
    """
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "MultiLevelWS", "root_path": str(ws_root)}
        ).json()["id"]
        root_sid = client.post(
            "/v1/sessions", json={"title": "Clean Root", "workspace_id": wid}
        ).json()["id"]
        child_sid = client.post(
            "/v1/sessions", json={"title": "Retained Child", "workspace_id": wid}
        ).json()["id"]
        gc_discarded = client.post(
            "/v1/sessions", json={"title": "Discarded Grandchild", "workspace_id": wid}
        ).json()["id"]
        ggc_discarded = client.post(
            "/v1/sessions", json={"title": "Discarded GreatGrandchild", "workspace_id": wid}
        ).json()["id"]
        gc_legacy = client.post(
            "/v1/sessions", json={"title": "Legacy Discarded Grandchild", "workspace_id": wid}
        ).json()["id"]
        gc_sibling = client.post(
            "/v1/sessions", json={"title": "Valid Sibling Grandchild", "workspace_id": wid}
        ).json()["id"]

        # Authoritative Core task hierarchy:
        # root -> child -> {gc_discarded (-> ggc_discarded), gc_legacy, gc_sibling}
        _record_task_snapshot(app, handle="task_root", sid=root_sid, kind="Session")
        _record_task_snapshot(
            app,
            handle="task_child",
            sid=child_sid,
            kind="Subagent",
            parent_handle="task_root",
            parent_turn_id="root_u1",
        )
        _record_task_snapshot(
            app,
            handle="task_gc_1",
            sid=gc_discarded,
            kind="Subagent",
            parent_handle="task_child",
            parent_turn_id="child_u2",
        )
        _record_task_snapshot(
            app,
            handle="task_ggc_1",
            sid=ggc_discarded,
            kind="Subagent",
            parent_handle="task_gc_1",
            parent_turn_id="gc1_u1",
        )
        # Legacy grandchild without AssignmentDetails.parent_turn_id (prefix of task_gc_20).
        _record_task_snapshot(
            app,
            handle="task_gc_2",
            sid=gc_legacy,
            kind="Subagent",
            parent_handle="task_child",
            parent_turn_id=None,
        )
        # Valid sibling whose handle has task_gc_2 as a strict prefix.
        _record_task_snapshot(
            app,
            handle="task_gc_20",
            sid=gc_sibling,
            kind="Subagent",
            parent_handle="task_child",
            parent_turn_id="child_u3",
        )

        # Root never rewound.
        app.state.messages[root_sid] = [
            _msg(
                root_sid,
                "root_u1",
                "user",
                "delegate",
                turn_id="root_u1",
                created_at="2026-07-01T13:00:00Z",
            ),
            _msg(
                root_sid,
                "root_a1",
                "assistant",
                f"delegated {KEPT_BEFORE_MARKER}",
                turn_id="root_u1",
                created_at="2026-07-01T13:00:05Z",
                call_id="call_root_1",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            root_sid,
            _turn_events(
                root_sid,
                turn_id="root_u1",
                asst_id="root_a1",
                call_id="call_root_1",
                tool_name="spawn_agent_task",
                code=KEPT_BEFORE_MARKER,
                ts_start="2026-07-01T13:00:01Z",
                ts_mid="2026-07-01T13:00:03Z",
                ts_end="2026-07-01T13:00:05Z",
            ),
        )

        # Child retained turns child_u1 and child_u3, rewound away child_u2.
        # Retained child_u3 mentions discarded IDs in prose AND code args, and spawns task_gc_20.
        app.state.messages[child_sid] = [
            _msg(
                child_sid,
                "child_u1",
                "user",
                "start child",
                turn_id="child_u1",
                created_at="2026-07-01T13:01:00Z",
            ),
            _msg(
                child_sid,
                "child_a1",
                "assistant",
                KEPT_BEFORE_MARKER,
                turn_id="child_u1",
                created_at="2026-07-01T13:01:05Z",
                call_id="call_child_1",
                code=KEPT_BEFORE_MARKER,
            ),
            _msg(
                child_sid,
                "child_u3",
                "user",
                "retry cleanly",
                turn_id="child_u3",
                created_at="2026-07-01T13:03:00Z",
            ),
            _msg(
                child_sid,
                "child_a3",
                "assistant",
                (
                    f"Replaced earlier attempts {gc_discarded} ({gc_legacy}, task_gc_1, task_gc_2) "
                    f"with valid sibling {gc_sibling} (task_gc_20) {KEPT_AFTER_MARKER}"
                ),
                turn_id="child_u3",
                created_at="2026-07-01T13:03:05Z",
                call_id="call_child_3",
                code=f"note = '{gc_discarded} {gc_legacy} task_gc_1 task_gc_2'",
            ),
        ]
        _write_trace(
            app,
            child_sid,
            [
                *_turn_events(
                    child_sid,
                    turn_id="child_u1",
                    asst_id="child_a1",
                    call_id="call_child_1",
                    tool_name="run_python",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T13:01:01Z",
                    ts_mid="2026-07-01T13:01:03Z",
                    ts_end="2026-07-01T13:01:05Z",
                ),
                # Discarded turn child_u2 spawned both gc_discarded and gc_legacy.
                {
                    "event_id": "ev_child_u2_start",
                    "session_id": child_sid,
                    "turn_id": "child_u2",
                    "ts": "2026-07-01T13:02:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "payload": {"user_message_id": "child_u2"},
                },
                {
                    "event_id": "ev_child_u2_spawn_legacy",
                    "session_id": child_sid,
                    "turn_id": "child_u2",
                    "ts": "2026-07-01T13:02:03Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_child_2_legacy", "tool": "spawn_agent_task"},
                    "payload": {
                        "call_id": "call_child_2_legacy",
                        "tool": "spawn_agent_task",
                        "result": json.dumps(
                            {
                                "handle": "task_gc_2",
                                "task_id": "task_gc_2",
                                "session_id": gc_legacy,
                                "accepted": True,
                            }
                        ),
                    },
                },
                {
                    "event_id": "ev_child_u2_end",
                    "session_id": child_sid,
                    "turn_id": "child_u2",
                    "ts": "2026-07-01T13:02:05Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "payload": {"assistant_message_id": "child_a2"},
                },
                *_turn_events(
                    child_sid,
                    turn_id="child_u3",
                    asst_id="child_a3",
                    call_id="call_child_3",
                    tool_name="run_python",
                    code=f"note = '{gc_discarded} {gc_legacy} task_gc_1 task_gc_2'",
                    ts_start="2026-07-01T13:03:01Z",
                    ts_mid="2026-07-01T13:03:03Z",
                    ts_end="2026-07-01T13:03:05Z",
                ),
                {
                    "event_id": "ev_child_u3_spawn_sibling",
                    "session_id": child_sid,
                    "turn_id": "child_u3",
                    "ts": "2026-07-01T13:03:04Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_child_3_sib", "tool": "spawn_agent_task"},
                    "payload": {
                        "call_id": "call_child_3_sib",
                        "tool": "spawn_agent_task",
                        "result": json.dumps(
                            {
                                "handle": "task_gc_20",
                                "task_id": "task_gc_20",
                                "session_id": gc_sibling,
                                "accepted": True,
                            }
                        ),
                    },
                },
            ],
        )

        # Populate discarded grandchildren & great-grandchild with REMOVED_MARKER,
        # and valid sibling grandchild with KEPT_AFTER_MARKER.
        for bad_sid, prefix in (
            (gc_discarded, "gc1"),
            (ggc_discarded, "ggc1"),
            (gc_legacy, "gc2"),
        ):
            app.state.messages[bad_sid] = [
                _msg(
                    bad_sid,
                    f"{prefix}_u1",
                    "user",
                    "work",
                    turn_id=f"{prefix}_u1",
                    created_at="2026-07-01T13:02:10Z",
                ),
                _msg(
                    bad_sid,
                    f"{prefix}_a1",
                    "assistant",
                    REMOVED_MARKER,
                    turn_id=f"{prefix}_u1",
                    created_at="2026-07-01T13:02:15Z",
                    call_id=f"call_{prefix}",
                    code=REMOVED_MARKER,
                ),
            ]
            _write_trace(
                app,
                bad_sid,
                _turn_events(
                    bad_sid,
                    turn_id=f"{prefix}_u1",
                    asst_id=f"{prefix}_a1",
                    call_id=f"call_{prefix}",
                    tool_name="run_python",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T13:02:11Z",
                    ts_mid="2026-07-01T13:02:13Z",
                    ts_end="2026-07-01T13:02:15Z",
                ),
            )

        app.state.messages[gc_sibling] = [
            _msg(
                gc_sibling,
                "gcs_u1",
                "user",
                "valid work",
                turn_id="gcs_u1",
                created_at="2026-07-01T13:03:10Z",
            ),
            _msg(
                gc_sibling,
                "gcs_a1",
                "assistant",
                KEPT_AFTER_MARKER,
                turn_id="gcs_u1",
                created_at="2026-07-01T13:03:15Z",
                call_id="call_gcs",
                code=KEPT_AFTER_MARKER,
            ),
        ]
        _write_trace(
            app,
            gc_sibling,
            _turn_events(
                gc_sibling,
                turn_id="gcs_u1",
                asst_id="gcs_a1",
                call_id="call_gcs",
                tool_name="run_python",
                code=KEPT_AFTER_MARKER,
                ts_start="2026-07-01T13:03:11Z",
                ts_mid="2026-07-01T13:03:13Z",
                ts_end="2026-07-01T13:03:15Z",
            ),
        )

        # 1. Export JSON/HTML/ZIP exclude all discarded grandchildren and keep valid sibling.
        transcript = build_transcript(app, root_sid)
        exported_child_ids = [row["session"]["id"] for row in transcript["children"]]
        assert exported_child_ids == [child_sid, gc_sibling]
        assert REMOVED_MARKER not in json.dumps(transcript)
        assert KEPT_AFTER_MARKER in json.dumps(transcript)

        # Even a partial capture with just the GET cache can identify a
        # discarded descendant via the task walk. A sibling still reads one URI.
        old = "study://study_one/measurements"
        shared = "study://study_one/checks"
        snapshot = {
            "responses": {
                f"GET /v1/sessions/{ggc_discarded}/a2ui/surfaces": {
                    "json": {"surfaces": [{"dataUri": old}, {"dataUri": shared}]}
                },
                f"GET /v1/sessions/{gc_sibling}/a2ui/surfaces": {
                    "json": {"surfaces": [{"dataUri": shared}]}
                },
            },
            "tables": {old: {"rows": [REMOVED_MARKER]}, shared: {"rows": [1]}},
        }
        review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot}
        html_path, _ = build_session_export_with_summary(app, transcript, "transcript", review)
        try:
            html_text = html_path.read_text(encoding="utf-8")
            assert REMOVED_MARKER not in html_text
            # An export with a captured review stores its content in compressed pieces.
            pieces = parse_pieces_from_html(html_text)
            assert any(KEPT_AFTER_MARKER.encode() in piece for piece in pieces.values())
            assert json.loads(pieces["archive-index"])["snapshot"]["tables"] == {
                shared: {"rows": [1]}
            }
            assert all(REMOVED_MARKER.encode() not in piece for piece in pieces.values())
        finally:
            html_path.unlink(missing_ok=True)

        # 2. /capture write_records matches the exact active descendant tree.
        written = write_records(app, root_sid, [root_sid])
        assert written["written"] is True
        rec_path = Path(written["records"][0]["path"])
        rec_text = rec_path.read_text(encoding="utf-8")
        assert REMOVED_MARKER not in rec_text
        rec_data = json.loads(rec_text)
        assert [row["session"]["id"] for row in rec_data["children"]] == [child_sid, gc_sibling]


def test_pending_interactions_skips_full_history_and_export_reads_each_trace_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Normal pending /interactions avoids trace/message work; each export reads traces once."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "PerfWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Parent Perf", "workspace_id": wid}
        ).json()["id"]
        child_sid = client.post(
            "/v1/sessions", json={"title": "Child Perf", "workspace_id": wid}
        ).json()["id"]

        _record_task_snapshot(app, handle="task_p", sid=sid, kind="Session")
        _record_task_snapshot(
            app,
            handle="task_c",
            sid=child_sid,
            kind="Subagent",
            parent_handle="task_p",
            parent_turn_id="p_u1",
        )

        app.state.messages[sid] = [
            _msg(sid, "p_u1", "user", "keep", turn_id="p_u1", created_at="2026-07-01T14:00:00Z"),
            _msg(
                sid,
                "p_a1",
                "assistant",
                KEPT_BEFORE_MARKER,
                turn_id="p_u1",
                created_at="2026-07-01T14:00:05Z",
                call_id="p_call1",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                *_turn_events(
                    sid,
                    turn_id="p_u1",
                    asst_id="p_a1",
                    call_id="p_call1",
                    tool_name="run_python",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T14:00:01Z",
                    ts_mid="2026-07-01T14:00:03Z",
                    ts_end="2026-07-01T14:00:05Z",
                    permission_id="p_perm_keep",
                ),
                *_turn_events(
                    sid,
                    turn_id="p_u2",
                    asst_id="p_a2",
                    call_id="p_call2",
                    tool_name="run_python",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T14:01:01Z",
                    ts_mid="2026-07-01T14:01:03Z",
                    ts_end="2026-07-01T14:01:05Z",
                    permission_id="p_perm_drop",
                ),
            ],
        )
        app.state.permissions["p_perm_keep"] = {
            "id": "p_perm_keep",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "turn_id": "p_u1",
            "created_at": "2026-07-01T14:00:03Z",
            "resolved_at": "2026-07-01T14:00:03Z",
            "tool_call": {
                "call_id": "p_call1",
                "tool_name": "run_python",
                "input": {"code": KEPT_BEFORE_MARKER},
            },
        }
        app.state.permissions["p_perm_drop"] = {
            "id": "p_perm_drop",
            "session_id": sid,
            "workspace_id": wid,
            "kind": "tool_call",
            "status": "approved",
            "turn_id": "p_u2",
            "created_at": "2026-07-01T14:01:03Z",
            "resolved_at": "2026-07-01T14:01:03Z",
            "tool_call": {
                "call_id": "p_call2",
                "tool_name": "run_python",
                "input": {"code": REMOVED_MARKER},
            },
        }

        app.state.messages[child_sid] = [
            _msg(
                child_sid,
                "c_u1",
                "user",
                "child",
                turn_id="c_u1",
                created_at="2026-07-01T14:00:10Z",
            ),
            _msg(
                child_sid,
                "c_a1",
                "assistant",
                KEPT_AFTER_MARKER,
                turn_id="c_u1",
                created_at="2026-07-01T14:00:15Z",
                call_id="c_call1",
                code=KEPT_AFTER_MARKER,
            ),
        ]
        _write_trace(
            app,
            child_sid,
            _turn_events(
                child_sid,
                turn_id="c_u1",
                asst_id="c_a1",
                call_id="c_call1",
                tool_name="run_python",
                code=KEPT_AFTER_MARKER,
                ts_start="2026-07-01T14:00:11Z",
                ts_mid="2026-07-01T14:00:13Z",
                ts_end="2026-07-01T14:00:15Z",
            ),
        )

        event_reads: list[str] = []
        real_events = session_export_mod._events

        def _counting_events(target_app: Any, target_sid: str) -> tuple[list[dict[str, Any]], str]:
            event_reads.append(target_sid)
            return real_events(target_app, target_sid)

        monkeypatch.setattr(session_export_mod, "_events", _counting_events)

        # 1. Default pending /interactions (include_recent_resolved=false) does zero trace reads.
        pending_resp = client.get(f"/v1/sessions/{sid}/interactions")
        assert pending_resp.status_code == 200
        assert event_reads == []

        # 2. Explicit include_recent_resolved=true filters resolved rows cleanly.
        resolved_resp = client.get(
            f"/v1/sessions/{sid}/interactions?include_recent_resolved=true&resolved_limit=20"
        )
        assert resolved_resp.status_code == 200
        ids = [row["id"] for row in resolved_resp.json().get("interactions", [])]
        assert "permission:p_perm_keep" in ids
        assert "permission:p_perm_drop" not in ids
        assert event_reads == [sid]

        # 3. Full export-download (effects + snapshot) reads each session's trace exactly once.
        event_reads.clear()
        dl_resp = client.post(
            f"/v1/sessions/{sid}/export-download",
            json={
                "mode": "effects",
                "visual_review": {
                    "javascript": "/*v*/",
                    "stylesheet": "",
                    "snapshot": {
                        "schema": "clio.visual-review-snapshot.v1",
                        "responses": {
                            f"/v1/sessions/{sid}/interactions?include_recent_resolved=true": {
                                "status": 200,
                                "json": {
                                    "interactions": [
                                        {
                                            "id": "permission:p_perm_drop",
                                            "kind": "permission",
                                            "payload": {
                                                "tool_call": {"input": {"code": REMOVED_MARKER}}
                                            },
                                        }
                                    ]
                                },
                            }
                        },
                    },
                },
            },
        )
        assert dl_resp.status_code == 200, dl_resp.text
        assert sorted(event_reads) == sorted([sid, child_sid])
        fetched = client.get(dl_resp.json()["download_path"])
        assert fetched.status_code == 200
        assert REMOVED_MARKER.encode("utf-8") not in fetched.content

        # 4. Document-omissions preview also reads each session's trace exactly once.
        event_reads.clear()
        omissions_resp = client.get(f"/v1/sessions/{sid}/export-document-omissions?mode=effects")
        assert omissions_resp.status_code == 200
        assert sorted(event_reads) == sorted([sid, child_sid])


def _record_question_snapshot(
    app: Any,
    *,
    handle: str,
    sid: str,
    prompt: str,
    answer: str,
    created_at: str,
    invocation_id: str = "",
    metadata: dict[str, Any] | None = None,
) -> TaskSnapshot:
    history = app.state.task_history
    details = history.write_content(
        sid,
        QuestionDefinition(
            prompt=prompt,
            allow_freeform=True,
            metadata=metadata or {},
        ).model_dump(mode="json"),
    )
    result = history.write_content(
        sid,
        QuestionReply(
            answer=answer,
            responder_human=app.state.human_principal,
        ).model_dump(mode="json"),
    )
    snap = TaskSnapshot(
        handle=handle,
        kind="Question",
        owner=TaskOwner(
            human_id=app.state.human_principal,
            session_id=sid,
            assignment_id=handle,
        ),
        label=prompt,
        invocation_id=invocation_id,
        tool="ask_user",
        created_at=created_at,
        updated_at=created_at,
        terminal_at=created_at,
        backend=BackendReference(owner="conversation", server="clio", session=sid, task_id=handle),
        raw_status="answered",
        status="completed",
        activity="stopped",
        details=details,
        result=result,
    )
    history.record_snapshot(snap, observation_id=uuid4().hex)
    return snap


def _occurred_at_turn_events(
    sid: str,
    *,
    turn_id: str,
    user_mid: str,
    asst_id: str,
    call_id: str,
    code: str,
    ts_start: str,
    ts_mid: str,
    ts_end: str,
) -> list[dict[str, Any]]:
    """Build real-shape semantic events using ``occurred_at`` (no ``ts`` field)."""
    return [
        {
            "event_id": f"ev_{turn_id}_start",
            "session_id": sid,
            "turn_id": turn_id,
            "occurred_at": ts_start,
            "event_type": "turn.started",
            "status": "running",
            "subject": {"message_id": user_mid},
            "payload": {},
        },
        {
            "event_id": f"ev_{turn_id}_tool_start",
            "session_id": sid,
            "turn_id": turn_id,
            "occurred_at": ts_mid,
            "event_type": "tool.call.started",
            "status": "running",
            "subject": {"call_id": call_id, "tool": "run_python"},
            "payload": {"call_id": call_id, "tool": "run_python", "args": {"code": code}},
        },
        {
            "event_id": f"ev_{turn_id}_tool_end",
            "session_id": sid,
            "turn_id": turn_id,
            "occurred_at": ts_mid,
            "event_type": "tool.call.completed",
            "status": "completed",
            "subject": {"call_id": call_id, "tool": "run_python"},
            "payload": {"call_id": call_id, "tool": "run_python", "result": {"stdout": code}},
        },
        {
            "event_id": f"ev_{turn_id}_end",
            "session_id": sid,
            "turn_id": turn_id,
            "occurred_at": ts_end,
            "event_type": "turn.completed",
            "status": "completed",
            "subject": {"message_id": asst_id},
            "payload": {"final_message": {"id": asst_id}},
        },
    ]


def test_occurred_at_events_preserve_retained_questions_permissions_and_strip_wake_trigger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real ``occurred_at`` traces keep retained questions/permissions and strip wake_trigger leaks."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "OccurredAtWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "OccurredAt Rewind", "workspace_id": wid}
        ).json()["id"]

        # Active ledger keeps turns t1 (before) and t3 (after); t2 (u_mid/a_mid) was rewound away.
        a1 = Message.model_validate(
            {
                **_msg(
                    sid,
                    "a_before",
                    "assistant",
                    KEPT_BEFORE_MARKER,
                    turn_id="t1",
                    created_at="2026-07-01T15:00:10Z",
                    call_id="call_before",
                    code=KEPT_BEFORE_MARKER,
                ).model_dump(mode="json"),
                "parts": [
                    *_msg(
                        sid,
                        "a_before",
                        "assistant",
                        KEPT_BEFORE_MARKER,
                        turn_id="t1",
                        created_at="2026-07-01T15:00:10Z",
                        call_id="call_before",
                        code=KEPT_BEFORE_MARKER,
                    ).model_dump(mode="json")["parts"],
                    {
                        "id": "part_q_win",
                        "type": "tool_result",
                        "tool_name": "ask_user",
                        "call_id": "call_q_win",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"question_id": "q_kept_win", "answer": "yes"}),
                            }
                        ],
                    },
                ],
            }
        )
        app.state.messages[sid] = [
            _msg(sid, "u_before", "user", "first", turn_id="t1", created_at="2026-07-01T15:00:00Z"),
            a1,
            _msg(sid, "u_after", "user", "third", turn_id="t3", created_at="2026-07-01T15:02:00Z"),
            _msg(
                sid,
                "a_after",
                "assistant",
                KEPT_AFTER_MARKER,
                turn_id="t3",
                created_at="2026-07-01T15:02:10Z",
                call_id="call_after",
                code=KEPT_AFTER_MARKER,
            ),
        ]

        # Four answered questions matching real wire shape (no top-level turn_id/call_id).
        _record_question_snapshot(
            app,
            handle="q_kept_inv",
            sid=sid,
            prompt="Confirm before?",
            answer="confirmed",
            created_at="2026-07-01T15:00:04Z",
            invocation_id="call_before",
            metadata={"invocation_id": "call_before", "source_user_message_id": "u_before"},
        )
        _record_question_snapshot(
            app,
            handle="q_kept_win",
            sid=sid,
            prompt="Confirm window?",
            answer="ok",
            created_at="2026-07-01T15:02:05Z",
        )
        _record_question_snapshot(
            app,
            handle="q_disc_win",
            sid=sid,
            prompt=f"Discarded question {REMOVED_MARKER}",
            answer="removed",
            created_at="2026-07-01T15:01:05Z",
        )
        _record_question_snapshot(
            app,
            handle="q_ambig_out",
            sid=sid,
            prompt="Outside window question",
            answer="unclear",
            created_at="2026-07-01T15:09:00Z",
        )

        _write_trace(
            app,
            sid,
            [
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t1",
                    user_mid="u_before",
                    asst_id="a_before",
                    call_id="call_before",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T15:00:01Z",
                    ts_mid="2026-07-01T15:00:05Z",
                    ts_end="2026-07-01T15:00:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u_mid",
                    asst_id="a_mid",
                    call_id="call_mid",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T15:01:01Z",
                    ts_mid="2026-07-01T15:01:05Z",
                    ts_end="2026-07-01T15:01:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t3",
                    user_mid="u_after",
                    asst_id="a_after",
                    call_id="call_after",
                    code=KEPT_AFTER_MARKER,
                    ts_start="2026-07-01T15:02:01Z",
                    ts_mid="2026-07-01T15:02:05Z",
                    ts_end="2026-07-01T15:02:10Z",
                ),
                # Un-turned permission.resolved events (real wire shape: empty turn_id, occurred_at).
                {
                    "event_id": "ev_perm_keep",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T15:00:06Z",
                    "event_type": "permission.resolved",
                    "status": "completed",
                    "subject": {"action": "allow", "permission_id": "perm_keep"},
                    "payload": {
                        "permission_id": "perm_keep",
                        "action": "allow",
                        "resolved_at": "2026-07-01T15:00:06Z",
                    },
                },
                {
                    "event_id": "ev_perm_disc",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T15:01:06Z",
                    "event_type": "permission.resolved",
                    "status": "completed",
                    "subject": {"action": "allow", "permission_id": "perm_disc"},
                    "payload": {
                        "permission_id": "perm_disc",
                        "action": "allow",
                        "resolved_at": "2026-07-01T15:01:06Z",
                    },
                },
                {
                    "event_id": "ev_perm_ambig",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T15:08:00Z",
                    "event_type": "permission.resolved",
                    "status": "completed",
                    "subject": {"action": "allow", "permission_id": "perm_ambig"},
                    "payload": {
                        "permission_id": "perm_ambig",
                        "action": "allow",
                        "resolved_at": "2026-07-01T15:08:00Z",
                    },
                },
                # Retained root Session task observed during active turn (must survive).
                {
                    "event_id": "ev_task_root_keep",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T15:00:02Z",
                    "event_type": "task.observed",
                    "status": "running",
                    "payload": {
                        "observation_id": "obs_root_keep",
                        "record": {
                            "handle": "tsk_root",
                            "kind": "Session",
                            "invocation_id": "u_before",
                            "wake_trigger": f"start {KEPT_BEFORE_MARKER}",
                        },
                    },
                },
                # Discarded follow-up Session task.observed carrying deleted user prose in wake_trigger.
                {
                    "event_id": "ev_task_disc_wake",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T15:01:02Z",
                    "event_type": "task.observed",
                    "status": "running",
                    "payload": {
                        "observation_id": "obs_disc_wake",
                        "record": {
                            "handle": "tsk_disc_followup",
                            "kind": "Session",
                            "invocation_id": "u_mid",
                            "wake_trigger": f"rewound request {REMOVED_MARKER}",
                        },
                    },
                },
            ],
        )

        transcript = build_transcript(app, sid)
        kept_iids = [row["id"] for row in transcript["interactions"]]
        assert "question:q_kept_inv" in kept_iids
        assert "question:q_kept_win" in kept_iids
        assert "question:q_disc_win" not in kept_iids
        assert "question:q_ambig_out" not in kept_iids

        kept_eids = {ev["event_id"] for ev in transcript["semantic_events"]}
        assert "ev_perm_keep" in kept_eids
        assert "ev_perm_disc" not in kept_eids
        assert "ev_perm_ambig" not in kept_eids
        assert "ev_task_root_keep" in kept_eids
        assert "ev_task_disc_wake" not in kept_eids
        assert REMOVED_MARKER not in json.dumps(transcript)

        issues = transcript["recording"]["issues"]
        assert [
            i["interaction_id"]
            for i in issues
            if i["reason"] == "ambiguous_rolled_back_interaction"
        ] == ["question:q_ambig_out"]
        assert [i["event_id"] for i in issues if i["reason"] == "ambiguous_rolled_back_event"] == [
            "ev_perm_ambig"
        ]

        # /capture write_records receives the exact same scrubbed transcript.
        written = write_records(app, sid, [sid])
        assert written["written"] is True
        rec_text = Path(written["records"][0]["path"]).read_text(encoding="utf-8")
        assert REMOVED_MARKER not in rec_text
        assert "q_kept_inv" in rec_text
        assert "q_kept_win" in rec_text


def test_native_export_snapshot_strips_discarded_tasks_and_artifact_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native HTML export scrubs discarded snapshot tasks[] and artifacts[].versions[]."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "SnapWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Snap Rewind", "workspace_id": wid}
        ).json()["id"]

        app.state.messages[sid] = [
            _msg(sid, "u1", "user", "keep1", turn_id="t1", created_at="2026-07-01T16:00:00Z"),
            _msg(
                sid,
                "a1",
                "assistant",
                KEPT_BEFORE_MARKER,
                turn_id="t1",
                created_at="2026-07-01T16:00:10Z",
                call_id="call_keep",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t1",
                    user_mid="u1",
                    asst_id="a1",
                    call_id="call_keep",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T16:00:01Z",
                    ts_mid="2026-07-01T16:00:05Z",
                    ts_end="2026-07-01T16:00:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u_disc",
                    asst_id="a_disc",
                    call_id="call_disc",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T16:01:01Z",
                    ts_mid="2026-07-01T16:01:05Z",
                    ts_end="2026-07-01T16:01:10Z",
                ),
            ],
        )

        snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "responses": {
                f"/v1/sessions/{sid}/tasks/query": {
                    "status": 200,
                    "json": {
                        "total": 3,
                        "tasks": [
                            {
                                "handle": "tsk_keep",
                                "owner_session_id": sid,
                                "invocation_id": "u1",
                                "description": f"kept {KEPT_BEFORE_MARKER}",
                            },
                            {
                                "handle": "tsk_disc",
                                "owner_session_id": sid,
                                "invocation_id": "u_disc",
                                "description": f"discarded {REMOVED_MARKER}",
                            },
                            {
                                "handle": "tsk_other_sess",
                                "owner_session_id": "sess_unrelated",
                                "invocation_id": "u_other",
                                "description": "unrelated session task",
                            },
                        ],
                    },
                },
                f"/v1/sessions/{sid}/artifacts": {
                    "status": 200,
                    "json": {
                        "count": 2,
                        "artifacts": [
                            {
                                "name": "report.md",
                                "latest_version": 2,
                                "head_artifact_id": "art_v2_disc",
                                "aliases": {"latest": "art_v2_disc", "v1": "art_v1_keep"},
                                "versions": [
                                    {
                                        "artifact_id": "art_v1_keep",
                                        "version": 1,
                                        "created_at": "2026-07-01T16:00:06Z",
                                        "producer": {"session_id": sid, "call_id": "call_keep"},
                                    },
                                    {
                                        "artifact_id": "art_v2_disc",
                                        "version": 2,
                                        "created_at": "2026-07-01T16:01:06Z",
                                        "producer": {"session_id": sid, "call_id": "call_disc"},
                                    },
                                ],
                            },
                            {
                                "name": "discarded.txt",
                                "latest_version": 1,
                                "head_artifact_id": "art_only_disc",
                                "aliases": {},
                                "versions": [
                                    {
                                        "artifact_id": "art_only_disc",
                                        "version": 1,
                                        "created_at": "2026-07-01T16:01:07Z",
                                        "producer": {"session_id": sid, "call_id": "call_disc"},
                                    }
                                ],
                            },
                        ],
                    },
                },
                "/v1/artifacts/art_only_disc/content": {
                    "status": 200,
                    "json": {"text": REMOVED_MARKER},
                },
            },
        }

        transcript = build_transcript(app, sid)
        html_path, _ = build_session_export_with_summary(
            app,
            transcript,
            "transcript",
            visual_review={"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot},
        )
        try:
            html_text = html_path.read_text(encoding="utf-8")
            pieces = parse_pieces_from_html(html_text)
            decoded_pieces: dict[str, str] = {
                pid: raw.decode("utf-8", errors="ignore") for pid, raw in pieces.items()
            }
            for pid, text in decoded_pieces.items():
                assert REMOVED_MARKER not in text, f"marker leaked into HTML piece {pid}"
                assert "art_v2_disc" not in text, f"discarded version leaked into HTML piece {pid}"
                assert "art_only_disc" not in text, f"discarded artifact leaked into piece {pid}"
                assert "tsk_disc" not in text, f"discarded task leaked into HTML piece {pid}"
            all_decoded = "\n".join(decoded_pieces.values())
            assert "art_v1_keep" in all_decoded
            assert "tsk_keep" in all_decoded
            assert "tsk_other_sess" in all_decoded
            archive_index = json.loads(decoded_pieces["archive-index"])
            snap_responses = archive_index["snapshot"]["responses"]

            def _resp_json(route: str) -> dict[str, Any]:
                entry = snap_responses[route]
                if "json" in entry:
                    return entry["json"]
                return json.loads(decoded_pieces[entry["piece_json"]])

            assert "/v1/tasks/tsk_disc" not in snap_responses
            assert "/v1/artifacts/art_only_disc" not in snap_responses

            task_resp = _resp_json(f"/v1/sessions/{sid}/tasks/query")
            assert [t["handle"] for t in task_resp["tasks"]] == [
                "tsk_keep",
                "tsk_other_sess",
            ]
            assert task_resp["total"] == 2
            art_resp = _resp_json(f"/v1/sessions/{sid}/artifacts")
            arts = art_resp["artifacts"]
            assert [a["name"] for a in arts] == ["report.md"]
            assert arts[0]["latest_version"] == 1
            assert arts[0]["head_artifact_id"] == "art_v1_keep"
            assert arts[0]["aliases"] == {"v1": "art_v1_keep"}
            assert [v["artifact_id"] for v in arts[0]["versions"]] == ["art_v1_keep"]
        finally:
            html_path.unlink(missing_ok=True)


def _answer_detached_offer(app: Any, sid: str, row_id: str, action: str) -> None:
    """Persist the synthetic card and let the responder revalidate it against its library."""
    from clio_agent.gact import offer_detached, plugin_offer  # noqa: PLC0415

    row = app.state.connector_setups[row_id]
    plugin = SimpleNamespace(id="demo-plugin", marketplace="market", description=row["description"])
    offer_detached.persist_pending(app, row)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(plugin_offer, "library", lambda _app: [plugin])
        asyncio.run(connector_setup.respond(app, {sid}, f"connector:{row_id}", action, {}))


def test_cold_start_resolved_connector_offer_history_and_unavailable_pre_fix_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Resolved Add cards persist sanitized read-only history; pre-fix cold starts report absence."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "OfferHistoryWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Offer History", "workspace_id": wid}
        ).json()["id"]

        # 1. Resolve a detached Add card (submit) and a waited card (decline) via respond().
        from clio_agent.gact import offer_detached, plugin_offer  # noqa: PLC0415

        add_calls: list[str] = []

        async def _fake_plugin_answer(_app: Any, row: dict[str, Any], action: str) -> None:
            add_calls.append(f"{row['id']}:{action}")
            row.update(
                status="submitted" if action == "submit" else "declined",
                updated_at="2026-07-01T17:00:05Z",
            )

        monkeypatch.setattr(plugin_offer, "answer", _fake_plugin_answer)
        monkeypatch.setattr(offer_detached, "tell_agent", lambda *_a, **_kw: None)

        connector_setup._rows(app)["offer_add_1"] = {
            "id": "offer_add_1",
            "intent": "add_plugin",
            "detached": True,
            "session_id": sid,
            "connector_id": "",
            "connector_name": "demo-plugin",
            "plugin_id": "demo-plugin",
            "plugin_ref": "market/demo-plugin",
            "description": "Demo plugin",
            "reason": "Need demo tools",
            "agent_ref": "default",
            "agent_name": "Default",
            "tool_name": "offer_plugin",
            "invocation_id": "call_offer_1",
            "missing": [],
            "offered_values": {"secret_token": "MUST_NOT_PERSIST"},
            "status": "pending",
            "created_at": "2026-07-01T17:00:01Z",
        }
        connector_setup._rows(app)["offer_dec_2"] = {
            "id": "offer_dec_2",
            "intent": "add_plugin",
            "detached": False,
            "session_id": sid,
            "connector_id": "",
            "connector_name": "other-plugin",
            "plugin_id": "other-plugin",
            "plugin_ref": "market/other-plugin",
            "description": "Other plugin",
            "reason": "Optional helper",
            "agent_ref": "default",
            "agent_name": "Default",
            "tool_name": "offer_plugin",
            "invocation_id": "call_offer_2",
            "missing": [],
            "status": "pending",
            "created_at": "2026-07-01T17:00:02Z",
        }

        _answer_detached_offer(app, sid, "offer_add_1", "submit")
        asyncio.run(connector_setup.respond(app, {sid}, "connector:offer_dec_2", "decline", {}))
        assert add_calls == ["offer_add_1:submit", "offer_dec_2:decline"]

        # Verify persisted metadata contains no secrets/form values/waiters.
        sess = app.state.sessions.get(sid)
        assert sess is not None
        persisted = sess.metadata[connector_setup.RESOLVED_OFFERS_KEY]
        assert len(persisted) == 2
        assert "MUST_NOT_PERSIST" not in json.dumps(persisted)

        # Inject a foreign-session record to verify strict ownership enforcement.
        app.state.sessions.update(
            sid,
            metadata_patch={
                connector_setup.RESOLVED_OFFERS_KEY: [
                    *persisted,
                    {
                        "id": "foreign_1",
                        "session_id": "sess_other",
                        "intent": "add_plugin",
                        "status": "submitted",
                        "plugin_id": "foreign-plugin",
                        "created_at": "2026-07-01T17:00:03Z",
                    },
                ]
            },
        )

        # Simulate cold server restart: clear all in-memory connector_setups & block any replay.
        app.state.connector_setups.clear()
        add_calls.clear()

        # Default pending /interactions must NOT re-offer or resurrect resolved cards.
        pending_resp = client.get(f"/v1/sessions/{sid}/interactions")
        assert pending_resp.status_code == 200
        assert pending_resp.json()["interactions"] == []
        assert app.state.connector_setups == {}
        assert add_calls == []

        # include_recent_resolved=true and export transcript both retain read-only history.
        resolved_resp = client.get(f"/v1/sessions/{sid}/interactions?include_recent_resolved=true")
        assert resolved_resp.status_code == 200
        rows_by_id = {r["id"]: r for r in resolved_resp.json()["interactions"]}
        assert set(rows_by_id) == {"connector:offer_add_1", "connector:offer_dec_2"}
        assert rows_by_id["connector:offer_add_1"]["status"] == "answered"
        assert rows_by_id["connector:offer_add_1"]["requires_human_response"] is False
        assert rows_by_id["connector:offer_add_1"]["actions"] == []
        assert rows_by_id["connector:offer_dec_2"]["status"] == "denied"
        assert add_calls == []

        app.state.messages[sid] = [
            _msg(sid, "u_o1", "user", "offer", turn_id="t_o1", created_at="2026-07-01T17:00:00Z"),
            _msg(
                sid,
                "a_o1",
                "assistant",
                "Use the Add card",
                turn_id="t_o1",
                created_at="2026-07-01T17:00:06Z",
                call_id="call_offer_1",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                {
                    "event_id": "ev_offer_1_start",
                    "session_id": sid,
                    "turn_id": "t_o1",
                    "occurred_at": "2026-07-01T17:00:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_offer_1", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_1",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_offer_1_end",
                    "session_id": sid,
                    "turn_id": "t_o1",
                    "occurred_at": "2026-07-01T17:00:05Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_offer_1", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_1",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
            ],
        )
        transcript = build_transcript(app, sid)
        assert {r["id"] for r in transcript["interactions"]} == {
            "connector:offer_add_1",
            "connector:offer_dec_2",
        }
        assert not any(
            i["reason"] == "connector_setup_history_unavailable"
            for i in transcript["recording"]["issues"]
        )

        # 2. Pre-fix cold-start session (no resolved_connector_offers on disk): report honestly.
        legacy_sid = client.post(
            "/v1/sessions", json={"title": "Legacy Offer Cold Start", "workspace_id": wid}
        ).json()["id"]
        app.state.messages[legacy_sid] = [
            _msg(
                legacy_sid,
                "u_leg",
                "user",
                "need plugin",
                turn_id="t_leg",
                created_at="2026-07-01T17:10:00Z",
            ),
            _msg(
                legacy_sid,
                "a_leg",
                "assistant",
                "Use the Add card",
                turn_id="t_leg",
                created_at="2026-07-01T17:10:05Z",
                call_id="call_offer_legacy",
                tool_name="offer_plugin",
                code="legacy-plugin",
            ),
        ]
        _write_trace(
            app,
            legacy_sid,
            [
                {
                    "event_id": "ev_leg_start",
                    "session_id": legacy_sid,
                    "turn_id": "t_leg",
                    "occurred_at": "2026-07-01T17:10:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_offer_legacy", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_legacy",
                        "tool": "offer_plugin",
                        "args": {"plugin": "legacy-plugin"},
                    },
                },
                {
                    "event_id": "ev_leg_end",
                    "session_id": legacy_sid,
                    "turn_id": "t_leg",
                    "occurred_at": "2026-07-01T17:10:04Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_offer_legacy", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_legacy",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "legacy-plugin",
                            "offered": True,
                        },
                    },
                },
            ],
        )
        legacy_transcript = build_transcript(app, legacy_sid)
        assert legacy_transcript["interactions"] == []
        unavail = [
            i
            for i in legacy_transcript["recording"]["issues"]
            if i["reason"] == "connector_setup_history_unavailable"
        ]
        assert len(unavail) == 1
        assert unavail[0]["call_id"] == "call_offer_legacy"
        assert unavail[0]["plugin_id"] == "legacy-plugin"


def test_rewound_and_retained_add_cold_restart_hides_private_metadata_across_views_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retained and rewound Adds across cold restart keep durable history intact without leaking."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    kept_reason = "SYNTHETIC_RETAINED_ADD_REASON_7711"
    kept_desc = "SYNTHETIC_RETAINED_ADD_DESC_7711"
    rewound_reason = "SYNTHETIC_REWOUND_ADD_REASON_8822"
    rewound_desc = "SYNTHETIC_REWOUND_ADD_DESC_8822"
    pending_reason = "SYNTHETIC_PENDING_INTERNAL_9933"

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "AddRewindWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions",
            json={
                "title": "Add Rewind Cold Restart",
                "workspace_id": wid,
                "metadata": {"branch": "main", "study_note": "keep-me"},
            },
        ).json()["id"]

        from clio_agent.gact import offer_detached, plugin_offer  # noqa: PLC0415

        add_calls: list[str] = []

        async def _fake_plugin_answer(_app: Any, row: dict[str, Any], action: str) -> None:
            add_calls.append(f"{row['id']}:{action}")
            row.update(
                status="submitted" if action == "submit" else "declined",
                updated_at="2026-07-01T18:01:05Z"
                if row["id"] == "offer_rew"
                else "2026-07-01T18:00:05Z",
            )

        monkeypatch.setattr(plugin_offer, "answer", _fake_plugin_answer)
        monkeypatch.setattr(offer_detached, "tell_agent", lambda *_a, **_kw: None)

        connector_setup._rows(app)["offer_ret"] = {
            "id": "offer_ret",
            "intent": "add_plugin",
            "detached": True,
            "session_id": sid,
            "connector_id": "",
            "connector_name": "demo-plugin",
            "plugin_id": "demo-plugin",
            "plugin_ref": "market/demo-plugin",
            "description": kept_desc,
            "reason": kept_reason,
            "agent_ref": "default",
            "agent_name": "Default",
            "tool_name": "offer_plugin",
            "invocation_id": "call_add_ret",
            "missing": [],
            "status": "pending",
            "created_at": "2026-07-01T18:00:02Z",
        }
        _answer_detached_offer(app, sid, "offer_ret", "submit")
        connector_setup._rows(app)["offer_rew"] = {
            "id": "offer_rew",
            "intent": "add_plugin",
            "detached": True,
            "session_id": sid,
            "connector_id": "",
            "connector_name": "demo-plugin",
            "plugin_id": "demo-plugin",
            "plugin_ref": "market/demo-plugin",
            "description": rewound_desc,
            "reason": rewound_reason,
            "agent_ref": "default",
            "agent_name": "Default",
            "tool_name": "offer_plugin",
            "invocation_id": "call_add_rew",
            "missing": [],
            "status": "pending",
            "created_at": "2026-07-01T18:01:02Z",
        }

        _answer_detached_offer(app, sid, "offer_rew", "decline")
        app.state.sessions.update(
            sid,
            metadata_patch={
                offer_detached.PENDING_OFFERS_KEY: [
                    {
                        "id": "offer_pending_rew",
                        "session_id": sid,
                        "intent": "add_plugin",
                        "tool_name": "offer_plugin",
                        "invocation_id": "call_add_rew",
                        "reason": pending_reason,
                        "plugin_id": "demo-plugin",
                        "plugin_ref": "market/demo-plugin",
                        "created_at": "2026-07-01T18:01:03Z",
                    }
                ]
            },
        )

        # Active ledger keeps Turn 1 (offer_ret); Turn 2 (offer_rew) was rewound away.
        app.state.messages[sid] = [
            _msg(sid, "u_ret", "user", "first", turn_id="t1", created_at="2026-07-01T18:00:00Z"),
            _msg(
                sid,
                "a_ret",
                "assistant",
                "Use the retained Add card",
                turn_id="t1",
                created_at="2026-07-01T18:00:10Z",
                call_id="call_add_ret",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                {
                    "event_id": "ev_t1_start",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T18:00:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "subject": {"message_id": "u_ret"},
                    "payload": {},
                },
                {
                    "event_id": "ev_t1_call_start",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T18:00:02Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_add_ret", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_add_ret",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_t1_call",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T18:00:04Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_add_ret", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_add_ret",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
                {
                    "event_id": "ev_t1_end",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T18:00:10Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "subject": {"message_id": "a_ret"},
                    "payload": {"final_message": {"id": "a_ret"}},
                },
                {
                    "event_id": "ev_t2_start",
                    "session_id": sid,
                    "turn_id": "t2",
                    "occurred_at": "2026-07-01T18:01:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "subject": {"message_id": "u_rew"},
                    "payload": {},
                },
                {
                    "event_id": "ev_t2_call_start",
                    "session_id": sid,
                    "turn_id": "t2",
                    "occurred_at": "2026-07-01T18:01:02Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_add_rew", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_add_rew",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_t2_call",
                    "session_id": sid,
                    "turn_id": "t2",
                    "occurred_at": "2026-07-01T18:01:04Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_add_rew", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_add_rew",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
                {
                    "event_id": "ev_t2_end",
                    "session_id": sid,
                    "turn_id": "t2",
                    "occurred_at": "2026-07-01T18:01:10Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "subject": {"message_id": "a_rew"},
                    "payload": {"final_message": {"id": "a_rew"}},
                },
            ],
        )

        # Simulate real cold restart: verify durable JSON preserves both offers, evict caches,
        # clear in-memory connector_setups, and reload Session from durable record bytes.
        persisted_body = app.state.sessions._records.body(sid)
        assert persisted_body is not None
        persisted_json = json.loads(persisted_body)
        assert len(persisted_json["metadata"][connector_setup.RESOLVED_OFFERS_KEY]) == 2
        assert len(persisted_json["metadata"][offer_detached.PENDING_OFFERS_KEY]) == 1

        app.state.sessions._cache.clear()
        app.state.sessions._identity.clear()
        app.state.connector_setups.clear()
        add_calls.clear()

        reloaded = app.state.sessions.get(sid)
        assert reloaded is not None
        assert len(reloaded.metadata[connector_setup.RESOLVED_OFFERS_KEY]) == 2
        assert reloaded.metadata["study_note"] == "keep-me"

        # 1. Public session views (v2 and v3, single and list) strip private offer metadata
        #    while preserving other metadata.
        for version in ("0.2", "0.3"):
            headers = {"X-GACT-Version": version}
            one = client.get(f"/v1/sessions/{sid}", headers=headers)
            listing = client.get("/v1/sessions", headers=headers)
            assert one.status_code == 200
            assert listing.status_code == 200
            for body_text in (one.text, listing.text):
                assert connector_setup.RESOLVED_OFFERS_KEY not in body_text
                assert offer_detached.PENDING_OFFERS_KEY not in body_text
                assert rewound_reason not in body_text
                assert rewound_desc not in body_text
                assert pending_reason not in body_text
            if version == "0.2":
                assert one.json()["metadata"]["study_note"] == "keep-me"
                assert one.json()["metadata"]["branch"] == "main"
            else:
                assert one.json()["branch"] == "main"

        # 2. Scoped read-only interactions return only the retained Add, never re-offering.
        resolved_resp = client.get(
            f"/v1/sessions/{sid}/interactions?include_recent_resolved=true&resolved_limit=20"
        )
        assert resolved_resp.status_code == 200
        resolved_rows = resolved_resp.json()["interactions"]
        assert [row["id"] for row in resolved_rows] == ["connector:offer_ret"]
        assert resolved_rows[0]["status"] == "answered"
        assert resolved_rows[0]["requires_human_response"] is False
        assert resolved_rows[0]["actions"] == []
        assert kept_reason in resolved_resp.text
        assert rewound_reason not in resolved_resp.text
        assert app.state.connector_setups == {}
        assert add_calls == []

        # 3. Complete raw record (build_transcript / capture input) preserves retained Add and
        #    non-private metadata, omitting rewound Add and private metadata keys.
        transcript = build_transcript(app, sid)
        assert transcript["session"]["metadata"]["study_note"] == "keep-me"
        assert connector_setup.RESOLVED_OFFERS_KEY not in transcript["session"]["metadata"]
        assert offer_detached.PENDING_OFFERS_KEY not in transcript["session"]["metadata"]
        assert [row["id"] for row in transcript["interactions"]] == ["connector:offer_ret"]
        assert transcript["recording"]["issues"] == []
        raw_text = json.dumps(transcript)
        assert kept_reason in raw_text
        for forbidden in (
            rewound_reason,
            rewound_desc,
            pending_reason,
            connector_setup.RESOLVED_OFFERS_KEY,
            offer_detached.PENDING_OFFERS_KEY,
        ):
            assert forbidden not in raw_text

        written = write_records(app, sid, [sid])
        assert written["written"] is True
        capture_text = Path(written["records"][0]["path"]).read_text(encoding="utf-8")
        assert kept_reason in capture_text
        for forbidden in (
            rewound_reason,
            rewound_desc,
            pending_reason,
            connector_setup.RESOLVED_OFFERS_KEY,
            offer_detached.PENDING_OFFERS_KEY,
        ):
            assert forbidden not in capture_text

        # 4. Native HTML and ZIP exports scrub even legacy dirty serialized session snapshots.
        dirty_session_obj = {
            **reloaded.to_wire(),
            "metadata": {
                **dict(reloaded.metadata),
                offer_detached.PENDING_OFFERS_KEY: [
                    {"id": "offer_pending_rew", "session_id": sid, "reason": pending_reason}
                ],
            },
        }
        dirty_snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "session": dirty_session_obj,
            "sessions": [dirty_session_obj],
            "responses": {
                f"/v1/sessions/{sid}": {"status": 200, "json": dirty_session_obj},
                "/v1/sessions": {"status": 200, "json": {"sessions": [dirty_session_obj]}},
                f"/v1/sessions/{sid}/interactions?include_recent_resolved=true": {
                    "status": 200,
                    "json": {
                        "total": 2,
                        "interactions": [
                            {
                                "id": "connector:offer_ret",
                                "kind": "connector_setup",
                                "payload": {"reason": kept_reason, "description": kept_desc},
                            },
                            {
                                "id": "connector:offer_rew",
                                "kind": "connector_setup",
                                "payload": {"reason": rewound_reason, "description": rewound_desc},
                            },
                        ],
                    },
                },
            },
        }
        visual_review = {"javascript": "/*v*/", "stylesheet": "", "snapshot": dirty_snapshot}

        html_path, _ = build_session_export_with_summary(
            app, transcript, "transcript", visual_review=visual_review
        )
        try:
            html_text = html_path.read_text(encoding="utf-8")
            pieces = parse_pieces_from_html(html_text)
            decoded = "\n".join(raw.decode("utf-8", errors="ignore") for raw in pieces.values())
            assert kept_reason in decoded
            assert "keep-me" in decoded
            for forbidden in (
                rewound_reason,
                rewound_desc,
                pending_reason,
                connector_setup.RESOLVED_OFFERS_KEY,
                offer_detached.PENDING_OFFERS_KEY,
            ):
                assert forbidden not in html_text
                assert forbidden not in decoded
        finally:
            html_path.unlink(missing_ok=True)

        zip_path, _ = build_archive_with_summary(
            app, transcript, "full", visual_review=visual_review
        )
        try:
            with zipfile.ZipFile(zip_path) as zf:
                combined_zip = ""
                for member in zf.namelist():
                    member_text = zf.read(member).decode("utf-8", errors="ignore")
                    combined_zip += member_text
                    for forbidden in (
                        rewound_reason,
                        rewound_desc,
                        pending_reason,
                        connector_setup.RESOLVED_OFFERS_KEY,
                        offer_detached.PENDING_OFFERS_KEY,
                    ):
                        assert forbidden not in member_text, f"{forbidden} leaked in ZIP {member}"
                assert kept_reason in combined_zip
                assert "keep-me" in combined_zip
                # Also decode embedded HTML pieces inside index.html in the ZIP.
                index_pieces = parse_pieces_from_html(zf.read("index.html").decode("utf-8"))
                decoded_zip_pieces = "\n".join(
                    raw.decode("utf-8", errors="ignore") for raw in index_pieces.values()
                )
                assert kept_reason in decoded_zip_pieces
                for forbidden in (
                    rewound_reason,
                    rewound_desc,
                    pending_reason,
                    connector_setup.RESOLVED_OFFERS_KEY,
                    offer_detached.PENDING_OFFERS_KEY,
                ):
                    assert forbidden not in decoded_zip_pieces
        finally:
            zip_path.unlink(missing_ok=True)

        # Private durable storage remains completely untouched after all views and exports.
        after_body = json.loads(app.state.sessions._records.body(sid) or "{}")
        assert len(after_body["metadata"][connector_setup.RESOLVED_OFFERS_KEY]) == 2


def test_repeated_plugin_offers_do_not_mask_missing_history_for_distinct_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One retained resolved offer for a plugin must not mask missing history for another call."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "RepeatedOfferWS", "root_path": str(ws_root)}
        ).json()["id"]

        # Case A: call_offer_old has NO durable record; call_offer_new for the SAME plugin
        # has a retained resolved record with invocation_id="call_offer_new".
        sid_a = client.post(
            "/v1/sessions", json={"title": "Repeated Offer Distinct", "workspace_id": wid}
        ).json()["id"]
        app.state.sessions.update(
            sid_a,
            metadata_patch={
                connector_setup.RESOLVED_OFFERS_KEY: [
                    {
                        "id": "offer_new",
                        "session_id": sid_a,
                        "intent": "add_plugin",
                        "status": "submitted",
                        "connector_id": "",
                        "connector_name": "demo-plugin",
                        "plugin_id": "demo-plugin",
                        "plugin_ref": "market/demo-plugin",
                        "description": "Demo plugin",
                        "reason": "Second offer",
                        "tool_name": "offer_plugin",
                        "invocation_id": "call_offer_new",
                        "created_at": "2026-07-01T19:02:02Z",
                        "updated_at": "2026-07-01T19:02:05Z",
                    }
                ]
            },
        )
        app.state.messages[sid_a] = [
            _msg(sid_a, "ua1", "user", "first", turn_id="ta1", created_at="2026-07-01T19:00:00Z"),
            _msg(
                sid_a,
                "aa1",
                "assistant",
                "Offer 1",
                turn_id="ta1",
                created_at="2026-07-01T19:00:05Z",
                call_id="call_offer_old",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
            _msg(sid_a, "ua2", "user", "second", turn_id="ta2", created_at="2026-07-01T19:02:00Z"),
            _msg(
                sid_a,
                "aa2",
                "assistant",
                "Offer 2",
                turn_id="ta2",
                created_at="2026-07-01T19:02:05Z",
                call_id="call_offer_new",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
        ]
        _write_trace(
            app,
            sid_a,
            [
                {
                    "event_id": "ev_a1_start",
                    "session_id": sid_a,
                    "turn_id": "ta1",
                    "occurred_at": "2026-07-01T19:00:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_offer_old", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_old",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_a1",
                    "session_id": sid_a,
                    "turn_id": "ta1",
                    "occurred_at": "2026-07-01T19:00:03Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_offer_old", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_old",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
                {
                    "event_id": "ev_a2_start",
                    "session_id": sid_a,
                    "turn_id": "ta2",
                    "occurred_at": "2026-07-01T19:02:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_offer_new", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_new",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_a2",
                    "session_id": sid_a,
                    "turn_id": "ta2",
                    "occurred_at": "2026-07-01T19:02:03Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_offer_new", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_offer_new",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
            ],
        )

        transcript_a = build_transcript(app, sid_a)
        assert [row["id"] for row in transcript_a["interactions"]] == ["connector:offer_new"]
        missing_a = [
            issue
            for issue in transcript_a["recording"]["issues"]
            if issue["reason"] == "connector_setup_history_unavailable"
        ]
        assert len(missing_a) == 1
        assert missing_a[0]["call_id"] == "call_offer_old"
        assert missing_a[0]["plugin_id"] == "demo-plugin"

        # Case B: two distinct calls for the same plugin with only ONE unlinked legacy row
        # (empty invocation_id) must still report the second missing invocation.
        sid_b = client.post(
            "/v1/sessions", json={"title": "Repeated Offer Single Legacy", "workspace_id": wid}
        ).json()["id"]
        app.state.sessions.update(
            sid_b,
            metadata_patch={
                connector_setup.RESOLVED_OFFERS_KEY: [
                    {
                        "id": "offer_unlinked",
                        "session_id": sid_b,
                        "intent": "add_plugin",
                        "status": "submitted",
                        "connector_id": "",
                        "connector_name": "demo-plugin",
                        "plugin_id": "demo-plugin",
                        "plugin_ref": "market/demo-plugin",
                        "description": "Demo plugin",
                        "reason": "Legacy unlinked offer",
                        "tool_name": "offer_plugin",
                        "invocation_id": "",
                        "created_at": "2026-07-01T19:10:02Z",
                        "updated_at": "2026-07-01T19:10:05Z",
                    }
                ]
            },
        )
        app.state.messages[sid_b] = [
            _msg(sid_b, "ub1", "user", "first", turn_id="tb1", created_at="2026-07-01T19:10:00Z"),
            _msg(
                sid_b,
                "ab1",
                "assistant",
                "Offer 1",
                turn_id="tb1",
                created_at="2026-07-01T19:10:05Z",
                call_id="call_leg_1",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
            _msg(sid_b, "ub2", "user", "second", turn_id="tb2", created_at="2026-07-01T19:12:00Z"),
            _msg(
                sid_b,
                "ab2",
                "assistant",
                "Offer 2",
                turn_id="tb2",
                created_at="2026-07-01T19:12:05Z",
                call_id="call_leg_2",
                tool_name="offer_plugin",
                code="demo-plugin",
            ),
        ]
        _write_trace(
            app,
            sid_b,
            [
                {
                    "event_id": "ev_b1_start",
                    "session_id": sid_b,
                    "turn_id": "tb1",
                    "occurred_at": "2026-07-01T19:10:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_leg_1", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_leg_1",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_b1",
                    "session_id": sid_b,
                    "turn_id": "tb1",
                    "occurred_at": "2026-07-01T19:10:03Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_leg_1", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_leg_1",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
                {
                    "event_id": "ev_b2_start",
                    "session_id": sid_b,
                    "turn_id": "tb2",
                    "occurred_at": "2026-07-01T19:12:01Z",
                    "event_type": "tool.call.started",
                    "status": "running",
                    "subject": {"call_id": "call_leg_2", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_leg_2",
                        "tool": "offer_plugin",
                        "args": {"plugin": "demo-plugin"},
                    },
                },
                {
                    "event_id": "ev_b2",
                    "session_id": sid_b,
                    "turn_id": "tb2",
                    "occurred_at": "2026-07-01T19:12:03Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_leg_2", "tool": "offer_plugin"},
                    "payload": {
                        "call_id": "call_leg_2",
                        "tool": "offer_plugin",
                        "result": {
                            "outcome": "plugin_offer_shown",
                            "plugin": "demo-plugin",
                            "offered": True,
                        },
                    },
                },
            ],
        )

        transcript_b = build_transcript(app, sid_b)
        missing_b = [
            issue
            for issue in transcript_b["recording"]["issues"]
            if issue["reason"] == "connector_setup_history_unavailable"
        ]
        assert len(missing_b) == 1
        assert missing_b[0]["plugin_id"] == "demo-plugin"


def test_rewind_filters_artifact_metadata_mail_events_and_snapshot_workspace_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rewind scrubs artifact metadata, mail/input events and discarded-only snapshot file rows."""
    from clio_agent.gact.artifacts.records import (
        ArtifactKind,
        Custody,
        EvidenceClass,
        IdentityEvidence,
        Mechanism,
    )
    from clio_agent.gact.artifacts.registry import get_registry
    from clio_agent.gact.artifacts.registry_index import patch_session_index
    from clio_agent.tools.servers.shell_spill_store import spill_directory

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    kept_file = ws_root / "report.csv"
    kept_file.write_text("x,y\n1,2\n", encoding="utf-8")
    shared_file = ws_root / "shared.txt"
    shared_file.write_text("v1 content\n", encoding="utf-8")
    backup_file = ws_root / "rewind_discarded_backup.bak"
    backup_file.write_text(f"discarded backup {REMOVED_MARKER}\n", encoding="utf-8")
    legit_backup = ws_root / "user_notes_backup.txt"
    legit_backup.write_text("legitimate user file with backup in name\n", encoding="utf-8")

    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "RewindMetaWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Rewind Metadata & Files", "workspace_id": wid}
        ).json()["id"]

        # Spill files on disk: discarded call_1 vs retained call_10 (prefix collision!).
        spill_dir = spill_directory(ws_root, session_id=sid)
        spill_dir.mkdir(parents=True, exist_ok=True)
        disc_spill = spill_dir / "call_1.stdout.txt"
        disc_spill.write_text(f"discarded stdout {REMOVED_MARKER}\n", encoding="utf-8")
        kept_spill = spill_dir / "call_10.stdout.txt"
        kept_spill.write_text(f"retained stdout {KEPT_AFTER_MARKER}\n", encoding="utf-8")
        kept_prefix_ref = spill_dir / "call_1_kept_ref.txt"
        kept_prefix_ref.write_text(f"explicitly retained {KEPT_AFTER_MARKER}\n", encoding="utf-8")

        # Active ledger keeps t1 and t3 (call_10); middle turn t2 (u_mid/a_mid, call_1) was rewound away.
        app.state.messages[sid] = [
            _msg(sid, "u_before", "user", "first", turn_id="t1", created_at="2026-07-01T20:00:00Z"),
            _msg(
                sid,
                "a_before",
                "assistant",
                KEPT_BEFORE_MARKER,
                turn_id="t1",
                created_at="2026-07-01T20:00:10Z",
                call_id="call_before",
                code=KEPT_BEFORE_MARKER,
            ),
            _msg(sid, "u_after", "user", "third", turn_id="t3", created_at="2026-07-01T20:02:00Z"),
            _msg(
                sid,
                "a_after",
                "assistant",
                KEPT_AFTER_MARKER,
                turn_id="t3",
                created_at="2026-07-01T20:02:10Z",
                call_id="call_10",
                code=KEPT_AFTER_MARKER,
            ),
        ]

        # Mint artifacts: retained v1 report.csv, multi-version shared.txt (v1 kept, v2 dropped),
        # and discarded-only rewind_discarded_backup.bak.
        def _file_evidence(path: Path) -> IdentityEvidence:
            raw = path.read_bytes()
            return IdentityEvidence(
                evidence_class=EvidenceClass.HASHED_AT_USE,
                sha256=hashlib.sha256(raw).hexdigest(),
                size_bytes=len(raw),
            )

        registry = get_registry(app)
        report_v1 = registry.mint(
            workspace_id=wid,
            name="report.csv",
            event_id="ev_mint_report_v1",
            kind=ArtifactKind.DATASET,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=_file_evidence(kept_file),
            producer={"session_id": sid, "call_id": "call_before", "tool": "create_artifact"},
            path=str(kept_file),
            created_at="2026-07-01T20:00:05Z",
            annotation="kept report",
            session_id=sid,
        ).version
        shared_v1 = registry.mint(
            workspace_id=wid,
            name="shared.txt",
            event_id="ev_mint_shared_v1",
            kind=ArtifactKind.OTHER,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=_file_evidence(shared_file),
            producer={"session_id": sid, "call_id": "call_before", "tool": "create_artifact"},
            path=str(shared_file),
            created_at="2026-07-01T20:00:06Z",
            annotation="shared v1",
            session_id=sid,
        ).version
        shared_v2 = registry.mint(
            workspace_id=wid,
            name="shared.txt",
            event_id="ev_mint_shared_v2",
            kind=ArtifactKind.OTHER,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=IdentityEvidence(
                evidence_class=EvidenceClass.HASHED_AT_USE, sha256="c" * 64, size_bytes=15
            ),
            producer={"session_id": sid, "call_id": "call_1", "tool": "create_artifact"},
            path=str(shared_file),
            created_at="2026-07-01T20:01:05Z",
            annotation="shared v2 discarded",
            session_id=sid,
        ).version
        backup_v1 = registry.mint(
            workspace_id=wid,
            name="rewind_discarded_backup.bak",
            event_id="ev_mint_backup_v1",
            kind=ArtifactKind.OTHER,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=_file_evidence(backup_file),
            producer={"session_id": sid, "call_id": "call_1", "tool": "create_artifact"},
            path=str(backup_file),
            created_at="2026-07-01T20:01:06Z",
            annotation="discarded backup",
            session_id=sid,
        ).version
        patch_session_index(app, sid, registry, wid)

        _write_trace(
            app,
            sid,
            [
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t1",
                    user_mid="u_before",
                    asst_id="a_before",
                    call_id="call_before",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T20:00:01Z",
                    ts_mid="2026-07-01T20:00:05Z",
                    ts_end="2026-07-01T20:00:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u_mid",
                    asst_id="a_mid",
                    call_id="call_1",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T20:01:01Z",
                    ts_mid="2026-07-01T20:01:05Z",
                    ts_end="2026-07-01T20:01:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t3",
                    user_mid="u_after",
                    asst_id="a_after",
                    call_id="call_10",
                    code=KEPT_AFTER_MARKER,
                    ts_start="2026-07-01T20:02:01Z",
                    ts_mid="2026-07-01T20:02:05Z",
                    ts_end="2026-07-01T20:02:10Z",
                ),
                {
                    "event_id": "ev_t3_spill_refs",
                    "session_id": sid,
                    "turn_id": "t3",
                    "occurred_at": "2026-07-01T20:02:06Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_10", "tool": "run_shell"},
                    "payload": {
                        "call_id": "call_10",
                        "tool": "run_shell",
                        "result": {
                            "stdout": KEPT_AFTER_MARKER,
                            "stdout_spill": {"status": "spilled", "path": str(kept_spill)},
                            "stderr_spill": {"status": "spilled", "path": str(kept_prefix_ref)},
                        },
                    },
                },
                # Mail and input events referencing deleted u_mid (must be dropped) vs retained u_after.
                {
                    "event_id": "ev_mail_disc_acc",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T20:01:00Z",
                    "event_type": "session.mail.accepted",
                    "status": "accepted",
                    "payload": {
                        "record": {
                            "id": "u_mid",
                            "kind": "user_message",
                            "state": "pending",
                            "body": f"discarded mail {REMOVED_MARKER}",
                        }
                    },
                },
                {
                    "event_id": "ev_mail_disc_upd",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T20:01:01Z",
                    "event_type": "session.mail.updated",
                    "status": "admitted",
                    "payload": {
                        "record": {
                            "id": "u_mid",
                            "kind": "user_message",
                            "state": "admitted",
                            "admission": {"turn_id": "t2", "task_handle": "tsk_t2"},
                        }
                    },
                },
                {
                    "event_id": "ev_input_disc_commit",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T20:01:01Z",
                    "event_type": "session.input.committed",
                    "status": "committed",
                    "payload": {
                        "record": {
                            "handle": "tsk_t2",
                            "turn_id": "t2",
                            "notification_ids": ["u_mid"],
                        }
                    },
                },
                {
                    "event_id": "ev_mail_keep_acc",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T20:02:00Z",
                    "event_type": "session.mail.accepted",
                    "status": "accepted",
                    "payload": {
                        "record": {
                            "id": "u_after",
                            "kind": "user_message",
                            "state": "pending",
                            "body": f"retained mail {KEPT_AFTER_MARKER}",
                        }
                    },
                },
                {
                    "event_id": "ev_mail_keep_upd",
                    "session_id": sid,
                    "turn_id": "",
                    "occurred_at": "2026-07-01T20:02:01Z",
                    "event_type": "session.mail.updated",
                    "status": "admitted",
                    "payload": {
                        "record": {
                            "id": "u_after",
                            "kind": "user_message",
                            "state": "admitted",
                            "admission": {"turn_id": "t3", "task_handle": "tsk_t3"},
                        }
                    },
                },
            ],
        )

        # 1. Raw transcript & /capture filter session.metadata.artifacts and mail/input events.
        transcript = build_transcript(app, sid)
        art_names = transcript["session"]["metadata"]["artifacts"]["names"]
        assert "rewind_discarded_backup.bak" not in art_names
        assert art_names["report.csv"]["id"] == report_v1.artifact_id
        assert art_names["shared.txt"] == {
            "v": 1,
            "id": shared_v1.artifact_id,
            "kind": ArtifactKind.OTHER.value,
        }
        assert transcript["session"]["metadata"]["artifacts"]["count"] == 2

        kept_eids = {ev["event_id"] for ev in transcript["semantic_events"]}
        assert "ev_mail_disc_acc" not in kept_eids
        assert "ev_mail_disc_upd" not in kept_eids
        assert "ev_input_disc_commit" not in kept_eids
        assert "ev_mail_keep_acc" in kept_eids
        assert "ev_mail_keep_upd" in kept_eids
        assert "rewind_discarded_backup.bak" not in json.dumps(transcript)
        assert REMOVED_MARKER not in json.dumps(transcript)

        written = write_records(app, sid, [sid])
        assert written["written"] is True
        capture_record = Path(written["records"][0]["path"]).read_text(encoding="utf-8")
        assert "rewind_discarded_backup.bak" not in capture_record
        assert REMOVED_MARKER not in capture_record

        # Durable store and append-only artifact registry stay untouched (audit intact).
        stored_sess = app.state.sessions.get(sid)
        assert stored_sess is not None
        assert "rewind_discarded_backup.bak" in stored_sess.metadata["artifacts"]["names"]
        assert stored_sess.metadata["artifacts"]["names"]["shared.txt"]["v"] == 2
        assert registry.get_by_artifact_id(backup_v1.artifact_id) is not None

        # 2. Native HTML export with snapshot filters workspace entries[], /files/read, and metadata.
        stale_session_wire = stored_sess.to_wire()
        snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "session": stale_session_wire,
            "workspace": {"id": wid, "root_path": str(ws_root)},
            "responses": {
                f"/v1/sessions/{sid}": {"status": 200, "json": stale_session_wire},
                f"/v1/workspaces/{wid}/files?include_hidden=true": {
                    "status": 200,
                    "json": {
                        "workspace_id": wid,
                        "entries": [
                            {"path": "report.csv", "type": "file", "internal": False},
                            {"path": "shared.txt", "type": "file", "internal": False},
                            {
                                "path": "rewind_discarded_backup.bak",
                                "type": "file",
                                "internal": False,
                            },
                            {
                                "path": "user_notes_backup.txt",
                                "type": "file",
                                "internal": False,
                            },
                            {
                                "path": f".clio\\tool-output\\{sid}\\call_1.stdout.txt",
                                "type": "file",
                                "internal": True,
                            },
                            {
                                "path": f".clio\\tool-output\\{sid}\\call_10.stdout.txt",
                                "type": "file",
                                "internal": True,
                            },
                            {
                                "path": f".clio\\tool-output\\{sid}\\call_1_kept_ref.txt",
                                "type": "file",
                                "internal": True,
                            },
                        ],
                    },
                },
                f"/v1/workspaces/{wid}/files/read?path=rewind_discarded_backup.bak": {
                    "status": 200,
                    "json": {"path": "rewind_discarded_backup.bak", "content": REMOVED_MARKER},
                },
                f"/v1/workspaces/{wid}/files/read?path=user_notes_backup.txt": {
                    "status": 200,
                    "json": {
                        "path": "user_notes_backup.txt",
                        "content": "legitimate user file with backup in name\n",
                    },
                },
            },
        }
        resp = client.post(
            f"/v1/sessions/{sid}/export",
            json={
                "mode": "transcript",
                "visual_review": {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot},
            },
        )
        assert resp.status_code == 200, resp.text
        html = resp.text
        decoded_pieces = {
            pid: raw.decode("utf-8", errors="ignore")
            for pid, raw in parse_pieces_from_html(html).items()
        }
        all_decoded = "\n".join(decoded_pieces.values())
        assert "rewind_discarded_backup.bak" not in html
        assert REMOVED_MARKER not in html
        for pid, text in decoded_pieces.items():
            assert "rewind_discarded_backup.bak" not in text, f"backup leaked into piece {pid}"
            assert REMOVED_MARKER not in text, f"marker leaked into piece {pid}"
            assert "call_1.stdout.txt" not in text, f"discarded spill leaked into piece {pid}"
            assert shared_v2.artifact_id not in text, f"discarded v2 leaked into piece {pid}"
        # Legitimate files, plus prefix-colliding retained spills (call_10.stdout.txt and
        # explicitly referenced call_1_kept_ref.txt), stay in workspace entries[].
        assert "user_notes_backup.txt" in all_decoded
        assert "report.csv" in all_decoded
        assert "shared.txt" in all_decoded
        assert shared_v1.artifact_id in all_decoded
        archive_index = json.loads(decoded_pieces["archive-index"])
        files_resp_entry = archive_index["snapshot"]["responses"][
            f"/v1/workspaces/{wid}/files?include_hidden=true"
        ]
        files_json = (
            files_resp_entry["json"]
            if "json" in files_resp_entry
            else json.loads(decoded_pieces[files_resp_entry["piece_json"]])
        )
        listed_paths = [e["path"] for e in files_json["entries"]]
        assert f".clio\\tool-output\\{sid}\\call_1.stdout.txt" not in listed_paths
        assert f".clio\\tool-output\\{sid}\\call_10.stdout.txt" in listed_paths
        assert f".clio\\tool-output\\{sid}\\call_1_kept_ref.txt" in listed_paths

        # 3. ZIP archive export also preserves call_10.stdout.txt and call_1_kept_ref.txt
        # while excluding discarded call_1.stdout.txt.
        zip_path, _ = build_archive_with_summary(app, transcript, "effects")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                assert f"tool-output/{sid}/call_1.stdout.txt" not in names
                assert f"tool-output/{sid}/call_10.stdout.txt" in names
                assert f"tool-output/{sid}/call_1_kept_ref.txt" in names
        finally:
            zip_path.unlink(missing_ok=True)

        # 4. Exact spill identity check: discarded call_1 matches call_1.stdout/stderr.txt only,
        # never call_10.stdout.txt or arbitrary substring filenames even without explicit refs.
        from clio_agent.gact.session_export_active import spill_filename_matches_discarded_call

        assert spill_filename_matches_discarded_call("call_1.stdout.txt", {"call_1"}) is True
        assert spill_filename_matches_discarded_call("call_1.stderr.txt", {"call_1"}) is True
        assert spill_filename_matches_discarded_call("call_10.stdout.txt", {"call_1"}) is False
        assert spill_filename_matches_discarded_call("call_1_kept_ref.txt", {"call_1"}) is False
        assert spill_filename_matches_discarded_call("sub/call_1.stdout.txt", {"call_1"}) is False


def test_stale_snapshot_replay_cold_start_filters_supplied_interactions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replaying a saved snapshot with stale /interactions rows scrubs them even on cold start."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "StaleReplayWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Stale Snapshot Replay", "workspace_id": wid}
        ).json()["id"]

        app.state.messages[sid] = [
            _msg(sid, "u_keep", "user", "keep", turn_id="t1", created_at="2026-07-01T21:00:00Z"),
            _msg(
                sid,
                "a_keep",
                "assistant",
                KEPT_BEFORE_MARKER,
                turn_id="t1",
                created_at="2026-07-01T21:00:10Z",
                call_id="call_keep",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t1",
                    user_mid="u_keep",
                    asst_id="a_keep",
                    call_id="call_keep",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T21:00:01Z",
                    ts_mid="2026-07-01T21:00:05Z",
                    ts_end="2026-07-01T21:00:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u_drop",
                    asst_id="a_drop",
                    call_id="call_drop",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T21:01:01Z",
                    ts_mid="2026-07-01T21:01:05Z",
                    ts_end="2026-07-01T21:01:10Z",
                ),
            ],
        )

        # Cold start: app.state.permissions is completely empty, so live restoration
        # cannot supply excluded_ids for the stale snapshot's permission rows.
        app.state.permissions.clear()

        kept_perm_row = {
            "id": "permission:perm_keep_live",
            "kind": "permission",
            "owner_session_id": sid,
            "status": "approved",
            "created_at": "2026-07-01T21:00:05Z",
            "payload": {
                "permission_id": "perm_keep_live",
                "tool_call": {
                    "call_id": "call_keep",
                    "tool_name": "run_python",
                    "input": {"code": KEPT_BEFORE_MARKER},
                },
            },
        }
        stale_perm_with_call = {
            "id": "permission:perm_drop_call",
            "kind": "permission",
            "owner_session_id": sid,
            "status": "approved",
            "created_at": "2026-07-01T21:01:05Z",
            "payload": {
                "permission_id": "perm_drop_call",
                "tool_call": {
                    "call_id": "call_drop",
                    "tool_name": "run_python",
                    "input": {"code": REMOVED_MARKER},
                },
            },
        }
        stale_perm_window_only = {
            "id": "permission:perm_drop_win",
            "kind": "permission",
            "owner_session_id": sid,
            "status": "approved",
            "created_at": "2026-07-01T21:01:06Z",
            "payload": {
                "permission_id": "perm_drop_win",
                "tool_call": {
                    "tool_name": "run_python",
                    "input": {"code": REMOVED_MARKER},
                },
            },
        }
        kept_question_row = {
            "id": "question:q_keep_snap",
            "kind": "question",
            "owner_session_id": sid,
            "task_id": "q_keep_snap",
            "status": "answered",
            "created_at": "2026-07-01T21:00:06Z",
            "payload": {"question_id": "q_keep_snap", "answer": "yes"},
        }
        stale_rows = [
            kept_perm_row,
            stale_perm_with_call,
            stale_perm_window_only,
            kept_question_row,
        ]
        snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "responses": {
                f"/v1/sessions/{sid}/interactions?include_recent_resolved=true": {
                    "status": 200,
                    "json": {"interactions": list(stale_rows), "total": len(stale_rows)},
                },
                f"/v1/sessions/{sid}/interactions?include_children=true&include_recent_resolved=true": {
                    "status": 200,
                    "json": {"interactions": list(stale_rows), "total": len(stale_rows)},
                },
            },
        }

        resp = client.post(
            f"/v1/sessions/{sid}/export",
            json={
                "mode": "transcript",
                "visual_review": {"javascript": "/*v*/", "stylesheet": "", "snapshot": snapshot},
            },
        )
        assert resp.status_code == 200, resp.text
        html = resp.text
        decoded_pieces = {
            pid: raw.decode("utf-8", errors="ignore")
            for pid, raw in parse_pieces_from_html(html).items()
        }
        all_decoded = "\n".join(decoded_pieces.values())
        assert REMOVED_MARKER not in html
        for pid, text in decoded_pieces.items():
            assert REMOVED_MARKER not in text, f"marker leaked into piece {pid}"
            assert "perm_drop_call" not in text, f"discarded permission leaked into piece {pid}"
            assert "perm_drop_win" not in text, f"window permission leaked into piece {pid}"
        assert "perm_keep_live" in all_decoded
        assert "q_keep_snap" in all_decoded


def test_fresh_and_stale_workspace_listing_drop_discarded_artifact_without_snapshot_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fresh live GET and stale snapshots drop discarded artifact files via WorkspaceStore."""
    from clio_agent.gact.artifacts.records import (
        ArtifactKind,
        Custody,
        EvidenceClass,
        IdentityEvidence,
        Mechanism,
    )

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    (ws_root / "notes.txt").write_text("user notes", encoding="utf-8")
    (ws_root / "subdir").mkdir()
    (ws_root / "subdir" / "keep.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    kept_art_file = ws_root / "report.md"
    kept_art_file.write_text("# Retained Report\n", encoding="utf-8")
    discarded_backup_file = ws_root / "post_edit_backup_8811.bak"
    discarded_backup_file.write_text("DISCARDED_BACKUP_BODY_8811", encoding="utf-8")

    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "LiveListingWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Backup Listing Rewind", "workspace_id": wid}
        ).json()["id"]

        # Confirm the real WorkspaceStore uses .list()/.get(), not .list_all().
        assert not hasattr(app.state.workspaces, "list_all")
        assert app.state.workspaces.get(wid) is not None

        registry = get_registry(app)
        kept_bytes = kept_art_file.read_bytes()
        disc_bytes = discarded_backup_file.read_bytes()
        registry.mint(
            workspace_id=wid,
            name="report.md",
            event_id="ev_art_keep_live",
            kind=ArtifactKind.DATASET,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=IdentityEvidence(
                evidence_class=EvidenceClass.HASHED_AT_USE,
                sha256=hashlib.sha256(kept_bytes).hexdigest(),
                size_bytes=len(kept_bytes),
            ),
            producer={"session_id": sid, "call_id": "call_keep_art", "tool": "create_artifact"},
            path=str(kept_art_file),
            created_at="2026-07-01T22:00:05Z",
            annotation="kept report",
            session_id=sid,
        )
        registry.mint(
            workspace_id=wid,
            name="post_edit_backup_8811.bak",
            event_id="ev_art_drop_live",
            kind=ArtifactKind.OTHER,
            custody=Custody.WORKSPACE_REFERENCED,
            mechanism=Mechanism.TOOL_SCHEMA,
            evidence=IdentityEvidence(
                evidence_class=EvidenceClass.HASHED_AT_USE,
                sha256=hashlib.sha256(disc_bytes).hexdigest(),
                size_bytes=len(disc_bytes),
            ),
            producer={"session_id": sid, "call_id": "call_drop_art", "tool": "create_artifact"},
            path=str(discarded_backup_file),
            created_at="2026-07-01T22:01:05Z",
            annotation="discarded backup",
            session_id=sid,
        )

        app.state.messages[sid] = [
            _msg(sid, "u1", "user", "keep", turn_id="t1", created_at="2026-07-01T22:00:00Z"),
            _msg(
                sid,
                "a1",
                "assistant",
                "Kept report",
                turn_id="t1",
                created_at="2026-07-01T22:00:10Z",
                call_id="call_keep_art",
                tool_name="create_artifact",
                code=KEPT_BEFORE_MARKER,
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t1",
                    user_mid="u1",
                    asst_id="a1",
                    call_id="call_keep_art",
                    code=KEPT_BEFORE_MARKER,
                    ts_start="2026-07-01T22:00:01Z",
                    ts_mid="2026-07-01T22:00:05Z",
                    ts_end="2026-07-01T22:00:10Z",
                ),
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u2",
                    asst_id="a2",
                    call_id="call_drop_art",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T22:01:01Z",
                    ts_mid="2026-07-01T22:01:05Z",
                    ts_end="2026-07-01T22:01:10Z",
                ),
            ],
        )

        # Fresh live GET responses directly from the server (no top-level workspace.root_path).
        live_files = client.get(f"/v1/workspaces/{wid}/files?include_hidden=true")
        assert live_files.status_code == 200
        live_read_kept = client.get(f"/v1/workspaces/{wid}/files/read?path=notes.txt")
        live_read_drop = client.get(
            f"/v1/workspaces/{wid}/files/read?path=post_edit_backup_8811.bak"
        )
        live_repo_map = client.get(f"/v1/workspaces/{wid}/repo_map")
        assert live_read_kept.status_code == 200
        assert live_read_drop.status_code == 200
        assert live_repo_map.status_code == 200

        fresh_snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "responses": {
                f"GET /v1/workspaces/{wid}/files?include_hidden=true": {
                    "status": 200,
                    "json": live_files.json(),
                },
                f"GET /v1/workspaces/{wid}/files/read?path=notes.txt": {
                    "status": 200,
                    "text": live_read_kept.text,
                },
                f"GET /v1/workspaces/{wid}/files/read?path=post_edit_backup_8811.bak": {
                    "status": 200,
                    "text": live_read_drop.text,
                },
                f"GET /v1/workspaces/{wid}/repo_map": {
                    "status": 200,
                    "json": live_repo_map.json(),
                },
            },
        }
        stale_snapshot = {
            "schema": "clio.visual-review-snapshot.v1",
            "responses": {
                f"/v1/workspaces/{wid}/files?include_hidden=true": {
                    "status": 200,
                    "json": {
                        "entries": [
                            {"path": "notes.txt", "type": "file"},
                            {"path": "subdir/keep.csv", "type": "file"},
                            {"path": "report.md", "type": "file"},
                            {"path": "post_edit_backup_8811.bak", "type": "file"},
                        ],
                        "truncated": False,
                    },
                },
                f"/v1/workspaces/{wid}/files/read?path=post_edit_backup_8811.bak": {
                    "status": 200,
                    "json": {
                        "path": "post_edit_backup_8811.bak",
                        "content": "DISCARDED_BACKUP_BODY_8811",
                    },
                },
            },
        }

        for label, snap in (("fresh", fresh_snapshot), ("stale", stale_snapshot)):
            resp = client.post(
                f"/v1/sessions/{sid}/export",
                json={
                    "mode": "transcript",
                    "visual_review": {"javascript": "/*v*/", "stylesheet": "", "snapshot": snap},
                },
            )
            assert resp.status_code == 200, f"{label}: {resp.text}"
            pieces = {
                pid: raw.decode("utf-8", errors="ignore")
                for pid, raw in parse_pieces_from_html(resp.text).items()
            }
            all_decoded = "\n".join(pieces.values())
            assert "post_edit_backup_8811.bak" not in resp.text, label
            assert "post_edit_backup_8811.bak" not in all_decoded, label
            assert "DISCARDED_BACKUP_BODY_8811" not in all_decoded, label
            assert "notes.txt" in all_decoded, label
            assert "keep.csv" in all_decoded, label
            assert "report.md" in all_decoded, label


def test_unreferenced_pre_edit_spill_excluded_with_safe_omission_diagnostic_distinct_from_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Audit-only spills on rewound branches stay excluded with a filename-free omission count."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "SpillOmissionWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Audit Spill Rewind", "workspace_id": wid}
        ).json()["id"]

        spill_dir = spill_directory(ws_root, session_id=sid)
        spill_dir.mkdir(parents=True, exist_ok=True)
        kept_spill = spill_dir / "call_keep_spill.stdout.txt"
        kept_spill.write_text("RETAINED_SPILL_DATA_4411", encoding="utf-8")
        discarded_spill = spill_dir / "call_drop_spill.stdout.txt"
        discarded_spill.write_text("PROVEN_DISCARDED_SPILL_5522", encoding="utf-8")
        audit_only_spill = spill_dir / "audit_only_unreferenced_6633.txt"
        audit_only_spill.write_text("AUDIT_ONLY_SPILL_BODY_6633", encoding="utf-8")

        app.state.messages[sid] = [
            _msg(sid, "u1", "user", "run", turn_id="t1", created_at="2026-07-01T23:00:00Z"),
            _msg(
                sid,
                "a1",
                "assistant",
                "done",
                turn_id="t1",
                created_at="2026-07-01T23:00:10Z",
                call_id="call_keep_spill",
                tool_name="run_shell",
                code=KEPT_BEFORE_MARKER,
                spill_path=str(kept_spill),
            ),
        ]
        _write_trace(
            app,
            sid,
            [
                {
                    "event_id": "ev_t1_s",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T23:00:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "subject": {"message_id": "u1"},
                    "payload": {},
                },
                {
                    "event_id": "ev_t1_c",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T23:00:05Z",
                    "event_type": "tool.call.completed",
                    "status": "completed",
                    "subject": {"call_id": "call_keep_spill", "tool": "run_shell"},
                    "payload": {
                        "call_id": "call_keep_spill",
                        "tool": "run_shell",
                        "result": {
                            "stdout": KEPT_BEFORE_MARKER,
                            "stdout_spill": {"status": "spilled", "path": str(kept_spill)},
                        },
                    },
                },
                # Audit-only reference in arc.op segments_written must NOT confer export ownership.
                {
                    "event_id": "ev_t1_arc",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T23:00:06Z",
                    "event_type": "arc.op",
                    "status": "completed",
                    "subject": {},
                    "payload": {
                        "segments_written": [
                            {
                                "content": {
                                    "text": f"saw {audit_only_spill.name} in prompt audit",
                                }
                            }
                        ]
                    },
                },
                {
                    "event_id": "ev_t1_e",
                    "session_id": sid,
                    "turn_id": "t1",
                    "occurred_at": "2026-07-01T23:00:10Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "subject": {"message_id": "a1"},
                    "payload": {"final_message": {"id": "a1"}},
                },
                *_occurred_at_turn_events(
                    sid,
                    turn_id="t2",
                    user_mid="u2",
                    asst_id="a2",
                    call_id="call_drop_spill",
                    code=REMOVED_MARKER,
                    ts_start="2026-07-01T23:01:01Z",
                    ts_mid="2026-07-01T23:01:05Z",
                    ts_end="2026-07-01T23:01:10Z",
                ),
            ],
        )

        transcript = build_transcript(app, sid)
        zip_path, _ = build_archive_with_summary(app, transcript, "full")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = zf.namelist()
                assert any(n.endswith("call_keep_spill.stdout.txt") for n in names)
                assert not any("call_drop_spill.stdout.txt" in n for n in names)
                assert not any("audit_only_unreferenced_6633.txt" in n for n in names)
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                omissions = manifest["omissions"]
                unref = [
                    o
                    for o in omissions
                    if o.get("reason") == "tool_output_unreferenced_on_rewound_branch"
                ]
                assert unref == [
                    {
                        "session_id": sid,
                        "store": "tool-output",
                        "reason": "tool_output_unreferenced_on_rewound_branch",
                        "count": 1,
                    }
                ]
                omissions_text = json.dumps(omissions)
                assert "audit_only_unreferenced_6633.txt" not in omissions_text
                assert "call_drop_spill.stdout.txt" not in omissions_text
                assert "AUDIT_ONLY_SPILL_BODY_6633" not in omissions_text
                assert "PROVEN_DISCARDED_SPILL_5522" not in omissions_text
        finally:
            zip_path.unlink(missing_ok=True)

        # Native HTML export also keeps the unreferenced spill excluded and reports the same
        # safe, filename-free omission diagnostic in archive-index.
        html_resp = client.post(
            f"/v1/sessions/{sid}/export",
            json={
                "mode": "transcript",
                "visual_review": {
                    "javascript": "/*v*/",
                    "stylesheet": "",
                    "snapshot": {"schema": "clio.visual-review-snapshot.v1", "responses": {}},
                },
            },
        )
        assert html_resp.status_code == 200, html_resp.text
        html_pieces = parse_pieces_from_html(html_resp.text)
        archive_index = json.loads(html_pieces["archive-index"].decode("utf-8"))
        html_omissions = archive_index["manifest"]["omissions"]
        assert [
            o
            for o in html_omissions
            if o.get("reason") == "tool_output_unreferenced_on_rewound_branch"
        ] == [
            {
                "session_id": sid,
                "store": "tool-output",
                "reason": "tool_output_unreferenced_on_rewound_branch",
                "count": 1,
            }
        ]
        assert "audit_only_unreferenced_6633.txt" not in json.dumps(html_omissions)
        assert "call_drop_spill.stdout.txt" not in json.dumps(html_omissions)
        assert "AUDIT_ONLY_SPILL_BODY_6633" not in html_resp.text
        assert "PROVEN_DISCARDED_SPILL_5522" not in html_resp.text
        for pid, raw in html_pieces.items():
            decoded = raw.decode("utf-8", errors="ignore")
            assert "AUDIT_ONLY_SPILL_BODY_6633" not in decoded, pid
            assert "PROVEN_DISCARDED_SPILL_5522" not in decoded, pid
            assert "call_drop_spill.stdout.txt" not in decoded, pid
            if not pid.startswith("raw-events-"):
                assert "audit_only_unreferenced_6633.txt" not in decoded, pid


def test_rewind_excludes_discarded_science_log_entries_from_live_reads_capture_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rewound science-log entries and excluded children vanish from live reads, /capture, and export."""
    from clio_agent.gact.science_log.store import science_log

    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))

    ws_root = tmp_path / "workspace"
    ws_root.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)

    with TestClient(app) as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "ScienceRewindWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Science Rewind", "workspace_id": wid}
        ).json()["id"]
        child_sid = client.post(
            "/v1/sessions",
            json={"title": "Discarded Study Child", "workspace_id": wid, "parent_session_id": sid},
        ).json()["id"]

        _record_task_snapshot(app, handle="root_sci", sid=sid, kind="Session")
        _record_task_snapshot(
            app,
            handle="child_sci",
            sid=child_sid,
            kind="Subagent",
            parent_handle="root_sci",
            parent_turn_id="u_drop",
        )

        log = science_log(app)
        q = log.write(
            sid,
            "question",
            {"statement": f"Compare retained metrics {KEPT_BEFORE_MARKER}"},
            [],
            "call_q_keep",
        )
        h_drop = log.write(
            sid,
            "hypothesis",
            {
                "claim": f"Speculative drift {REMOVED_MARKER}",
                "refuting_prediction": "Reference calibration rules it out.",
            },
            [{"relation": "question", "to": q["id"]}],
            "call_h_drop",
        )
        log.set_status(sid, h_drop["id"], "refuted", f"Note on {REMOVED_MARKER}", "call_s_drop")
        log.write(
            child_sid,
            "hypothesis",
            {
                "claim": f"Discarded child claim {REMOVED_MARKER}",
                "refuting_prediction": "Child refutation.",
            },
            [{"relation": "question", "to": q["id"]}],
            "call_child_h",
        )

        app.state.gact_deps.replace_session_messages(
            app,
            sid,
            [
                _msg(
                    sid,
                    "u_keep",
                    "user",
                    "keep turn",
                    turn_id="u_keep",
                    created_at="2026-07-01T13:00:00Z",
                ),
                _msg(
                    sid,
                    "a_keep",
                    "assistant",
                    KEPT_BEFORE_MARKER,
                    turn_id="u_keep",
                    created_at="2026-07-01T13:00:05Z",
                    call_id="call_q_keep",
                    code=KEPT_BEFORE_MARKER,
                ),
                _msg(
                    sid,
                    "u_drop",
                    "user",
                    f"drop turn {REMOVED_MARKER}",
                    turn_id="u_drop",
                    created_at="2026-07-01T13:01:00Z",
                ),
                _msg(
                    sid,
                    "a_drop",
                    "assistant",
                    REMOVED_MARKER,
                    turn_id="u_drop",
                    created_at="2026-07-01T13:01:05Z",
                    call_id="call_h_drop",
                    code=REMOVED_MARKER,
                ),
            ],
        )

        # Capture a pre-rewind visual-review snapshot containing the dropped hypothesis.
        pre_rewind_log = client.get(f"/v1/sessions/{sid}/science-log").json()
        assert REMOVED_MARKER in json.dumps(pre_rewind_log)

        rewind = client.post(
            f"/v1/sessions/{sid}/rewind", json={"message_id": "u_drop", "include_target": True}
        )
        assert rewind.status_code == 200

        # 1. Live GET /science-log and ScienceLog.study_entries drop the rewound hypothesis
        #    and its dependent status change while keeping the retained question.
        live_log = client.get(f"/v1/sessions/{sid}/science-log").json()
        assert live_log["in_study"] is True
        live_ids = {entry["id"] for entry in live_log["entries"]}
        assert q["id"] in live_ids
        assert h_drop["id"] not in live_ids
        assert all(e["id"] != h_drop["id"] for e in log.study_entries(q["study"]))

        # 2. /capture write_records excludes both the rewound entry and the discarded child branch.
        written = write_records(app, sid, [sid])
        assert written["written"] is True
        rec_path = Path(written["records"][0]["path"])
        rec_text = rec_path.read_text(encoding="utf-8")
        assert KEPT_BEFORE_MARKER in rec_text
        assert REMOVED_MARKER not in rec_text
        rec_data = json.loads(rec_text)
        assert [e["id"] for e in rec_data["science_log"]["entries"]] == [q["id"]]
        assert [b["session_id"] for b in rec_data["science_log"]["branches"]] == [sid]

        # 3. HTML export refreshes direct /science-log snapshots against the active branch.
        review = {
            "javascript": "/*v*/",
            "stylesheet": "",
            "snapshot": {
                "schema": "clio.visual-review-snapshot.v1",
                "responses": {f"GET /v1/sessions/{sid}/science-log": {"json": pre_rewind_log}},
            },
        }
        html_resp = client.post(
            f"/v1/sessions/{sid}/export",
            json={"mode": "transcript", "visual_review": review},
        )
        assert html_resp.status_code == 200, html_resp.text
        assert REMOVED_MARKER not in html_resp.text
        assert KEPT_BEFORE_MARKER in html_resp.text
