"""Contract tests for session export when recorded artifacts or inputs change on disk (#1921)."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.cas import ingest_identity
from clio_agent.gact.artifacts.records import ArtifactKind, Custody, IdentityEvidence, Mechanism
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend
from clio_agent.gact.types import Message


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_trace(app: Any, sid: str, events: list[dict[str, Any]]) -> None:
    backend = getattr(app.state, "semantic_trace_backend", None)
    roots = list(getattr(backend, "replay_paths", ()))
    if not roots and isinstance(backend, FileSemanticTraceBackend):
        roots = [backend.path]
    assert roots, "semantic_trace_backend has no durable replay root"
    path = Path(roots[0]) / f"{sid}.semantic.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(ev) for ev in events) + "\n", encoding="utf-8")


def _msg(
    sid: str,
    mid: str,
    role: str,
    text: str,
    *,
    turn_id: str,
    ts: str,
    extra_parts: list[dict[str, Any]] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Message:
    parts: list[dict[str, Any]] = [{"id": f"{mid}_t", "type": "text", "text": text}]
    if extra_parts:
        parts.extend(extra_parts)
    return Message.model_validate(
        {
            "id": mid,
            "session_id": sid,
            "turn_id": turn_id,
            "role": role,
            "created_at": ts,
            "updated_at": ts,
            "parts": parts,
            "metadata": metadata or {},
        }
    )


def _fs_read_turn(
    sid: str,
    *,
    turn_id: str,
    asst_id: str,
    call_id: str,
    file_path: Path,
    content: str,
    ts_start: str,
    ts_end: str,
) -> tuple[list[Message], list[dict[str, Any]]]:
    payload = content.encode("utf-8")
    structured = {
        "path": str(file_path),
        "content": content,
        "size_bytes": len(payload),
        "truncated": False,
    }
    tool_entry = {
        "call_id": call_id,
        "tool": "fs_read_file",
        "args": {"path": str(file_path)},
        "result": {"structuredContent": structured},
    }
    messages = [
        _msg(sid, turn_id, "user", f"read {file_path.name}", turn_id=turn_id, ts=ts_start),
        _msg(
            sid,
            asst_id,
            "assistant",
            f"Read {file_path.name}",
            turn_id=turn_id,
            ts=ts_end,
            extra_parts=[
                {
                    "id": f"{asst_id}_tc",
                    "type": "tool_call",
                    "call_id": call_id,
                    "tool_name": "fs_read_file",
                    "input": {"path": str(file_path)},
                    "status": "completed",
                },
                {
                    "id": f"{asst_id}_tr",
                    "type": "tool_result",
                    "call_id": call_id,
                    "tool_name": "fs_read_file",
                    "content": [{"type": "text", "text": content}],
                    "structured_content": structured,
                },
            ],
            metadata={"tools_called": [tool_entry]},
        ),
    ]
    events = [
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
            "subject": {"call_id": call_id, "tool": "fs_read_file"},
            "payload": {
                "call_id": call_id,
                "tool": "fs_read_file",
                "args": {"path": str(file_path)},
            },
        },
        {
            "event_id": f"ev_{turn_id}_tc_end",
            "session_id": sid,
            "turn_id": turn_id,
            "ts": ts_end,
            "event_type": "tool.call.completed",
            "status": "completed",
            "subject": {"call_id": call_id, "tool": "fs_read_file"},
            "payload": {
                "call_id": call_id,
                "tool": "fs_read_file",
                "result": {"structuredContent": structured},
            },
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
                    "parts": [{"id": f"{asst_id}_p", "type": "text", "text": "done"}],
                    "metadata": {"tools_called": [tool_entry]},
                },
            },
        },
    ]
    return messages, events


def _mint(
    reg: Any,
    *,
    wid: str,
    sid: str,
    path: Path,
    raw: bytes,
    custody: Custody,
    event_id: str,
    call_id: str,
    tool: str = "fs_write_file",
    kind: ArtifactKind = ArtifactKind.OTHER,
    created_at: str = "2026-07-01T10:00:00Z",
) -> str:
    minted = reg.mint(
        workspace_id=wid,
        name=path.name,
        event_id=event_id,
        kind=kind,
        custody=custody,
        mechanism=Mechanism.HARNESS,
        evidence=IdentityEvidence.hashed_at_use(sha256=_sha(raw), size_bytes=len(raw)),
        producer={"session_id": sid, "call_id": call_id, "tool": tool},
        path=str(path),
        created_at=created_at,
        annotation=path.name,
        session_id=sid,
    )
    return str(minted.version.artifact_id)


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLIO_BROWSER_PREPARE_AT_START", "0")
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    return build_app(sessions_path=tmp_path / "sessions.json", agent=None), ws_root


def test_effects_and_full_export_changed_and_missing_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Later edits or deletions never abort export, leak stray ZIP entries, or mislabel bytes."""
    app, ws_root = _setup_env(tmp_path, monkeypatch)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "ExportWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Changed Files", "workspace_id": wid}
        ).json()["id"]
        reg = get_registry(app)

        # Artifacts: unbacked changed, CAS-backed, referenced-with-CAS, read-receipt, deleted.
        art_changed, v1_changed, v2_changed = (
            ws_root / "changed_report.csv",
            b"step,val\n1,100\n",
            b"step,val\n1,999_OVERWRITTEN\n",
        )
        art_changed.write_bytes(v1_changed)
        aid_changed = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=art_changed,
            raw=v1_changed,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_a1",
            call_id="call_changed",
            kind=ArtifactKind.DATASET,
        )

        art_cas, v1_cas, v2_cas = ws_root / "cas_report.csv", b"cas,v1\n1,42\n", b"cas,v2\n1,84\n"
        art_cas.write_bytes(v1_cas)
        ingest_identity(art_cas, workspace_root=ws_root)
        aid_cas = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=art_cas,
            raw=v1_cas,
            custody=Custody.CAS,
            event_id="ev_a2",
            call_id="call_cas",
            kind=ArtifactKind.DATASET,
        )

        art_ref_cas, v1_ref, v2_ref = (
            ws_root / "ref_in_cas.txt",
            b"authentic-ref-v1\n",
            b"mutated-ref-v2\n",
        )
        art_ref_cas.write_bytes(v1_ref)
        ingest_identity(art_ref_cas, workspace_root=ws_root)
        aid_ref_cas = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=art_ref_cas,
            raw=v1_ref,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_a3",
            call_id="call_ref_cas",
        )

        art_read, v1_read_txt, v2_read = (
            ws_root / "read_notes.txt",
            "recorded-read-v1-authentic\n",
            b"mutated-notes-v2\n",
        )
        v1_read = v1_read_txt.encode("utf-8")
        art_read.write_bytes(v1_read)
        aid_read = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=art_read,
            raw=v1_read,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_a4",
            call_id="call_read_art",
            tool="fs_read_file",
        )

        art_missing, v1_missing = ws_root / "deleted_artifact.csv", b"gone,1\n"
        aid_missing = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=art_missing,
            raw=v1_missing,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_a5",
            call_id="call_missing",
            kind=ArtifactKind.DATASET,
        )

        # Consumed inputs: changed unbacked, changed+CAS, changed+read, missing hashed, missing ctx.
        inp_changed, inp_v1, inp_v2 = ws_root / "input_changed.csv", b"x\n10\n", b"x\n99_EDITED\n"
        inp_changed.write_bytes(inp_v1)

        inp_cas, inp_cas_v1, inp_cas_v2 = ws_root / "input_cas.csv", b"k\n7\n", b"k\n77_EDITED\n"
        inp_cas.write_bytes(inp_cas_v1)
        ingest_identity(inp_cas, workspace_root=ws_root)

        inp_read, inp_read_txt, inp_read_v2 = (
            ws_root / "input_read.txt",
            "input-read-v1-authentic\n",
            b"input-read-v2-edited\n",
        )
        inp_read_v1 = inp_read_txt.encode("utf-8")
        inp_read.write_bytes(inp_read_v1)

        inp_missing, inp_missing_v1 = ws_root / "input_missing.csv", b"missing-input-v1\n"
        ctx_missing = ws_root / "context_missing.md"

        reg.fold_transform_recorded(
            {
                "event_id": "ev_tr_inputs",
                "call_id": "call_changed",
                "session_id": sid,
                "workspace_id": wid,
                "instrument": {"tool": "run_python"},
                "used": [
                    {
                        "role": "used",
                        "evidence": "hash-pair",
                        "path": str(p),
                        "sha256": _sha(raw),
                    }
                    for p, raw in (
                        (inp_changed, inp_v1),
                        (inp_cas, inp_cas_v1),
                        (inp_read, inp_read_v1),
                        (inp_missing, inp_missing_v1),
                    )
                ],
                "generated": [
                    {
                        "role": "generated",
                        "evidence": "hash-pair",
                        "artifact_id": aid_changed,
                        "path": str(art_changed),
                        "sha256": _sha(v1_changed),
                    }
                ],
            }
        )

        m1, e1 = _fs_read_turn(
            sid,
            turn_id="msg_u1",
            asst_id="msg_a1",
            call_id="call_read_art",
            file_path=art_read,
            content=v1_read_txt,
            ts_start="2026-07-01T10:00:01Z",
            ts_end="2026-07-01T10:00:02Z",
        )
        m2, e2 = _fs_read_turn(
            sid,
            turn_id="msg_u2",
            asst_id="msg_a2",
            call_id="call_read_inp",
            file_path=inp_read,
            content=inp_read_txt,
            ts_start="2026-07-01T10:00:03Z",
            ts_end="2026-07-01T10:00:04Z",
        )
        app.state.messages[sid] = [*m1, *m2]
        app.state.context_files[sid] = {
            str(ctx_missing): {"path": str(ctx_missing), "mode": "read"}
        }
        _write_trace(app, sid, [*e1, *e2])

        # Overwrite workspace files after recording.
        for path, new_bytes in (
            (art_changed, v2_changed),
            (art_cas, v2_cas),
            (art_ref_cas, v2_ref),
            (art_read, v2_read),
            (inp_changed, inp_v2),
            (inp_cas, inp_cas_v2),
            (inp_read, inp_read_v2),
        ):
            path.write_bytes(new_bytes)

        for mode in ("effects", "full"):
            resp = client.get(f"/v1/sessions/{sid}/export", params={"mode": mode})
            assert resp.status_code == 200, f"{mode}: {resp.status_code} {resp.text}"
            with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
                names = set(zf.namelist())
                manifest = json.loads(zf.read("manifest.json"))
                by_id = {row["artifact_id"]: row for row in manifest["artifacts"]}
                omissions = manifest["omissions"]

                # Every manifest file entry matches its actual ZIP bytes and SHA-256.
                for entry in manifest["files"]:
                    raw = zf.read(entry["archive_path"])
                    assert len(raw) == entry["bytes"]
                    assert _sha(raw) == entry["sha256"]

                # Unbacked changed artifact: omitted with identity + both digests, no stray entry.
                assert by_id[aid_changed]["archive_path"] is None
                assert not any(n.startswith(f"effects/{aid_changed}/") for n in names)
                assert not any(
                    f["archive_path"].startswith(f"effects/{aid_changed}/")
                    for f in manifest["files"]
                )
                om_art = [
                    o
                    for o in omissions
                    if o.get("artifact_id") == aid_changed
                    and o.get("reason") == "recorded_bytes_changed"
                ]
                assert len(om_art) == 1
                assert om_art[0]["name"] == "changed_report.csv"
                assert om_art[0]["workspace_id"] == wid
                assert om_art[0]["path"] == str(art_changed.resolve())
                assert om_art[0]["expected_sha256"] == _sha(v1_changed)
                assert om_art[0]["actual_sha256"] == _sha(v2_changed)

                # Authentic v1 bytes recovered from CAS, workspace_cas, and recorded_tool_read.
                assert zf.read(by_id[aid_cas]["archive_path"]) == v1_cas
                assert zf.read(by_id[aid_ref_cas]["archive_path"]) == v1_ref
                assert by_id[aid_ref_cas]["byte_source"] == "workspace_cas"
                assert zf.read(by_id[aid_read]["archive_path"]) == v1_read
                assert by_id[aid_read]["byte_source"] == "recorded_tool_read"

                # Missing artifact: explicit omission, no stray entry.
                assert by_id[aid_missing]["archive_path"] is None
                assert not any(n.startswith(f"effects/{aid_missing}/") for n in names)
                om_miss = [
                    o
                    for o in omissions
                    if o.get("artifact_id") == aid_missing
                    and o.get("reason") == "recorded_bytes_unavailable"
                ]
                assert len(om_miss) == 1
                assert om_miss[0]["expected_sha256"] == _sha(v1_missing)

                # Changed unbacked input: explicit omission with both hashes, no stray entry.
                assert not any(
                    n.startswith("effects/inputs/") and n.endswith("/input_changed.csv")
                    for n in names
                )
                om_inp = [
                    o
                    for o in omissions
                    if o.get("path") == str(inp_changed)
                    and o.get("reason") == "consumed_input_changed"
                ]
                assert len(om_inp) == 1
                assert om_inp[0]["expected_sha256"] == _sha(inp_v1)
                assert om_inp[0]["actual_sha256"] == _sha(inp_v2)

                # Inputs backed by CAS or active fs_read_file recover authentic v1 bytes.
                inp_cas_f = [f for f in manifest["files"] if f.get("source_path") == str(inp_cas)]
                assert len(inp_cas_f) == 1 and zf.read(inp_cas_f[0]["archive_path"]) == inp_cas_v1
                assert inp_cas_f[0]["byte_source"] == "workspace_cas"

                inp_read_f = [f for f in manifest["files"] if f.get("source_path") == str(inp_read)]
                assert len(inp_read_f) == 1
                assert zf.read(inp_read_f[0]["archive_path"]) == inp_read_v1
                assert inp_read_f[0]["byte_source"] == "recorded_tool_read"

                # Missing hashed and unhashed inputs omitted cleanly.
                assert any(
                    o.get("path") == str(inp_missing)
                    and o.get("reason") == "consumed_input_unavailable"
                    and o.get("expected_sha256") == _sha(inp_missing_v1)
                    for o in omissions
                )
                assert any(
                    o.get("path") == str(ctx_missing)
                    and o.get("reason") == "consumed_input_unavailable"
                    for o in omissions
                )

                # Full workspace snapshot stores current v2 bytes separately from effects/.
                ws_prefix = f"workspace/{wid}/0"
                if mode == "full":
                    assert zf.read(f"{ws_prefix}/changed_report.csv") == v2_changed
                    assert zf.read(f"{ws_prefix}/cas_report.csv") == v2_cas
                    assert zf.read(f"{ws_prefix}/input_changed.csv") == inp_v2
                else:
                    assert not any(n.startswith("workspace/") for n in names)

        # Genuine prepared-download HTTP flow returns matching ZIP and enforces single-use ticket.
        ticket_resp = client.post(
            f"/v1/sessions/{sid}/export-download",
            json={
                "mode": "effects",
                "visual_review": {"javascript": "/*review*/", "stylesheet": "", "snapshot": {}},
            },
        )
        assert ticket_resp.status_code == 200
        download_path = ticket_resp.json()["download_path"]
        dl = client.get(download_path)
        assert dl.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl.content), "r") as zf:
            t_manifest = json.loads(zf.read("manifest.json"))
            assert any(
                o.get("artifact_id") == aid_changed and o.get("reason") == "recorded_bytes_changed"
                for o in t_manifest["omissions"]
            )
        assert client.get(download_path).status_code == 404


