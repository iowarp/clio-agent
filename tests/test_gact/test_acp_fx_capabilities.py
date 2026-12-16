"""fx ACP transport, question dock and session replay contracts."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.arc.task_types import QuestionReply
from clio_agent.gact.acp import (
    bridge_questions,
    engine_model,
    engine_state,
    fx_adapter,
    steering,
    turn_ledger,
    worker,
)
from clio_agent.gact.acp.jsonrpc_client import AcpJsonRpcClient
from clio_agent.gact.acp.types import AcpEngineSession, AcpError
from clio_agent.gact.acp.worker import AcpWorkerHandle
from clio_agent.gact.app import build_app
from clio_agent.gact.events import EventBus


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    server = build_app(sessions_path=tmp_path / "sessions.json")
    with TestClient(server) as client:
        yield client


@pytest.fixture
def app(client: TestClient) -> FastAPI:
    assert isinstance(client.app, FastAPI)
    return client.app


def _peer_script(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "peer.py"
    script.write_text(body, encoding="utf-8")
    return script


# ---------------------------------------------------------------------------
# 1. Unknown inbound JSON-RPC requests answered with -32601 (never hang)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_inbound_request_replies_method_not_found(tmp_path: Path) -> None:
    script = _peer_script(
        tmp_path,
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "probe":
        # Send an unknown request WITH an id to CLIO first, read CLIO's reply, then answer probe.
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 77, "method": "fx/future_rpc", "params": {}}) + "\\n")
        sys.stdout.flush()
        reply = json.loads(sys.stdin.readline())
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"reply": reply}}) + "\\n")
        sys.stdout.flush()
""",
    )
    client = AcpJsonRpcClient(sys.executable, [str(script)], confine=False)
    await client.start()
    try:
        res = await client.request("probe", {}, timeout=5.0)
        reply = res["reply"]
        assert reply["id"] == 77
        assert reply["error"]["code"] == -32601
        assert "fx/future_rpc" in reply["error"]["message"]
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# 2. Bidirectional $/cancel_request (outbound on timeout + inbound retiring elicitation/permission)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_outbound_cancel_request_sent_on_request_timeout(tmp_path: Path) -> None:
    log_path = tmp_path / "seen.jsonl"
    script = _peer_script(
        tmp_path,
        f"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    with open({str(log_path)!r}, "a", encoding="utf-8") as f:
        f.write(json.dumps(msg) + "\\n")
    if msg.get("method") == "ping":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": {{"ok": True}}}}) + "\\n")
        sys.stdout.flush()
""",
    )
    client = AcpJsonRpcClient(sys.executable, [str(script)], confine=False)
    await client.start()
    try:
        with pytest.raises(AcpError) as exc_info:
            await client.request("hang", {}, timeout=0.15, req_id=9)
        assert exc_info.value.reason == "request_timeout"
        assert await client.request("ping", {}, timeout=5.0) == {"ok": True}
    finally:
        await client.close()

    rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    cancels = [r for r in rows if r.get("method") == "$/cancel_request"]
    assert any(c.get("params", {}).get("requestId") == 9 for c in cancels)


@pytest.mark.asyncio
async def test_inbound_cancel_request_retires_open_elicitation_card(
    tmp_path: Path, app: FastAPI
) -> None:
    code = app.state.sessions.create(
        title="Code", workspace_id="ws_default", metadata={"session_kind": "code"}
    )
    history = app.state.task_history
    loop = asyncio.get_running_loop()
    posted: asyncio.Queue[str] = asyncio.Queue()

    def on_change(task: Any) -> None:
        if task.raw_status == "pending":
            loop.call_soon_threadsafe(posted.put_nowait, task.handle)

    app.state.questions.on_change = on_change
    waits: dict[threading.Event, str] = {}
    pending_urls: dict[str, str] = {}

    script = _peer_script(
        tmp_path,
        """
import json, sys, time
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "ask_then_cancel":
        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0",
            "id": "elicit-req-1",
            "method": "elicitation/create",
            "params": {
                "sessionId": "acp_1",
                "mode": "form",
                "message": "Enter token name",
                "requestedSchema": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            },
        }) + "\\n")
        sys.stdout.flush()
    elif msg.get("method") == "send_cancel":
        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0",
            "method": "$/cancel_request",
            "params": {"requestId": "elicit-req-1"},
        }) + "\\n")
        sys.stdout.flush()
        reply = json.loads(sys.stdin.readline())
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"reply": reply}}) + "\\n")
        sys.stdout.flush()