def test_export_preserves_redaction_and_excludes_rewound_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redaction applies to recovered bytes; rewound turns and reads never leak into export."""
    app, ws_root = _setup_env(tmp_path, monkeypatch)
    secret = (
        "Synthetic confidential calibration coefficient delta-nine-seven-four "
        "measured across chamber alpha during baseline validation run."
    )
    rewound_marker = "SYNTHETIC_REWOUND_BRANCH_SECRET_8842"

    with TestClient(app, base_url="http://127.0.0.1") as client:
        wid = client.post(
            "/v1/workspaces", json={"name": "RedactRewindWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Redact And Rewind", "workspace_id": wid}
        ).json()["id"]
        reg = get_registry(app)

        src_doc = ws_root / "source_brief.txt"
        src_doc.write_text(f"Header.\n\n{secret}\n\nClosing.\n", encoding="utf-8")

        # Extensionless CAS blob backing a .txt artifact + active unbacked changed .txt artifact.
        cas_note = ws_root / "excerpt.txt"
        cas_v1 = f"Recorded excerpt:\n{secret}\n".encode()
        cas_v2 = f"Edited workspace excerpt:\n{secret}\n".encode()
        cas_note.write_bytes(cas_v1)
        ingest_identity(cas_note, workspace_root=ws_root)
        aid_cas = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=cas_note,
            raw=cas_v1,
            custody=Custody.CAS,
            event_id="ev_cas",
            call_id="call_kept",
        )

        changed_note = ws_root / "changed_note.txt"
        changed_v1 = f"Historical note:\n{secret}\n".encode()
        changed_v2 = f"Current edited note:\n{secret}\n".encode()
        changed_note.write_bytes(changed_v1)
        aid_changed = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=changed_note,
            raw=changed_v1,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_changed",
            call_id="call_kept",
        )

        # Discarded (rewound) Turn 2 read rewound_file (v1) and minted a rewound artifact.
        # Active Turn 3 later cites rewound_file at sha(v1) after disk moved to v2:
        # the discarded Turn 2 fs_read_file receipt MUST NOT leak v1 into the export.
        rewound_file = ws_root / "rewound_artifact.txt"
        rewound_v1_txt = f"rewound-v1-{rewound_marker}\n"
        rewound_v1 = rewound_v1_txt.encode("utf-8")
        rewound_file.write_bytes(rewound_v1)
        aid_rewound = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=rewound_file,
            raw=rewound_v1,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_rewound",
            call_id="call_rewound",
            tool="fs_read_file",
            created_at="2026-07-01T10:02:02Z",
        )
        reg.fold_transform_recorded(
            {
                "event_id": "ev_tr_active_ref",
                "call_id": "call_kept_after",
                "session_id": sid,
                "workspace_id": wid,
                "instrument": {"tool": "run_python"},
                "used": [
                    {
                        "role": "used",
                        "evidence": "hash-pair",
                        "path": str(rewound_file),
                        "sha256": _sha(rewound_v1),
                    }
                ],
                "generated": [],
            }
        )

        # Active ledger keeps Turn 1 and Turn 3; Turn 2 (call_rewound) exists only in raw trace.
        m_u1 = _msg(
            sid,
            "msg_u1",
            "user",
            "summarize source_brief.txt",
            turn_id="msg_u1",
            ts="2026-07-01T10:00:00Z",
            extra_parts=[
                {
                    "id": "u1_rl",
                    "type": "resource_link",
                    "name": "source_brief.txt",
                    "uri": str(src_doc),
                }
            ],
        )
        m_a1 = _msg(
            sid,
            "msg_a1",
            "assistant",
            "wrote notes",
            turn_id="msg_u1",
            ts="2026-07-01T10:00:10Z",
            extra_parts=[
                {
                    "id": "a1_tc",
                    "type": "tool_call",
                    "call_id": "call_kept",
                    "tool_name": "fs_write_file",
                    "input": {"path": str(cas_note)},
                    "status": "completed",
                },
                {
                    "id": "a1_tr",
                    "type": "tool_result",
                    "call_id": "call_kept",
                    "tool_name": "fs_write_file",
                    "content": [{"type": "text", "text": "ok"}],
                },
            ],
            metadata={"tools_called": [{"call_id": "call_kept", "tool": "fs_write_file"}]},
        )
        m_u3 = _msg(sid, "msg_u3", "user", "follow-up", turn_id="msg_u3", ts="2026-07-01T10:05:00Z")
        m_a3 = _msg(
            sid,
            "msg_a3",
            "assistant",
            "checked",
            turn_id="msg_u3",
            ts="2026-07-01T10:05:10Z",
            extra_parts=[
                {
                    "id": "a3_tc",
                    "type": "tool_call",
                    "call_id": "call_kept_after",
                    "tool_name": "run_python",
                    "input": {"code": "pass"},
                    "status": "completed",
                },
                {
                    "id": "a3_tr",
                    "type": "tool_result",
                    "call_id": "call_kept_after",
                    "tool_name": "run_python",
                    "content": [{"type": "text", "text": "ok"}],
                },
            ],
            metadata={"tools_called": [{"call_id": "call_kept_after", "tool": "run_python"}]},
        )
        _, rewound_events = _fs_read_turn(
            sid,
            turn_id="msg_u2",
            asst_id="msg_a2",
            call_id="call_rewound",
            file_path=rewound_file,
            content=rewound_v1_txt,
            ts_start="2026-07-01T10:02:01Z",
            ts_end="2026-07-01T10:02:10Z",
        )
        app.state.messages[sid] = [m_u1, m_a1, m_u3, m_a3]
        app.state.context_files[sid] = {str(src_doc): {"path": str(src_doc), "mode": "read"}}
        _write_trace(
            app,
            sid,
            [
                {
                    "event_id": "ev_u1_s",
                    "session_id": sid,
                    "turn_id": "msg_u1",
                    "ts": "2026-07-01T10:00:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "payload": {"user_message_id": "msg_u1"},
                },
                {
                    "event_id": "ev_u1_e",
                    "session_id": sid,
                    "turn_id": "msg_u1",
                    "ts": "2026-07-01T10:00:10Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "subject": {"message_id": "msg_a1"},
                    "payload": {"message_id": "msg_a1"},
                },
                *rewound_events,
                {
                    "event_id": "ev_u3_s",
                    "session_id": sid,
                    "turn_id": "msg_u3",
                    "ts": "2026-07-01T10:05:01Z",
                    "event_type": "turn.started",
                    "status": "running",
                    "payload": {"user_message_id": "msg_u3"},
                },
                {
                    "event_id": "ev_u3_e",
                    "session_id": sid,
                    "turn_id": "msg_u3",
                    "ts": "2026-07-01T10:05:10Z",
                    "event_type": "turn.completed",
                    "status": "completed",
                    "subject": {"message_id": "msg_a3"},
                    "payload": {"message_id": "msg_a3"},
                },
            ],
        )

        cas_note.write_bytes(cas_v2)
        changed_note.write_bytes(changed_v2)
        rewound_file.write_bytes(b"rewound-file-mutated-v2\n")

        resp = client.get(
            f"/v1/sessions/{sid}/export",
            params={"mode": "full", "omit_document_content": "true"},
        )
        assert resp.status_code == 200, f"redacted full export failed: {resp.text}"
        with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
            names = set(zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            by_id = {row["artifact_id"]: row for row in manifest["artifacts"]}

            # Recovered extensionless CAS .txt blob is redacted using its logical .txt suffix.
            cas_path = by_id[aid_cas]["archive_path"]
            assert cas_path is not None
            cas_text = zf.read(cas_path).decode("utf-8")
            assert "Recorded excerpt:" in cas_text and secret not in cas_text
            assert next(f for f in manifest["files"] if f["archive_path"] == cas_path)["redacted"]

            # Unbacked changed artifact omitted; workspace copy of edited file still redacted.
            assert by_id[aid_changed]["archive_path"] is None
            assert not any(n.startswith(f"effects/{aid_changed}/") for n in names)
            ws_text = zf.read(f"workspace/{wid}/0/changed_note.txt").decode("utf-8")
            assert "Current edited note:" in ws_text and secret not in ws_text

            # Rewound artifact excluded AND discarded Turn 2 fs_read_file never leaks v1 bytes.
            assert aid_rewound not in by_id
            assert not any(n.startswith(f"effects/{aid_rewound}/") for n in names)
            assert not any(
                n.startswith("effects/inputs/") and n.endswith("/rewound_artifact.txt")
                for n in names
            )
            assert any(
                o.get("path") == str(rewound_file) and o.get("reason") == "consumed_input_changed"
                for o in manifest["omissions"]
            )
            for member in names:
                assert rewound_marker.encode("utf-8") not in zf.read(member)

        preview = client.get(
            f"/v1/sessions/{sid}/export-document-omissions", params={"mode": "full"}
        )
        assert preview.status_code == 200
        assert preview.json()["total_passages"] >= 1


def test_export_ordinary_error_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing sessions return 404, unreadable sources omit cleanly, and archive errors 409."""
    app, ws_root = _setup_env(tmp_path, monkeypatch)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/v1/sessions/no-such-session/export?mode=effects").status_code == 404
        assert (
            client.post(
                "/v1/sessions/no-such-session/export-download",
                json={
                    "mode": "effects",
                    "visual_review": {"javascript": "/*review*/", "stylesheet": "", "snapshot": {}},
                },
            ).status_code
            == 404
        )

        wid = client.post(
            "/v1/workspaces", json={"name": "ErrWS", "root_path": str(ws_root)}
        ).json()["id"]
        sid = client.post(
            "/v1/sessions", json={"title": "Error Cases", "workspace_id": wid}
        ).json()["id"]
        reg = get_registry(app)

        locked = ws_root / "locked.bin"
        raw = b"locked-source-bytes"
        locked.write_bytes(raw)
        aid = _mint(
            reg,
            wid=wid,
            sid=sid,
            path=locked,
            raw=raw,
            custody=Custody.WORKSPACE_REFERENCED,
            event_id="ev_locked",
            call_id="call_locked",
        )

        # Unreadable source file becomes an explicit omission with no stray ZIP entry.
        real_open = Path.open

        def _deny_locked(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self.name == "locked.bin":
                raise PermissionError(13, "Access is denied", str(self))
            return real_open(self, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "open", _deny_locked)
            resp = client.get(f"/v1/sessions/{sid}/export", params={"mode": "effects"})
        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
            names = set(zf.namelist())
            manifest = json.loads(zf.read("manifest.json"))
            assert not any(n.startswith(f"effects/{aid}/") for n in names)
            assert any(
                o.get("artifact_id") == aid and o.get("reason") == "unreadable_file"
                for o in manifest["omissions"]
            )

        # Genuine archive-side write failure is NOT swallowed and surfaces as 409.
        def _fail_archive_open(self: zipfile.ZipFile, *args: Any, **kwargs: Any) -> Any:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as mp:
            mp.setattr(zipfile.ZipFile, "open", _fail_archive_open)
            failed = client.get(f"/v1/sessions/{sid}/export", params={"mode": "effects"})
        assert failed.status_code == 409
        assert failed.json()["error"]["error"] == "session_export_failed"