""",
    )
    client = AcpJsonRpcClient(
        sys.executable,
        [str(script)],
        confine=False,
        on_elicitation=lambda p: bridge_questions.relay_elicitation(
            app, code.id, p, waits, pending_urls
        ),
    )
    await client.start()
    try:
        cursor = app.state.bus.latest_event_id(code.id)
        await client.notify("ask_then_cancel", {})
        q_handle = await asyncio.wait_for(posted.get(), 5.0)
        assert history.task_snapshot(q_handle).terminal_at is None
        res = await client.request("send_cancel", {}, timeout=5.0)
        assert res["reply"]["id"] == "elicit-req-1"
        assert res["reply"]["error"]["code"] == -32800
        # Question card must be retired once $/cancel_request lands.
        for _ in range(40):
            snap = history.task_snapshot(q_handle)
            if snap is not None and snap.terminal_at is not None:
                break
            await asyncio.sleep(0.05)
        assert history.task_snapshot(q_handle).terminal_at is not None
        events = app.state.bus.session_events_since(code.id, cursor=cursor + 1)
        cancelled = [e.payload for e in events if e.type == "code.elicitation.cancelled"]
        assert cancelled and cancelled[-1]["reason"] == "engine_cancelled_request"
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# 3. elicitation/create (form + URL) and elicitation/complete via question dock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_relay_elicitation_form_accept_decline_cancel_and_url(
    app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = app.state.sessions.create(
        title="Code", workspace_id="ws_default", metadata={"session_kind": "code"}
    )
    history = app.state.task_history
    loop = asyncio.get_running_loop()
    posted: asyncio.Queue[str] = asyncio.Queue()

    def on_change(task: Any) -> None:
        if task.raw_status == "pending":
            loop.call_soon_threadsafe(posted.put_nowait, task.handle)

    app.state.questions.on_change = on_change
    waits: dict[threading.Event, str] = {}
    pending_urls: dict[str, str] = {}

    form_params = {
        "mode": "form",
        "toolCallId": "tc_form",
        "message": "Provide environment and retries",
        "requestedSchema": {
            "type": "object",
            "properties": {
                "env": {"type": "string", "enum": ["dev", "prod"]},
                "retries": {"type": "integer"},
            },
            "required": ["env"],
        },
    }

    # Form accept
    task = asyncio.create_task(
        bridge_questions.relay_elicitation(app, code.id, form_params, waits, pending_urls)
    )
    handle = await asyncio.wait_for(posted.get(), 5.0)
    await history.io.run(
        app.state.questions.answer,
        handle,
        QuestionReply(action="accept", metadata={"env": "prod", "retries": 3}),
    )
    assert await task == {"action": "accept", "content": {"env": "prod", "retries": 3}}

    choice = {
        **form_params,
        "message": "Choose the environment",
        "requestedSchema": {
            "type": "object",
            "properties": {"env": {"type": "string", "enum": ["dev", "prod"]}},
            "required": ["env"],
        },
    }
    task = asyncio.create_task(bridge_questions.relay_elicitation(app, code.id, choice))
    handle = await asyncio.wait_for(posted.get(), 5.0)
    response = client.post(
        f"/v1/sessions/{code.id}/questions/{handle}/answer", json={"selected_options": ["dev"]}
    )
    assert response.status_code == 200, response.text
    assert await task == {"action": "accept", "content": {"env": "dev"}}

    # Form decline
    task = asyncio.create_task(
        bridge_questions.relay_elicitation(app, code.id, form_params, waits, pending_urls)
    )
    handle = await asyncio.wait_for(posted.get(), 5.0)
    await history.io.run(app.state.questions.answer, handle, QuestionReply(action="decline"))
    assert await task == {"action": "decline"}

    # Form cancel
    task = asyncio.create_task(
        bridge_questions.relay_elicitation(app, code.id, form_params, waits, pending_urls)
    )
    handle = await asyncio.wait_for(posted.get(), 5.0)
    await history.io.run(app.state.questions.cancel, handle)
    assert await task == {"action": "cancel"}

    # URL elicitation with undeclared origin is declined immediately
    url_params = {
        "mode": "url",
        "elicitationId": "url-elicit-9",
        "message": "Sign in to example service",
        "url": "https://example.com/auth",
    }
    assert await bridge_questions.relay_elicitation(
        app, code.id, url_params, waits, pending_urls
    ) == {"action": "decline"}

    # URL accept when origin is trusted (must NOT carry content key per MCP/fx wire contract)
    monkeypatch.setenv("CLIO_MCP_ELICITATION_URL_TRUSTED_ORIGINS", "https://example.com")
    task = asyncio.create_task(
        bridge_questions.relay_elicitation(app, code.id, url_params, waits, pending_urls)
    )
    handle = await asyncio.wait_for(posted.get(), 5.0)
    assert pending_urls.get("url-elicit-9") == handle
    await history.io.run(app.state.questions.answer, handle, QuestionReply(action="accept"))
    assert await task == {"action": "accept"}
    assert "url-elicit-9" not in pending_urls

    # elicitation/complete retires an open URL question card
    task = asyncio.create_task(
        bridge_questions.relay_elicitation(app, code.id, url_params, waits, pending_urls)
    )
    handle = await asyncio.wait_for(posted.get(), 5.0)
    fake_handle = SimpleNamespace(session_id=code.id, pending_elicitations=pending_urls)
    await bridge_questions.complete_elicitation(app, fake_handle, {"elicitationId": "url-elicit-9"})
    assert await task == {"action": "cancel"}
    assert history.task_snapshot(handle).terminal_at is not None

    # Unsupported URL scheme declined immediately without posting a question
    bad_url = await bridge_questions.relay_elicitation(
        app, code.id, {"mode": "url", "message": "Bad", "url": "javascript:alert(1)"}, waits
    )
    assert bad_url == {"action": "decline"}


# ---------------------------------------------------------------------------
# 4. session/list reconciliation surfacing untracked engine sessions as typed state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_list_reconciliation_surfaces_untracked_sessions(app: FastAPI) -> None:
    s1 = app.state.sessions.create(
        title="Code 1",
        workspace_id="ws_default",
        metadata={
            "session_kind": "code",
            "code": {"acp_session_id": "acp_held"},
            "code_checkpoints": {"turn_1": {"fork_id": "acp_checkpoint_fork"}},
        },
    )
    handle = AcpWorkerHandle(
        session_id=s1.id,
        engine_spec=SimpleNamespace(id="fx"),  # type: ignore[arg-type]
        auth_mode="proxy",
        provider_id="openai",
        model_id="m",
        cwd="/tmp",
        acp_session_id="acp_held",
    )
    cursor = app.state.bus.latest_event_id(s1.id)
    listed = [
        AcpEngineSession(session_id="acp_held", cwd="/repo", title="Held"),
        AcpEngineSession(session_id="acp_checkpoint_fork", cwd="/repo", title="Checkpoint fork"),
        AcpEngineSession(
            session_id="acp_orphan", cwd="/repo", title="Orphan", updated_at="2026-07-01T00:00:00Z"
        ),
    ]
    rec = await worker.reconcile_engine_sessions(app, handle, listed, True)
    assert rec.held_session_id == "acp_held"
    assert rec.held_present is True
    assert [u.session_id for u in rec.untracked] == ["acp_orphan"]

    saved = engine_state.state_of(app.state.sessions.get(s1.id)).get("reconciliation")
    assert saved is not None and [u["session_id"] for u in saved["untracked"]] == ["acp_orphan"]
    events = [
        e.payload
        for e in app.state.bus.session_events_since(s1.id, cursor=cursor + 1)
        if e.type == "code.session.reconciled"
    ]
    assert len(events) == 1 and events[0]["untracked"][0]["session_id"] == "acp_orphan"

    # Cached view via reconcile_sessions when worker is not running
    cached = await worker.reconcile_sessions(app, None, s1.id)
    assert cached["source"] == "cached"
    assert cached["untracked"][0]["session_id"] == "acp_orphan"


# ---------------------------------------------------------------------------
# 5. Explicitly approved profileMcpServers staging (never whole machine profile)
# ---------------------------------------------------------------------------


def test_profile_mcp_servers_stages_only_approved_and_rejects_wildcards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "machine_mcp.json"
    profile.write_text(
        json.dumps(
            {
                "mcp": {
                    "approved_http": {"type": "http", "url": "http://127.0.0.1:19123/mcp"},
                    "unapproved_secret": {"type": "http", "url": "http://127.0.0.1:19999/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    fx_home = tmp_path / "fx_home"
    fx_home.mkdir()

    monkeypatch.setenv("CLIO_CODE_FX_PROFILE_MCP_SERVERS", "approved_http")
    names = fx_adapter.approved_profile_mcp_names({"profile_mcp_servers": ["missing_one"]})
    assert names == ("approved_http", "missing_one")

    staged, missing, ports = fx_adapter.stage_profile_mcp_servers(
        fx_home, names, source_profile=profile
    )
    assert staged == ("approved_http",)
    assert missing == ("missing_one",)
    assert ports == (19123,)
    written = json.loads((fx_home / "mcp.json").read_text(encoding="utf-8"))
    assert list(written["mcp"]) == ["approved_http"]
    assert "unapproved_secret" not in written["mcp"]

    # Wildcards are refused
    monkeypatch.setenv("CLIO_CODE_FX_PROFILE_MCP_SERVERS", "*")
    with pytest.raises(AcpError) as exc_info:
        fx_adapter.approved_profile_mcp_names()
    assert exc_info.value.reason == "engine_setting_invalid"

    # Session meta combines hooks and profileMcpServers cleanly
    meta = fx_adapter.session_meta(profile_mcp=True)
    assert meta == {
        "_meta": {"fx": {"hooks": {"captureContent": False}, "profileMcpServers": True}}
    }


# ---------------------------------------------------------------------------
# 6. Image blocks replayed on session/load persisted once
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_replayed_images_captured_and_deduplicated(app: FastAPI) -> None:
    code = app.state.sessions.create(
        title="Code", workspace_id="ws_default", metadata={"session_kind": "code"}
    )
    img = engine_model.replayed_image(
        {
            "update": {
                "sessionUpdate": "user_message_chunk",
                "messageId": "m_img_1",
                "content": {"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="},
            }
        }
    )
    assert img == {"message_id": "m_img_1", "mime_type": "image/png", "data": "iVBORw0KGgo="}
    assert await turn_ledger.record_replayed_images(app, code.id, [img]) == 1
    # Replaying the same session/load image a second time must NOT duplicate it.
    assert await turn_ledger.record_replayed_images(app, code.id, [img]) == 0
    imgs = [p for m in app.state.messages[code.id] for p in m.parts if p.type == "image"]
    assert len(imgs) == 1 and imgs[0].media_type == "image/png" and imgs[0].data == "iVBORw0KGgo="


# ---------------------------------------------------------------------------
# 7. steering.inputId correlation and preservation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_steering_input_id_sent_matched_and_preserved() -> None:
    _, params = steering.steer_request(
        steering.STYLE_FX, "acp_1", "check tests", input_id="mail_42"
    )
    assert params["_meta"] == {"fx": {"steer": True, "inputId": "mail_42"}}
    # Invalid inputId (spaces) is omitted instead of violating fx's charset rule
    _, bad_params = steering.steer_request(
        steering.STYLE_FX, "acp_1", "check tests", input_id="bad id!"
    )
    assert bad_params["_meta"] == {"fx": {"steer": True}}

    # Correlating by inputId even when requestId is absent
    acc = turn_ledger.TurnAccumulator()
    turn = turn_ledger.OpenTurn(
        turn_id="t1", acc=acc, proxy_before=turn_ledger.AcpUsage(), req_id=1
    )
    pending = steering.PendingSteer(
        req_id=5, text="check tests", target_turn="t1", input_id="mail_42"
    )
    handle = SimpleNamespace(
        session_id="sess_1",
        steer_style=steering.STYLE_FX,
        turn=turn,
        pending={5: pending},
    )
    app = SimpleNamespace(state=SimpleNamespace(bus=EventBus(), sessions=None))
    await steering.route_update(
        app,
        handle,
        {
            "update": {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": "check tests"},
                "_meta": {"fx": {"steering": {"requestId": None, "inputId": "mail_42"}}},
            }
        },
    )
    assert pending.taken is True
    assert acc.steered is True
    assert acc.timeline[-1] == {
        "type": "code.turn.steered",
        "payload": {"text": "check tests", "delivery": "absorbed", "input_id": "mail_42"},
    }
