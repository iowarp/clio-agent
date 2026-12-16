"""Fast deterministic Code acceptance suite over the real REST, WebSocket and MCP APIs.

Drives ``fake_acp_server.py`` as ``fx`` (via ``CLIO_FX_BIN``) against ``build_app()`` to
verify all 22 Code capabilities offline in well under five minutes.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import select
import shutil
import signal
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import h5py
import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from clio_agent import paths
from clio_agent.gact import message_submission
from clio_agent.gact.acp import (
    AcpEngineSpec,
    AcpError,
    engines,
    register_custom_engine,
    turn_ledger,
)
from clio_agent.gact.acp import supervisor as supervisor_mod
from clio_agent.gact.acp.bridge_mcp import CodeBridge
from clio_agent.gact.acp.locks import run_lock
from clio_agent.gact.acp.permission_relay import reconcile_interrupted_asks
from clio_agent.gact.acp.subagent_dispatch import find_coding_engine
from clio_agent.gact.assignment_anchor import anchor_assignment
from clio_agent.gact.browser.preview import Preview
from clio_agent.gact.browser.service import PageRecord
from clio_agent.gact.code_git.object_store import capture
from clio_agent.gact.code_git.threads import POINTS, retire_thread
from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.code_terminal import CodeTerminalOwner
from clio_agent.gact.protocol.v3.message import message_to_v3
from clio_agent.gact.routes import code_images
from clio_agent.gact.session_defaults import UpdateSessionDefaultsRequest
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.transcript_projection import assemble_session_messages
from clio_agent.gact.types import Message, Part
from clio_agent.runtime import sandbox, sandbox_codex_profile
from clio_agent.runtime.sandbox_diagnosis import diagnose_confined
from clio_agent.tools import write_scope
from tests.test_gact._code_acceptance_helpers import (
    build_acceptance_app,
    events_of,
    git,
    init_git_repo,
    init_git_repo_with_remote,
    install_fake_fx,
    read_ws_until,
    restore_engines,
    saved_engines_guard,
    until,
    upload_resource,
    wait_interaction,
)

pytestmark = pytest.mark.usefixtures("host_agent_executor")


@pytest.fixture(autouse=True)
def _restore_custom_engines() -> Iterator[None]:
    saved = saved_engines_guard()
    try:
        yield
    finally:
        restore_engines(saved)


def _app(client: TestClient) -> FastAPI:
    assert isinstance(client.app, FastAPI)
    return client.app


def _replies(app: FastAPI, sid: str) -> list[str]:
    return [
        m.parts[0].text
        for m in app.state.messages.get(sid, [])
        if m.role == "assistant" and m.parts
    ]


def _start_bg_turn(client: TestClient, sid: str, prompt: str, **extra: Any) -> None:
    res = client.post(
        f"/v1/code/sessions/{sid}/turns", json={"prompt": prompt, "wait": False, **extra}
    )
    assert res.status_code == 202, res.text
    sup = _app(client).state.acp_supervisor
    until(lambda: getattr(sup._workers.get(sid), "turn", None), f"turn open on {sid}")


def _err(resp: Any) -> dict[str, Any]:
    body = resp.json()
    return (body.get("detail") or body)["error"]


def _wait_idle(app: FastAPI, sid: str) -> None:
    def _done() -> bool:
        if app.state.acp_supervisor.is_active(sid):
            return False
        sess = app.state.sessions.get(sid)
        return sess is None or sess.status != "running"

    until(_done, f"session {sid} idle")


def _queue_msg(client: TestClient, sid: str, text: str) -> dict[str, Any]:
    res = client.post(f"/v1/sessions/{sid}/queued-messages", json={"text": text})
    assert res.status_code == 201, res.text
    return res.json()


def _queued_list(client: TestClient, sid: str) -> list[dict[str, Any]]:
    return client.get(f"/v1/sessions/{sid}/queued-messages").json()["queued_messages"]


def _mute_engine(pid_file: Path) -> None:
    mute = "import os,sys,time; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(600)"
    register_custom_engine(
        AcpEngineSpec(
            id="mute-acp",
            name="Mute ACP (test)",
            command=sys.executable,
            args=("-c", mute, str(pid_file)),
            auth_mode="native",
        )
    )


def _stub_agent_acceptance(
    app: FastAPI, monkeypatch: Any, reply: str = ""
) -> list[tuple[str, Any, Any]]:
    """Stub ``message_submission.accept_message_async`` so handoff and ``clio_ask_agent`` run offline."""
    accepted: list[tuple[str, Any, Any]] = []

    async def accept(app_: Any, _deps: Any, sid: str, req: Any, **kw: Any) -> Any:
        mid = f"msg_accepted_{len(accepted)}"
        text = "".join(p.text or "" for p in req.parts)
        stamp = "2026-01-01T00:00:00Z"
        app_.state.messages[sid].append(
            Message(
                id=mid,
                session_id=sid,
                turn_id=mid,
                role="user",
                created_at=stamp,
                updated_at=stamp,
                parts=[Part(id=f"prt_u_{mid}", type="text", text=text)],
            )
        )
        accepted.append((sid, req, kw.get("server_metadata")))
        if reply:
            app_.state.messages[sid].append(
                Message(
                    id=f"a{mid}",
                    session_id=sid,
                    turn_id=mid,
                    role="assistant",
                    created_at=stamp,
                    updated_at=stamp,
                    parts=[Part(id=f"prt_a_{mid}", type="text", text=reply)],
                )
            )
        return SimpleNamespace(message_id=mid), 202

    monkeypatch.setattr(message_submission, "accept_message_async", accept)
    return accepted


# ---------------------------------------------------------------------------
# 1. Thread/worktree, edit/test, dock approvals, subagents, /compact, context,
#    images, loopback proxy, fx hooks, HTML export
# ---------------------------------------------------------------------------


def test_thread_lifecycle_approvals_subagents_compact_images_hooks_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    install_fake_fx(monkeypatch, tmp_path, resume=True, no_hooks=False)
    repo = init_git_repo(tmp_path / "repo")
    app = build_acceptance_app(tmp_path, monkeypatch)

    with TestClient(app) as client:
        # Engine catalog exposes fx (resolved to fake binary) and fake-acp.
        catalog = client.get("/v1/code/engines").json()
        eng_ids = {e["id"] for e in catalog["engines"]}
        assert {"fx", "fake-acp"} <= eng_ids
        assert catalog["default_engine_id"] in eng_ids

        # Thread creation with isolated git worktree + by_repo listing + placeholder title.
        created = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "create_worktree": True,
                "engine_id": "fx",
                "auth_mode": "proxy",
                "model": {"provider_id": "openai", "model_id": "gpt-4o-mini"},
                "approval_mode": "ask",
            },
        )
        assert created.status_code == 200, created.text
        sess = created.json()
        sid = sess["id"]
        assert sess["session_kind"] == "code"
        wt_path = Path(sess["metadata"]["code"]["worktree_path"])
        assert wt_path.is_dir()
        assert app.state.sessions.get(sid).title == f"session {sid[-6:]}"
        by_repo = client.get("/v1/code/sessions").json()["by_repo"]
        assert any(s["id"] == sid for s in by_repo[str(repo)])

        # Loopback proxy auth (wrong token 401, session token 200) + PYTHONDONTWRITEBYTECODE=1.
        r_proxy = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "proxy_call"})
        assert r_proxy.status_code == 200, r_proxy.text
        proxy_summary = json.loads(r_proxy.json()["text"])
        assert (
            proxy_summary["token_env"],
            proxy_summary["bad_status"],
            proxy_summary["good_status"],
        ) == (
            "CLIO_ACP_PROXY_TOKEN",
            401,
            200,
        )
        assert app.state.sessions.get(sid).title == "proxy_call"
        assert (
            client.post(
                f"/v1/code/sessions/{sid}/turns", json={"prompt": "env:PYTHONDONTWRITEBYTECODE"}
            ).json()["text"]
            == "1"
        )

        # Edit/test turns + echo (thought, tool, usage, context ring, fx hooks) + title updates.
        c0 = app.state.bus.latest_event_id(sid)
        r_edit = client.post(
            f"/v1/code/sessions/{sid}/turns",
            json={"prompt": "edit:calc.py:def add(a,b): return a+b\n"},
        )
        assert r_edit.status_code == 200 and (wt_path / "calc.py").exists()
        r_run = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "run:pytest -q"})
        assert r_run.status_code == 200 and r_run.json()["text"] == "ran:pytest -q"

        r_echo = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:hello"})
        assert r_echo.status_code == 200
        echo = r_echo.json()
        assert (echo["stop_reason"], echo["text"]) == ("end_turn", "hello")
        assert (echo["usage"]["input_tokens"], echo["usage"]["output_tokens"]) == (120, 45)
        assert events_of(app, sid, "code.context.update", c0) == [
            {"used": 50_000, "size": 200_000, "percent": 25.0}
        ]
        # Persisted context ring + durable Core transcript + metadata-only fx hooks in timeline.
        assert app.state.sessions.get(sid).metadata["code_engine"]["context"]["used"] == 50_000
        msgs = assemble_session_messages(app.state.arc, sid)
        timeline = msgs[-1].metadata["code_timeline"]
        assert {
            "code.thought.delta",
            "code.tool.update",
            "code.message.delta",
            "code.engine.hook",
        } <= {f["type"] for f in timeline}
        hook_events = [f["payload"]["event"] for f in timeline if f["type"] == "code.engine.hook"]
        assert hook_events == ["turn.start", "model.end", "turn.end"]
        assert message_to_v3(msgs[-1])["metadata"]["code_timeline"] == timeline

        # Engine title update takes effect until user sets a custom title.
        assert (
            client.post(
                f"/v1/code/sessions/{sid}/turns", json={"prompt": "title:Fix calc"}
            ).status_code
            == 200
        )
        assert app.state.sessions.get(sid).title == "Fix calc"
        app.state.sessions.update(sid, title="My Calc Thread")
        assert (
            client.post(
                f"/v1/code/sessions/{sid}/turns", json={"prompt": "title:Ignored"}
            ).status_code
            == 200
        )
        assert app.state.sessions.get(sid).title == "My Calc Thread"

        # Short-key usage updates cost_usd.
        r_short = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "short_usage"})
        assert r_short.json()["usage"]["cost_usd"] == pytest.approx(0.012)

        # Approvals in the shared dock: policy deny on location #24, interactive allow via dock
        # persisted on call rows across reload, cancel-while-asked, and engine-withdrawn ask.
        app.state.permission_policies.append(
            {
                "id": "pol_deny_24",
                "scope": "session",
                "scope_id": sid,
                "action": "deny",
                "tool_name_pattern": "acp:edit",
                "path_pattern": str(wt_path / "file_24.txt"),
            }
        )
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "perm:25"}).json()["text"]
            == "denied"
        )
        app.state.permission_policies.clear()

        _start_bg_turn(client, sid, "perm:2")
        perm_card = wait_interaction(client, sid, "permission")
        resp_allow = client.post(
            f"/v1/sessions/{sid}/interactions/{perm_card['id']}/respond",
            json={"action": "allow"},
        )
        assert resp_allow.status_code == 200, resp_allow.text
        _wait_idle(app, sid)
        reloaded_msgs = client.get(f"/v1/sessions/{sid}/messages").json()["messages"]
        perm_timeline = reloaded_msgs[0]["metadata"]["code_timeline"]
        assert any(
            f["type"] == "code.permission.resolved" and f["payload"].get("action") == "allow"
            for f in perm_timeline
        )
        assert "allowed:opt_allow" in "".join(
            f["payload"].get("text", "") for f in perm_timeline if f["type"] == "code.message.delta"
        )

        # Cancel while an approval card is open clears open_asks and cancels turn cancel token.
        c_ask = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "perm:1")
        ask_card = wait_interaction(client, sid, "permission")
        pid = ask_card["id"].removeprefix("permission:")
        assert pid in app.state.sessions.get(sid).metadata["code"]["open_asks"]
        tok = question_cancel_token(app, sid)
        assert tok is not None and not tok.is_set()
        assert client.post(f"/v1/code/sessions/{sid}/cancel").json()["cancelled"] is True
        _wait_idle(app, sid)
        assert tok.is_set() and question_cancel_token(app, sid) is None
        assert app.state.sessions.get(sid).metadata["code"]["open_asks"] == {}
        assert events_of(app, sid, "code.permission.cancelled", c_ask)[0]["permission_id"] == pid

        # Engine-withdrawn ask retires cleanly with engine_cancelled_request.
        c_wd = app.state.bus.latest_event_id(sid)
        assert (
            client.post(
                f"/v1/code/sessions/{sid}/turns", json={"prompt": "perm_withdrawn"}
            ).status_code
            == 200
        )
        assert [e["reason"] for e in events_of(app, sid, "code.permission.cancelled", c_wd)] == [
            "engine_cancelled_request"
        ]
        assert client.get("/v1/permissions?status=pending").json()["permissions"] == []

        # Subagent rows from real fx `subagent` tool calls (raw housekeeping hidden).
        c_sub = app.state.bus.latest_event_id(sid)
        r_sub = client.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "subagent:reviewer:audit calc.py"}
        )
        assert r_sub.status_code == 200 and r_sub.json()["text"] == "subagent_done:reviewer"
        sub_events = events_of(app, sid, "code.subagent.status", c_sub)
        assert [(e["agent"], e["status"]) for e in sub_events] == [
            ("reviewer", "running"),
            ("reviewer", "completed"),
        ]
        sub_tl = app.state.messages[sid][-1].metadata["code_timeline"]
        assert not any(f["type"] == "code.tool.update" for f in sub_tl)

        # /compact succeeds and the follow-up usage_update drops the context ring.
        c_cmp = app.state.bus.latest_event_id(sid)
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "/compact"}).status_code
            == 200
        )
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:slim"}).status_code
            == 200
        )
        comp_events = events_of(app, sid, "code.compaction.progress", c_cmp)
        assert comp_events[-1]["before_tokens"] == 50_000
        assert comp_events[-1]["after_tokens"] == 9_500
        assert app.state.sessions.get(sid).metadata["code_engine"]["context"]["used"] == 9_500

        # Images uploaded to workspace resources reach fx as ACP image blocks and persist as v3 resource blocks.
        png = upload_resource(app, "dot.png", b"\x89PNG\r\n\x1a\n" + bytes(16))
        r_img = client.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:see", "images": [png]}
        )
        assert r_img.status_code == 200 and r_img.json()["text"] == "see[image image/png 32]"
        last_user = [m for m in app.state.messages[sid] if m.role == "user"][-1]
        [_, res_block] = message_to_v3(last_user)["blocks"]
        assert (res_block["type"], res_block["resource_id"]) == ("resource", png["resource_id"])
        with monkeypatch.context() as caps:
            caps.setenv("CLIO_RESOURCE_NATIVE_ATTACHMENT_TOTAL_MAX_BYTES", "32")
            too_large = client.post(
                f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:x", "images": [png, png]}
            )
            assert too_large.status_code == 422
            assert _err(too_large)["error"] == "native_attachment_total_too_large"
        svg = upload_resource(app, "x.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        for bad_img in (svg, {"resource_id": "res_missing"}):
            assert (
                client.post(
                    f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:x", "images": [bad_img]}
                ).status_code
                == 422
            )
        monkeypatch.setattr(
            code_images, "image_input_capability", lambda *_a: (False, "live_modality_evidence")
        )
        r_text_only = client.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:x", "images": [png]}
        )
        assert r_text_only.status_code == 422
        assert _err(r_text_only)["error"] == "unsupported_multimodal_image"

        # Refused model call (budget limit) stays in timeline; non-negotiated hooks emit typed reason.
        app.state.sessions.update(sid, metadata_patch={"run_limits": {"max_budget_tokens": 1}})
        r_over = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "proxy_call"})
        assert json.loads(r_over.json()["text"])["good_status"] == 429
        tl_over = app.state.messages[sid][-1].metadata["code_timeline"]
        assert any(
            f["type"] == "code.model.failed" and f["payload"]["reason"] == "run_limit_reached"
            for f in tl_over
        )
        app.state.sessions.update(sid, metadata_patch={"run_limits": {}})

        # HTML export of the Code thread produces a self-contained HTML transcript with thread content.
        r_exp = client.get(f"/v1/sessions/{sid}/export", params={"mode": "transcript"})
        assert r_exp.status_code == 200
        assert "text/html" in r_exp.headers["content-type"]
        assert "My Calc Thread" in r_exp.text and "hello" in r_exp.text
        r_prep = client.post(
            f"/v1/sessions/{sid}/export-download",
            json={
                "mode": "transcript",
                "visual_review": {"javascript": "/*offline*/", "stylesheet": "", "snapshot": {}},
            },
        )
        assert r_prep.status_code == 200
        r_dl = client.get(r_prep.json()["download_path"])
        assert r_dl.status_code == 200 and "text/html" in r_dl.headers["content-type"]

        # Engine without image support refuses images with 422 and writes no user message.
        spec = engines._CUSTOM_ENGINES["fake-acp"]
        monkeypatch.setitem(
            engines._CUSTOM_ENGINES, "fake-acp", dataclasses.replace(spec, supports_images=False)
        )
        sid_no_img = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "engine_id": "fake-acp",
                "model": {"provider_id": "openai", "model_id": "gpt-4o-mini"},
            },
        ).json()["id"]
        r_no_img = client.post(
            f"/v1/code/sessions/{sid_no_img}/turns", json={"prompt": "echo:x", "images": [png]}
        )
        assert r_no_img.status_code == 422
        assert _err(r_no_img)["error"] == "engine_images_unsupported"
        assert app.state.messages[sid_no_img] == []

    # Non-negotiated fx hooks record engine_hooks_not_negotiated in the timeline.
    install_fake_fx(monkeypatch, tmp_path / "no_hooks", resume=True, no_hooks=True)
    app_nh = build_acceptance_app(tmp_path / "no_hooks", monkeypatch)
    with TestClient(app_nh) as client_nh:
        sid_nh = client_nh.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "create_worktree": False,
                "engine_id": "fx",
                "model": {"provider_id": "openai", "model_id": "gpt-4o-mini"},
            },
        ).json()["id"]
        assert (
            client_nh.post(
                f"/v1/code/sessions/{sid_nh}/turns", json={"prompt": "echo:nh"}
            ).status_code
            == 200
        )
        assert {
            "type": "code.engine.hook",
            "payload": {"reason": "engine_hooks_not_negotiated"},
        } in app_nh.state.messages[sid_nh][-1].metadata["code_timeline"]


# ---------------------------------------------------------------------------
# 2. Steer, cancel, run lock, durable prompt queue, restart resume without replay
# ---------------------------------------------------------------------------


def test_steer_cancel_lock_durable_queue_and_restart_resume_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions_file = tmp_path / "fake_acp_sessions.json"
    install_fake_fx(
        monkeypatch, tmp_path, resume=True, steer_style="fx", sessions_file=sessions_file
    )
    repo = init_git_repo(tmp_path / "repo")
    home = tmp_path / "home"
    sessions_path = home / "sessions.json"
    app = build_acceptance_app(
        tmp_path, monkeypatch, sessions_path=sessions_path, instance_home=home
    )

    with TestClient(app) as client:
        sid = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "create_worktree": True,
                "engine_id": "fx",
                "auth_mode": "proxy",
                "model": {"provider_id": "openai", "model_id": "gpt-4o-mini"},
            },
        ).json()["id"]

        # Establish initial ACP session ID.
        first = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:seed"}).json()
        acp_sid = first["acp_session_id"]
        assert acp_sid

        # Oversized steer refused 400; valid mid-turn steer absorbed and kept in code_timeline.
        _start_bg_turn(client, sid, "slow_steer")
        assert (
            client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "x" * 70000}).status_code
            == 400
        )
        r_steer = client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "change direction"})
        assert r_steer.status_code == 200 and r_steer.json()["accepted"] is True
        _wait_idle(app, sid)
        assert "steered:change direction" in _replies(app, sid)[-1]
        steered_tl = app.state.messages[sid][-1].metadata["code_timeline"]
        assert any(
            f["type"] == "code.turn.steered" and f["payload"].get("text") == "change direction"
            for f in steered_tl
        )

        # Late steer ("turn ended first") runs as next CLIO turn with origin="steer".
        c_late = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "late_steer")
        assert client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "late one"}).json()[
            "accepted"
        ]
        until(lambda: _replies(app, sid)[-1:] == ["ok:late one"], "late steer resent turn")
        _wait_idle(app, sid)
        [settled] = events_of(app, sid, "code.steer.settled", c_late)
        assert (settled["outcome"], settled["resent_as_prompt"]) == ("turn_ended", True)
        assert [e["origin"] for e in events_of(app, sid, "code.turn.started", c_late)] == [
            "prompt",
            "steer",
        ]

        # Cancel mid-tool: /live exposes open tool & cursor, Stop closes tool as cancelled, idempotent.
        c_can = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "tool_cancel")

        def _live_tool() -> dict[str, Any] | None:
            data = client.get(f"/v1/code/sessions/{sid}/live").json()
            if any(f["payload"].get("toolCallId") == "tc_long" for f in data["timeline"]):
                return data
            return None

        live = until(_live_tool, "live open tool")
        assert live["turn_id"] == events_of(app, sid, "code.turn.started", c_can)[0]["turn_id"]
        assert client.post(f"/v1/code/sessions/{sid}/cancel").json()["cancelled"] is True
        _wait_idle(app, sid)
        assert client.post(f"/v1/code/sessions/{sid}/cancel").json()["cancelled"] is False
        assert len(events_of(app, sid, "code.turn.cancelled", c_can)) == 1
        assert client.get(f"/v1/code/sessions/{sid}/live").json()["turn_id"] is None
        cancelled_row = events_of(app, sid, "code.tool.update", c_can)[-1]
        assert {k: cancelled_row[k] for k in ("toolCallId", "status", "reason")} == {
            "toolCallId": "tc_long",
            "status": "cancelled",
            "reason": "turn_cancelled",
        }
        assert cancelled_row["tool"]["state"] == "cancelled"
        assert cancelled_row["tool"]["presentation"]["action"] == "Run"

        # Run lock contention -> 409 for both sync and background turns, never polluting transcript.
        _start_bg_turn(client, sid, "slow_cancel")
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:lock1"}).status_code
            == 409
        )
        r_bg = client.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:lock2", "wait": False}
        )
        assert r_bg.status_code == 409 and _err(r_bg)["error"] == "run_locked"
        kept_prompts = [m.parts[0].text for m in app.state.messages[sid] if m.role == "user"]
        assert "echo:lock1" not in kept_prompts and "echo:lock2" not in kept_prompts
        client.post(f"/v1/code/sessions/{sid}/cancel")
        _wait_idle(app, sid)

        # Withdrawn steer never runs + queued prompt auto-promotes on thread's model.
        _start_bg_turn(client, sid, "hold_steer", provider_id="lab", model_id="coder-1")
        _queue_msg(client, sid, "echo:queued_auto")
        steer_id = client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "echo:held"}).json()[
            "steer_id"
        ]
        assert steer_id is not None
        assert (
            client.delete(f"/v1/code/sessions/{sid}/steers/{steer_id}").json()["outcome"]
            == "withdrawn"
        )
        until(lambda: "queued_auto" in _replies(app, sid), "auto-promoted queued prompt")
        _wait_idle(app, sid)
        assert _queued_list(client, sid) == []
        assert (
            app.state.acp_supervisor._workers[sid].provider_id,
            app.state.acp_supervisor._workers[sid].model_id,
        ) == ("lab", "coder-1")

        # Absorbed steer refuses withdrawal with 409 steer_already_consumed.
        _start_bg_turn(client, sid, "hold_steer")
        taken_id = client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "take"}).json()[
            "steer_id"
        ]
        handle = app.state.acp_supervisor._workers[sid]
        until(lambda: handle.pending[taken_id].taken, "steer absorbed")
        refused_wd = client.delete(f"/v1/code/sessions/{sid}/steers/{taken_id}")
        assert refused_wd.status_code == 409
        assert refused_wd.json()["error"]["error"] == "steer_already_consumed"
        client.post(f"/v1/code/sessions/{sid}/cancel")
        _wait_idle(app, sid)

        # Stopped run keeps queue; Send now (promote) steers a running turn.
        _start_bg_turn(client, sid, "slow_cancel")
        kept_q = _queue_msg(client, sid, "echo:after_stop")
        client.post(f"/v1/code/sessions/{sid}/cancel")
        _wait_idle(app, sid)
        time.sleep(0.2)
        assert [row["id"] for row in _queued_list(client, sid)] == [kept_q["id"]]
        client.delete(
            f"/v1/sessions/{sid}/queued-messages/{kept_q['id']}?revision={kept_q['revision']}"
        )

        _start_bg_turn(client, sid, "slow_steer")
        now_q = _queue_msg(client, sid, "echo:now")
        sent = client.post(
            f"/v1/sessions/{sid}/queued-messages/{now_q['id']}/promote",
            json={"revision": now_q["revision"]},
        )
        assert sent.json()["acceptance"]["delivery"] == "steer"
        until(lambda: "steered:echo:now" in "".join(_replies(app, sid)), "promoted steer")
        _wait_idle(app, sid)

        # Queue one durable prompt while session is paused so it survives a full server restart.
        app.state.sessions.update(sid, metadata_patch={"agent_paused": True})
        persisted_q = _queue_msg(client, sid, "echo:survived_restart")
        transcript = f"/v1/sessions/{sid}/messages?include_system=false"
        before = [m["id"] for m in client.get(transcript).json()["messages"]]

    # Restart server on the same instance_home + sessions.json + FAKE_ACP_SESSIONS_FILE:
    # 1) Queued prompt survived restart; 2) Next turn resumes via session/resume without replay!
    app2 = build_acceptance_app(
        tmp_path, monkeypatch, sessions_path=sessions_path, instance_home=home
    )
    with TestClient(app2) as client2:
        assert [row["id"] for row in _queued_list(client2, sid)] == [persisted_q["id"]]
        app2.state.sessions.update(sid, metadata_patch={"agent_paused": False})
        client2.delete(
            f"/v1/sessions/{sid}/queued-messages/{persisted_q['id']}?revision={persisted_q['revision']}"
        )
        c_res = app2.state.bus.latest_event_id(sid)
        r_res = client2.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:after_restart"}
        )
        assert r_res.status_code == 200, r_res.text
        assert (r_res.json()["acp_session_id"], r_res.json()["text"]) == (acp_sid, "after_restart")
        [started] = events_of(app2, sid, "code.worker.started", c_res)
        assert (started["resumed"], started["replayed_updates"]) == (True, 0)
        reloaded = client2.get(transcript).json()["messages"]
        [completed] = events_of(app2, sid, "code.turn.completed", c_res)
        assert [m["id"] for m in reloaded] == [
            completed["message_id"],
            completed["turn_id"],
            *before,
        ]
        assert [
            c["name"] for c in app2.state.sessions.get(sid).metadata["code_engine"]["commands"]
        ] == ["compact"]

    # Verify session/load fallback (resume=False), fx_next_turn / none steer styles, and dead-ask reconcile.
    for style in ("fx_next_turn", "none"):
        sub = tmp_path / f"style_{style}"
        install_fake_fx(monkeypatch, sub, resume=False, steer_style=style)
        app_s = build_acceptance_app(sub, monkeypatch)
        with TestClient(app_s) as client_s:
            s_id = client_s.post(
                "/v1/code/sessions", json={"repo_path": str(repo), "engine_id": "fake-acp"}
            ).json()["id"]
            if style == "fx_next_turn":
                c_s = app_s.state.bus.latest_event_id(s_id)
                _start_bg_turn(client_s, s_id, "late_steer")
                assert client_s.post(
                    f"/v1/code/sessions/{s_id}/steer", json={"text": "then"}
                ).json()["accepted"]
                until(
                    lambda a=app_s, s=s_id: _replies(a, s)[-1:] == ["next:then"],
                    "fx next_turn steer",
                )
                _wait_idle(app_s, s_id)
                assert [e["origin"] for e in events_of(app_s, s_id, "code.turn.started", c_s)] == [
                    "prompt",
                    "steer",
                ]
                # Evict and reopen via session/load: replayed history is not a turn; options kept.
                c_ld = app_s.state.bus.latest_event_id(s_id)
                assert app_s.state.acp_supervisor.release_idle_sync(s_id) is True
                r_ld = client_s.post(
                    f"/v1/code/sessions/{s_id}/turns", json={"prompt": "echo:loaded"}
                )
                assert r_ld.json()["text"] == "loaded"
                assert (
                    events_of(app_s, s_id, "code.worker.started", c_ld)[0]["replayed_updates"] == 1
                )
                assert (
                    events_of(app_s, s_id, "code.engine.option", c_ld)[0]["reason"]
                    == "load_offered_no_options"
                )
            else:
                _start_bg_turn(client_s, s_id, "late_steer")
                assert (
                    client_s.post(
                        f"/v1/code/sessions/{s_id}/steer", json={"text": "no"}
                    ).status_code
                    == 409
                )
                client_s.post(f"/v1/code/sessions/{s_id}/cancel")
                _wait_idle(app_s, s_id)

    # Reconcile open asks left behind by a dead process on restart.
    app_dead = FastAPI()
    app_dead.state.sessions = SessionStore()
    app_dead.state.bus = app.state.bus
    app_dead.state.permissions = {"perm_live": {"id": "perm_live", "status": "pending"}}
    ask = {
        "id": "perm_dead",
        "tool_call": {"tool_name": "acp:execute", "input": {"tool_call_id": "tc1", "title": "ls"}},
        "summary": "ls",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    dead_sess = app_dead.state.sessions.create(
        workspace_id="ws",
        metadata={"code": {"engine_id": "fx", "open_asks": {"perm_dead": ask, "perm_live": {}}}},
    )
    app_dead.state.sessions.update(dead_sess.id, status="error")
    assert reconcile_interrupted_asks(app_dead) == 1
    assert app_dead.state.permissions["perm_dead"]["reason"] == "server_restart_interrupted"


# ---------------------------------------------------------------------------
# 3. Model & effort switch + engine slash commands (/mcp, /skills, /workspace)
# ---------------------------------------------------------------------------


def test_model_effort_switch_and_fx_slash_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.providers.copilot import host_login

    install_fake_fx(monkeypatch, tmp_path, resume=True)
    repo = init_git_repo(tmp_path / "repo")
    extra_dir = tmp_path / "workspace" / "extra_data"
    extra_dir.mkdir(parents=True, exist_ok=True)
    app = build_acceptance_app(tmp_path, monkeypatch)
    app.state.provider_catalog = {
        "catalog_id": "test",
        "providers": [
            {
                "id": "copilot",
                "name": "GitHub Copilot",
                "kind": "copilot",
                "endpoint": "https://api.githubcopilot.com",
                "health": "unavailable",
                "models": [],
            },
            {
                "id": "openai",
                "name": "OpenAI",
                "kind": "openai",
                "endpoint": "https://api.openai.com/v1",
                "health": "ready",
                "models": [{"model_id": "gpt-4o-mini"}, {"model_id": "gpt-4o"}],
            },
        ],
    }
    monkeypatch.setattr(
        host_login,
        "picker_models",
        lambda **_: [{"id": "claude-sonnet-5.5"}, {"id": "claude-haiku-5.5"}],
    )
    monkeypatch.setitem(engines.PROVIDER_ENGINES, "sub", "fake-acp")

    with TestClient(app) as client:
        routes = client.get("/v1/code/engines").json()["provider_engines"]
        sid = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "engine_id": "fx",
                "auth_mode": "proxy",
                "model": {"provider_id": "copilot", "model_id": "claude-sonnet-5.5"},
            },
        ).json()["id"]
        sid_b = client.post(
            "/v1/code/sessions",
            json={"repo_path": str(repo), "engine_id": "fx", "auth_mode": "proxy"},
        ).json()["id"]

        # Warm worker to populate engine_offered (model, mode, effort).
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:warm"}).status_code
            == 200
        )
        assert (
            client.patch(
                f"/v1/code/sessions/{sid}/config", json={"engine_options": {"mode": "full-access"}}
            ).status_code
            == 422
        )
        c_opt = app.state.bus.latest_event_id(sid)
        r_eff = client.patch(
            f"/v1/code/sessions/{sid}/config",
            json={"engine_options": {"effort": "high", "fast": True}},
        )
        assert r_eff.status_code == 200
        assert (
            next(o for o in r_eff.json()["config"]["engine_offered"] if o["id"] == "effort")[
                "current"
            ]
            == "high"
        )
        set_ev, unmapped_ev = events_of(app, sid, "code.engine.option", c_opt)
        assert (set_ev["configId"], set_ev["value"], unmapped_ev["reason"]) == (
            "effort",
            "high",
            "option_unmapped",
        )
        r_bad_eff = client.patch(
            f"/v1/code/sessions/{sid}/config", json={"engine_options": {"effort": "bogus"}}
        )
        assert r_bad_eff.status_code == 422
        assert _err(r_bad_eff)["details"]["allowed_values"] == [
            "low",
            "medium",
            "high",
        ]

        # Mid-turn effort patch defers until the next turn.
        c_mid = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "slow_steer")
        assert (
            client.patch(
                f"/v1/code/sessions/{sid}/config", json={"engine_options": {"effort": "low"}}
            ).status_code
            == 200
        )
        assert not events_of(app, sid, "code.engine.option", c_mid)
        client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "finish"})
        _wait_idle(app, sid)
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:after"}).status_code
            == 200
        )
        assert events_of(app, sid, "code.engine.option", c_mid)[-1]["value"] == "low"

        # Provider/model validation: unoffered -> 422, offered -> 200, unreachable -> unverified.
        r_bad_m = client.patch(
            f"/v1/code/sessions/{sid}/config",
            json={"provider_id": "copilot", "model_id": "gpt-6.1"},
        )
        assert r_bad_m.status_code == 422 and _err(r_bad_m)["error"] == "model_not_offered"
        r_ok_m = client.patch(
            f"/v1/code/sessions/{sid}/config",
            json={"provider_id": "copilot", "model_id": "claude-haiku-5.5"},
        )
        assert r_ok_m.status_code == 200 and "model_validation" not in r_ok_m.json()
        r_oai_switch = client.patch(
            f"/v1/code/sessions/{sid}/config",
            json={
                "provider_id": "openai",
                "model_id": "gpt-4o",
                "engine_options": {"effort": "xhigh"},
            },
        )
        assert (
            r_oai_switch.status_code == 200
            and "engine_offered" not in r_oai_switch.json()["config"]
        )

        def _unreachable(**_: Any) -> list[dict[str, Any]]:
            raise host_login.HostLoginError(
                "Copilot unreachable", reason=host_login.API_UNREACHABLE
            )

        monkeypatch.setattr(host_login, "picker_models", _unreachable)
        c_unv = app.state.bus.latest_event_id(sid)
        r_unv = client.patch(
            f"/v1/code/sessions/{sid}/config",
            json={"provider_id": "copilot", "model_id": "gpt-6.1"},
        )
        assert r_unv.status_code == 200 and r_unv.json()["model_validation"]["verified"] is False
        assert (
            events_of(app, sid, "code.config.model_unverified", c_unv)[0]["model_id"] == "gpt-6.1"
        )

        # Subscription-routed model picks engine and maps alias / reports unmapped.
        for model_id, reported in (
            ("opus", "opus"),
            ("claude-opus-5-5", "claude-opus-5-5"),
            ("gpt-x", "model_unmapped"),
        ):
            thread = client.post(
                "/v1/code/sessions",
                json={
                    "repo_path": str(repo),
                    "model": {"provider_id": "sub", "model_id": model_id},
                },
            ).json()
            assert thread["metadata"]["code"]["engine_id"] == routes["sub"]
            sub_sid = thread["id"]
            c_sub = app.state.bus.latest_event_id(sub_sid)
            assert (
                client.post(f"/v1/code/sessions/{sub_sid}/turns", json={"prompt": "hi"}).status_code
                == 200
            )
            ev = events_of(app, sub_sid, "code.engine.model", c_sub)[0]
            assert ev.get("value", ev.get("reason")) == reported

        # Engine slash commands: /mcp, /skills, /workspace advertised per session (not globally).
        assert not any(r["source"] == "fx" for r in client.get("/v1/commands").json()["commands"])
        sess_cmds = {
            r["id"]
            for r in client.get("/v1/commands", params={"session_id": sid}).json()["commands"]
            if r["source"] == "fx"
        }
        assert {"/mcp", "/skills", "/workspace"} <= sess_cmds

        # /skills isolated per thread + run-lock guard + synthetic command_result.
        assert (
            client.post(
                f"/v1/sessions/{sid}/commands/fx:skills",
                json={"input": 'create demo "Thread A rules"'},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/v1/sessions/{sid}/commands/fx:skills", json={"input": "create demo dup"}
            ).status_code
            == 400
        )
        assert (
            "Thread A rules"
            in client.post(
                f"/v1/sessions/{sid}/commands/fx:skills", json={"input": "show demo"}
            ).json()["result"]["text"]
        )
        assert (
            client.post(
                f"/v1/sessions/{sid_b}/commands/fx:skills", json={"input": "show demo"}
            ).status_code
            == 400
        )
        with run_lock(app.state.acp_supervisor.lock_dir, sid):
            assert (
                client.post(
                    f"/v1/sessions/{sid}/commands/fx:skills", json={"input": "remove demo"}
                ).status_code
                == 409
            )
        assert (
            client.post(f"/v1/sessions/{sid}/commands/fx:skills", json={"input": "list"}).json()[
                "result"
            ]["text"]
            == "demo"
        )
        assert (
            client.post(
                f"/v1/sessions/{sid}/commands/fx:skills", json={"input": "remove demo"}
            ).status_code
            == 200
        )

        # /mcp and /workspace execute profile_command against the fake fx binary.
        monkeypatch.setattr(
            sandbox,
            "wrap_confined",
            lambda command, args, **_kw: sandbox.ConfinedSpawn(
                command=command,
                args=list(args),
                env_overlay={},
                popen_kwargs={},
                result=sandbox.SandboxResult(
                    mechanism=sandbox.MECHANISM_CODEX, active=True, reason="test", details={}
                ),
            ),
        )
        r_mcp_add = client.post(
            f"/v1/sessions/{sid}/commands/fx:mcp",
            json={"input": "add lab https://example.test/mcp"},
        )
        assert r_mcp_add.status_code == 200, r_mcp_add.text
        assert (
            client.post(f"/v1/sessions/{sid}/commands/fx:mcp", json={"input": "list"}).json()[
                "result"
            ]["text"]
            == "lab"
        )
        assert (
            client.post(
                f"/v1/sessions/{sid}/commands/fx:mcp", json={"input": "remove lab"}
            ).status_code
            == 200
        )

        r_ws_add = client.post(
            f"/v1/sessions/{sid}/commands/fx:workspace", json={"input": f"add {extra_dir}"}
        )
        assert (
            r_ws_add.status_code == 200
            and str(extra_dir.resolve()) in r_ws_add.json()["result"]["text"]
        )
        assert (
            client.post(
                f"/v1/sessions/{sid}/commands/fx:workspace", json={"input": "clear"}
            ).status_code
            == 200
        )


# ---------------------------------------------------------------------------
# 4. Changes, Files + HDF5 viewer, diff/commit/land/revert/push/PR, Rewind
# ---------------------------------------------------------------------------


def test_git_changes_diff_commit_land_revert_rewind_and_worktree_files_hdf5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_fx(monkeypatch, tmp_path, resume=True)
    repo, bare = init_git_repo_with_remote(tmp_path)
    app = build_acceptance_app(tmp_path, monkeypatch)
    (tmp_path / "outside_secret.txt").write_text("secret", encoding="utf-8")

    with TestClient(app) as client:
        # Repo inspection + plain workspace binding vs unbound refusal.
        assert client.get("/v1/code/repos/inspect", params={"path": str(repo)}).json()[
            "repo_root"
        ] == str(repo.resolve())
        not_repo = tmp_path / "plain_dir"
        not_repo.mkdir()
        assert (
            client.get("/v1/code/repos/inspect", params={"path": str(not_repo)}).status_code == 400
        )
        unbound_ws = app.state.workspaces.create(name="unbound").id
        assert (
            _err(client.post("/v1/code/sessions", json={"workspace_id": unbound_ws}))["error"]
            == "code_session_unbound"
        )
        bound_ws = app.state.workspaces.create(name="folder", root_path=str(not_repo)).id
        bound_sess = client.post("/v1/code/sessions", json={"workspace_id": bound_ws}).json()
        assert (
            bound_sess["metadata"]["code"]["worktree_path"],
            bound_sess["metadata"]["code"]["owns_worktree"],
        ) == (str(not_repo.resolve()), False)

        # Create worktree thread, write code + untracked + real HDF5 file + ignored/mention files.
        sess = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "create_worktree": True,
                "branch_name": "feat/accept-git",
                "title": "Git & Files",
            },
        ).json()
        sid = sess["id"]
        wt = Path(sess["metadata"]["code"]["worktree_path"])
        (wt / "main.py").write_text("x = 2\n", encoding="utf-8")
        (wt / "extra.txt").write_text("untracked\n", encoding="utf-8")
        (wt / ".gitignore").write_text("out/\n*.h5\n", encoding="utf-8")
        (wt / "out").mkdir()
        (wt / "out" / "main.log").write_text("ignored", encoding="utf-8")
        (wt / "src").mkdir()
        (wt / "src" / "domain_main.rs").write_text("fn main() {}\n", encoding="utf-8")
        (wt / "escape.txt").symlink_to(tmp_path / "outside_secret.txt")
        with h5py.File(wt / "sample.h5", "w") as h5:
            grp = h5.create_group("metrics")
            ds = grp.create_dataset("temp", data=[10.0, 20.0, 30.0])
            ds.attrs["units"] = "K"

        # Files scope (code:{sid}): lists worktree, reads files, blocks traversal/symlink, serves HDF5 via h5grove.
        files_url = f"/v1/workspaces/code:{sid}/files"
        listed = {
            row["path"] for row in client.get(files_url, params={"directory": ""}).json()["entries"]
        }
        assert {"README.md", "main.py", "sample.h5"} <= listed
        assert client.get(f"{files_url}/read", params={"path": "main.py"}).text == "x = 2\n"
        for bad in ("../outside_secret.txt", str(tmp_path / "outside_secret.txt"), "escape.txt"):
            assert client.get(f"{files_url}/read", params={"path": bad}).status_code == 403
        assert client.get("/v1/workspaces/code:sess_missing/files").status_code == 404

        h5_base = f"/v1/workspaces/code:{sid}/h5grove"
        meta = client.get(f"{h5_base}/meta", params={"file": "sample.h5", "path": "/metrics/temp"})
        assert meta.status_code == 200 and meta.json()["shape"] == [3]
        data = client.get(f"{h5_base}/data", params={"file": "sample.h5", "path": "/metrics/temp"})
        assert data.status_code == 200 and data.json() == [10.0, 20.0, 30.0]
        attr = client.get(f"{h5_base}/attr", params={"file": "sample.h5", "path": "/metrics/temp"})
        assert attr.status_code == 200 and attr.json()["units"] == "K"
        paths_res = client.get(f"{h5_base}/paths", params={"file": "sample.h5", "path": "/"})
        assert paths_res.status_code == 200 and "/metrics/temp" in paths_res.json()

        # @ mention search ranks filename matches first and excludes .gitignored files.
        refs = client.get(f"/v1/code/sessions/{sid}/references", params={"q": "MAIN"}).json()[
            "references"
        ]
        assert [r["id"] for r in refs] == ["main.py", "src/domain_main.rs"]
        (wt / "escape.txt").unlink()
        (wt / "sample.h5").unlink()
        (wt / ".gitignore").unlink()
        shutil.rmtree(wt / "out")
        shutil.rmtree(wt / "src")

        # Status, diff, busy-turn 409 guard, revert traversal 422, valid revert.
        assert {"main.py", "extra.txt"} <= {
            f["path"] for f in client.get(f"/v1/code/sessions/{sid}/git/status").json()["files"]
        }
        diff_body = client.get(f"/v1/code/sessions/{sid}/git/diff").json()
        assert "x = 2" in diff_body["diff_text"] and "untracked" in diff_body["diff_text"]
        with monkeypatch.context() as caps:
            caps.setenv("CLIO_CODE_DIFF_MAX_BYTES", "16")
            diff_url = f"/v1/code/sessions/{sid}/git/diff"
            limited = client.get(diff_url).json()
            assert limited["truncated"] and limited["diff_text"] == diff_body["diff_text"][:16]
            assert client.get(diff_url, params={"max_bytes": 0}).json()["diff_text"] == ""

        orig_active = app.state.acp_supervisor.is_active
        monkeypatch.setattr(app.state.acp_supervisor, "is_active", lambda s: s == sid)
        for route, body in (
            ("commit", {"message": "busy"}),
            ("land", {}),
            ("revert", {"paths": ["main.py"]}),
        ):
            res = client.post(f"/v1/code/sessions/{sid}/git/{route}", json=body)
            assert res.status_code == 409 and _err(res)["error"] == "code_turn_running"
        monkeypatch.setattr(app.state.acp_supervisor, "is_active", orig_active)

        assert (
            client.post(
                f"/v1/code/sessions/{sid}/git/revert", json={"paths": ["../bad"]}
            ).status_code
            == 422
        )
        assert client.post(
            f"/v1/code/sessions/{sid}/git/revert", json={"paths": ["extra.txt"]}
        ).json()["reverted_files"] == ["extra.txt"]

        # Commit -> land dirty/locked 409 -> squash land -> diverging conflict -> push -> PR refused.
        cm = client.post(
            f"/v1/code/sessions/{sid}/git/commit", json={"message": "update main.py"}
        ).json()
        assert len(cm["commit_sha"]) == 40 and cm["files_changed"] == ["main.py"]
        (repo / "main.py").write_text("x = 999\n", encoding="utf-8")
        assert (
            _err(client.post(f"/v1/code/sessions/{sid}/git/land", json={}))["error"]
            == "base_checkout_dirty"
        )
        git(repo, "checkout", "--", "main.py")
        lock = repo / ".git" / "index.lock"
        lock.touch()
        locked = client.post(f"/v1/code/sessions/{sid}/git/land", json={})
        lock.unlink()
        assert locked.status_code == 409 and _err(locked)["error"] == "base_checkout_locked"
        landed = client.post(f"/v1/code/sessions/{sid}/git/land", json={})
        assert landed.status_code == 200 and landed.json()["outcome"] == "squashed"
        assert (repo / "main.py").read_text(encoding="utf-8") == "x = 2\n"

        # Diverging edits return typed conflicts; push updates bare remote; PR reports remote_not_hosted.
        (repo / "main.py").write_text("x = 3\n", encoding="utf-8")
        git(repo, "commit", "-am", "base edit")
        (wt / "main.py").write_text("x = 4\n", encoding="utf-8")
        client.post(f"/v1/code/sessions/{sid}/git/commit", json={"message": "thread edit"})
        conflict = client.post(f"/v1/code/sessions/{sid}/git/land", json={}).json()
        assert (conflict["outcome"], conflict["conflicts"]) == ("conflicts", ["main.py"])
        pushed = client.post(f"/v1/code/sessions/{sid}/git/push", json={"remote": "origin"})
        assert pushed.status_code == 200 and pushed.json()["branch"] == "feat/accept-git"
        assert git(
            tmp_path, "--git-dir", str(bare), "rev-parse", "refs/heads/feat/accept-git"
        ) == git(wt, "rev-parse", "HEAD")
        which = shutil.which
        monkeypatch.setattr(
            "clio_agent.gact.code_git.publish.shutil.which",
            lambda name, **kw: "/usr/bin/gh" if name == "gh" else which(name, **kw),
        )
        pr = client.post(f"/v1/code/sessions/{sid}/git/pr", json={"title": "PR"})
        assert pr.status_code == 409 and _err(pr)["details"]["cause"] == "remote_not_hosted"

        # Unlanded delete guard, then discard=true cleans up worktree, branch, and browser pages.
        close_pages = Mock(return_value=1)
        monkeypatch.setattr("clio_agent.gact.browser.service.close_session", close_pages)
        (wt / "scratch.txt").write_text("draft\n", encoding="utf-8")
        assert client.delete(f"/v1/code/sessions/{sid}").status_code == 409
        gone = client.delete(f"/v1/code/sessions/{sid}", params={"discard": "true"})
        assert gone.status_code == 200 and not wt.exists()
        close_pages.assert_called_once_with(sid)

        # Merging base into thread leaves only the thread's own changes.
        m_sess = client.post(
            "/v1/code/sessions", json={"repo_path": str(repo), "create_worktree": True}
        ).json()
        m_sid, m_wt = m_sess["id"], Path(m_sess["metadata"]["code"]["worktree_path"])
        (m_wt / "main.py").write_text("x = 9\n", encoding="utf-8")
        client.post(f"/v1/code/sessions/{m_sid}/git/commit", json={"message": "m"})
        (repo / "base_only.py").write_text("y = 1\n", encoding="utf-8")
        git(repo, "add", "base_only.py")
        git(repo, "commit", "-m", "base work")
        git(m_wt, "merge", "--no-edit", m_sess["metadata"]["code"]["base_branch"])
        assert [
            f["path"] for f in client.get(f"/v1/code/sessions/{m_sid}/git/status").json()["files"]
        ] == ["main.py"]
        assert (
            "base_only.py"
            not in client.get(f"/v1/code/sessions/{m_sid}/git/diff").json()["diff_text"]
        )

        # Removed worktree reports code_worktree_missing on git routes AND persists refusal on /turns.
        g_sess = client.post(
            "/v1/code/sessions", json={"repo_path": str(repo), "engine_id": "fake-acp"}
        ).json()
        g_sid, g_wt = g_sess["id"], Path(g_sess["metadata"]["code"]["worktree_path"])
        git(repo, "worktree", "remove", str(g_wt))
        assert (
            _err(client.get(f"/v1/code/sessions/{g_sid}/git/status"))["error"]
            == "code_worktree_missing"
        )
        r_gone_turn = client.post(f"/v1/code/sessions/{g_sid}/turns", json={"prompt": "hi"})
        assert (
            r_gone_turn.status_code == 409 and _err(r_gone_turn)["error"] == "code_worktree_missing"
        )
        assert app.state.messages[g_sid][-1].stop_reason == "error"

        # Paired Rewind: atomic rollback on fork/IO error, then repeatable rewind restores worktree + transcript.
        rw_wt = tmp_path / "rw_thread"
        git(repo, "worktree", "add", "-b", "rw-branch", str(rw_wt))
        rw_sess = app.state.sessions.create(
            workspace_id="ws_default",
            metadata={
                "session_kind": "code",
                "code": {
                    "owns_worktree": True,
                    "worktree_path": str(rw_wt),
                    "repo_root": str(repo),
                    "branch": "rw-branch",
                    "engine_id": "fx",
                    "auth_mode": "proxy",
                    "acp_session_id": "original",
                },
            },
        )
        rw_sid = rw_sess.id
        point = capture(rw_wt, rw_sid)
        (rw_wt / "main.py").write_text("staged")
        git(rw_wt, "add", "main.py")
        (rw_wt / "note").write_text("B only")
        app.state.sessions.update(
            rw_sid,
            metadata_patch={
                POINTS: {
                    "a": {"ref": point, "pin": "same", "fork_id": "frozen", "history_turns": 1}
                }
            },
        )
        rows = [
            Message(
                id=k, turn_id=k, role="assistant", session_id=rw_sid, created_at="", updated_at=""
            )
            for k in ("a", "b")
        ]
        app.state.messages[rw_sid] = rows
        fail_io = True

        def replace_msgs(a: FastAPI, key: str, messages: list[Message]) -> None:
            a.state.messages[key] = messages
            if fail_io and key == rw_sid and len(messages) == 1:
                raise OSError("transcript write interrupted")

        app.state.gact_deps = dataclasses.replace(
            app.state.gact_deps, replace_session_messages=replace_msgs
        )
        monkeypatch.setattr(turn_ledger, "binary_pin", lambda _: "same")
        monkeypatch.setattr(
            turn_ledger.fx_adapter,
            "fork_session",
            Mock(
                side_effect=[
                    AcpError("missing fork", reason="checkpoint_fork_failed"),
                    *[{"fork_id": "clone", "history_turns": 1}] * 3,
                ]
            ),
        )
        monkeypatch.setattr(
            app.state.acp_supervisor,
            "start_or_resume",
            AsyncMock(return_value=Mock(acp_session_id="clone", idle_timer=None)),
        )
        rw_url, rw_body = f"/v1/code/sessions/{rw_sid}/rewind", {"turn_id": "a", "mode": "paired"}
        for reason in ("checkpoint_fork_failed", "checkpoint_io_failed"):
            r_err = client.post(rw_url, json=rw_body)
            assert (r_err.status_code, _err(r_err)["error"]) == (409, reason)
            assert app.state.messages[rw_sid] == rows
            assert (rw_wt / "note").read_text() == "B only"
        fail_io = False
        for _ in range(2):
            assert client.post(rw_url, json=rw_body).status_code == 200
            assert app.state.messages[rw_sid] == rows[:1]
            assert app.state.sessions.get(rw_sid).metadata["code"]["acp_session_id"] == "clone"
            assert git(rw_wt, "status", "--short") == ""

        # Deleting stops terminal before retiring worktree and blocks mid-delete turns.
        order: list[str] = []
        retiring, resume_del = threading.Event(), threading.Event()

        async def close_term(_sid: str) -> bool:
            order.append("terminal")
            return False

        def slow_retire(code: Any, **kw: Any) -> Any:
            order.append("retire")
            retiring.set()
            resume_del.wait(10)
            return retire_thread(code, **kw)

        monkeypatch.setattr(app.state.code_terminals, "close", close_term)
        monkeypatch.setattr("clio_agent.gact.routes.code_sessions.retire_thread", slow_retire)
        d_sid = client.post("/v1/code/sessions", json={"repo_path": str(repo)}).json()["id"]
        del_res: list[int] = []
        del_thread = threading.Thread(
            target=lambda: del_res.append(client.delete(f"/v1/code/sessions/{d_sid}").status_code)
        )
        del_thread.start()
        assert retiring.wait(10)
        mid = client.post(f"/v1/code/sessions/{d_sid}/turns", json={"prompt": "hi"})
        assert mid.status_code == 409 and _err(mid)["error"] == "code_session_retiring"
        resume_del.set()
        del_thread.join(timeout=10)
        assert del_res == [200] and order == ["terminal", "retire"]


# ---------------------------------------------------------------------------
# 5. Terminal (one per session, history across killed shell) & Browser preview
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminals only")
def test_terminal_history_and_browser_port_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.websockets import WebSocketDisconnect

    install_fake_fx(monkeypatch, tmp_path, resume=True)
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setenv("PS1", "shell-ready> ")
    app = build_acceptance_app(tmp_path, monkeypatch)
    folder = tmp_path / "term_folder"
    folder.mkdir()
    output_pipe = folder / "job-output"
    os.mkfifo(output_pipe)

    with TestClient(app) as client:
        wid = app.state.workspaces.create(name="term", root_path=str(folder)).id
        sid = client.post("/v1/code/sessions", json={"workspace_id": wid}).json()["id"]
        preview_url = f"/v1/code/sessions/{sid}/previews"

        # Preview refuses invalid ports (422) and closed terminal (409).
        for bad in ({"port": 0}, {"port": True}, {"port": 5173, "host": "localhost"}):
            assert client.post(preview_url, json=bad).status_code == 422
        assert _err(client.post(preview_url, json={"port": 5173}))["error"] == "terminal_not_open"

        # Open terminal (one per session): cwd, resize, bad message, viewer reconnect replay,
        # live Browser port preview publish + unpublish, exit & respawn, delete kills child job.
        ws_url = f"/v1/sessions/{sid}/terminal/stream?cols=100&rows=30"
        with client.websocket_connect(ws_url, subprotocols=["clio.terminal.v1"]) as ws:
            ready = json.loads(ws.receive_text())
            assert (ready["type"], ready["cwd"], ready["running"]) == ("ready", str(folder), True)
            read_ws_until(ws, "shell-ready> ")
            ws.send_text(json.dumps({"type": "input", "data": "pwd; stty size\n"}))
            out, _ = read_ws_until(ws, "30 100")
            assert str(folder.resolve()) in out
            ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
            ws.send_text(json.dumps({"type": "input", "data": "stty size\n"}))
            read_ws_until(ws, "40 120")
            ws.send_text(json.dumps({"type": "resize", "cols": "bad", "rows": 40}))
            _, ctrls = read_ws_until(ws, control="error")
            assert ctrls[-1]["reason"] == "terminal_bad_message"

            # Publish and unpublish a Browser port preview against the running session terminal.
            svc = Mock()
            svc.app = app
            svc.submit.side_effect = lambda coro: asyncio.run_coroutine_threadsafe(
                coro, asyncio.get_running_loop()
            )
            svc.state.return_value = {
                "id": "p_prev",
                "url": "http://127.0.0.1:4173",
                "preview_port": 4173,
            }
            record = PageRecord("p_prev", sid, "", "", Mock(), asyncio.Lock(), preview_port=4173)
            fake_prev = SimpleNamespace(
                svc=svc, record=record, forward=Mock(port=4173), close=AsyncMock()
            )
            monkeypatch.setattr(Preview, "open", AsyncMock(return_value=fake_prev))
            monkeypatch.setattr("clio_agent.gact.browser.preview.service", lambda: svc)
            pub = client.post(preview_url, json={"port": 4173})
            assert pub.status_code == 200 and pub.json()["port"] == 4173
            assert pub.json()["page"]["id"] == "p_prev"
            assert client.delete(f"{preview_url}/4173").status_code == 204
            assert client.delete(f"{preview_url}/4173").status_code == 404

        first_pid = client.get(f"/v1/sessions/{sid}/terminal").json()["pid"]
        with client.websocket_connect(ws_url, subprotocols=["clio.terminal.v1"]) as ws:
            json.loads(ws.receive_text())
            read_ws_until(ws, "40 120")
            ws.send_text(json.dumps({"type": "input", "data": "exit 3\n"}))
            _, ctrls = read_ws_until(ws, control="exit")
            assert ctrls[-1]["exit_code"] == 3
        assert client.get(f"/v1/sessions/{sid}/terminal").json()["running"] is False

        with ExitStack() as stack:
            with client.websocket_connect(ws_url, subprotocols=["clio.terminal.v1"]) as ws:
                restarted = json.loads(ws.receive_text())
                assert restarted["running"] is True and restarted["pid"] != first_pid
                read_ws_until(ws, "shell-ready> ")
                shell = psutil.Process(restarted["pid"])
                ws.send_json(
                    {"type": "input", "data": "(printf R; exec sleep 300) >job-output &\n"}
                )
                job = stack.enter_context(output_pipe.open("rb", buffering=0))
                assert job.read(1) == b"R"
            assert client.delete(f"/v1/code/sessions/{sid}").status_code == 200
            assert select.select([job], [], [], 5)[0] and job.read(1) == b""
            assert not shell.is_running() or shell.status() == psutil.STATUS_ZOMBIE

        # Auth guards: unknown session 4404, remote without token 4403, other user 4401.
        with client.websocket_connect("/v1/sessions/nope/terminal/stream") as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
            assert closed.value.code == 4404
        for address, same_user, code, reason in (
            ("203.0.113.10", True, 4403, "remote_code_requires_token"),
            ("127.0.0.1", False, 4401, "authentication_required"),
        ):
            app.state.peer_address_getter = lambda _s, a=address: a
            app.state.peer_user_check = lambda _s, u=same_user: u
            with client.websocket_connect("/v1/sessions/nope/terminal/stream") as ws:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_text()
                assert (closed.value.code, closed.value.reason) == (code, reason)
        app.state.peer_address_getter = lambda _s: "127.0.0.1"
        app.state.peer_user_check = lambda _s: True

        # Bash reads rc, isolates history from parent & other threads, keeps history across kill -KILL.
        bhome = tmp_path / "bash_home"
        bhome.mkdir()
        (bhome / ".bashrc").write_text(
            "if [[ -n $BLE_SESSION_ID ]]; then echo stale-editor; fi\n"
            "alias confirm='echo rc-working'\nHISTFILE=~/.bash_history\n"
            "PROMPT_COMMAND=('PS1=\"term-ready> \"')\n"
        )
        (bhome / ".bash_history").write_text("person-private-command\n")
        monkeypatch.setenv("HOME", str(bhome))
        monkeypatch.setenv("SHELL", "/bin/bash")
        monkeypatch.setenv("BLE_SESSION_ID", "parent-tty")
        sids = [app.state.sessions.create(workspace_id=wid).id for _ in range(2)]
        for tsid, first_open in [(sids[0], True), (sids[1], True), (sids[0], False)]:
            with client.websocket_connect(f"/v1/sessions/{tsid}/terminal/stream") as ws:
                assert ws.receive_json()["type"] == "ready"
                startup, _ = read_ws_until(ws, "term-ready>")
                assert "stale-editor" not in startup
                ws.send_json({"type": "input", "data": "history; confirm\n"})
                hist, _ = read_ws_until(ws, "rc-working\r\n")
                assert "person-private-command" not in hist
                assert ("thread-marker" not in hist) is first_open
                ws.send_json({"type": "input", "data": "echo thread-marker; :\n"})
                read_ws_until(ws, "term-ready>")
                ws.send_json({"type": "input", "data": "kill -KILL $$\n"})
                read_ws_until(ws, control="exit")
        assert (bhome / ".bash_history").read_text() == "person-private-command\n"

    # Fenced shell keeps cache/state/runtime writable (including masked runtime dir on Linux).
    monkeypatch.setattr("clio_agent.paths.user_cache_dir", lambda: tmp_path / "cache")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    wt = tmp_path / "fenced_wt"
    wt.mkdir()
    cache = paths.workspace_cache_dir(str(wt))
    monkeypatch.setattr(
        sandbox,
        "wrap_confined",
        lambda _c, _a, *, write_roots, **_: sandbox.ConfinedSpawn(
            command="/bin/sh",
            args=["-c", 'printf "%s\\n" "$XDG_CACHE_HOME" "$XDG_STATE_HOME" "$XDG_RUNTIME_DIR"'],
            env_overlay={"XDG_CACHE_HOME": str(cache)},
            popen_kwargs={},
            result=sandbox.SandboxResult(
                mechanism=sandbox.MECHANISM_CODEX, active=True, reason="fence_active", details={}
            ),
        ),
    )
    monkeypatch.setattr(
        sandbox_codex_profile, "linux_control_socket_masks", lambda _r: [os.path.realpath(runtime)]
    )

    async def _run_fenced() -> list[str]:
        owner = CodeTerminalOwner()
        term = await owner.open("sess_f", str(wt), cols=80, rows=24)
        try:
            await asyncio.wait_for(term.exited.wait(), 10)
            return term.scrollback.decode().splitlines()
        finally:
            await owner.shutdown()

    lines = asyncio.run(_run_fenced())
    assert lines == [
        str(cache / "terminal"),
        str(cache / "state"),
        str(cache / "run" if sys.platform.startswith("linux") else runtime),
    ]


# ---------------------------------------------------------------------------
# 6. Delegation (CodeTask/CodeReport), Send to Agent handoff, fx questions in
#    dock, clio_ask_agent, and Code-owned repo refusal to Agent's shell
# ---------------------------------------------------------------------------


def test_delegation_handoff_questions_clio_ask_agent_and_code_owned_repo_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_fx(monkeypatch, tmp_path, resume=True)
    ws = tmp_path / "workspace"
    repo = init_git_repo(ws / "repo")
    app = build_acceptance_app(tmp_path, monkeypatch, workspace=ws)
    accepted = _stub_agent_acceptance(app, monkeypatch, reply="42 K")
    monkeypatch.setattr(
        "clio_agent.gact.conversation_copy.create_branch",
        lambda app_, source, **kw: app_.state.sessions.create(
            workspace_id=source.workspace_id, title=kw["title"], parent_session_id=source.id
        ),
    )

    with TestClient(app) as client:
        history = app.state.task_history
        parent = app.state.sessions.create(
            workspace_id="ws_default",
            title="Research Agent",
            approval_mode="bypass",
            model={"provider_id": "openai", "model_id": "gpt-4o-mini"},
        )
        anchor = anchor_assignment(app, parent.id, "Research Agent")
        caller = SimpleNamespace(human_id=app.state.human_principal, session_id=parent.id)

        def settled_snap(handle: str) -> Any:
            return until(
                lambda: (
                    s
                    if (s := history.task_snapshot(handle)) is not None
                    and s.terminal_at is not None
                    else None
                ),
                f"task {handle} settled",
            )

        # #18 Delegation: CodingEngine subagent kind (no ACP side path without declaration),
        # typed CodeTask (rejects typo), edits repo, settles with CodeReport + mails parent.
        declared = SimpleNamespace(
            subagents=[{"id": "code", "kind": "coding_engine", "engine": "fx"}]
        )
        empty = SimpleNamespace(subagents=[])
        assert find_coding_engine(declared, "code") is not None
        assert find_coding_engine(declared, "acp") is not None
        assert find_coding_engine(declared, "acp:codex") is None
        assert find_coding_engine(declared, "coder", {"owner": "acp"}) is not None
        assert find_coding_engine(declared, "coder", None) is None
        assert find_coding_engine(empty, "acp") is None
        bad_task = client.portal.call(
            lambda: app.state.acp_tasks.spawn(
                caller,
                "x",
                "inv_bad",
                strategy={"owner": "acp", "repo_path": str(repo), "acceptence": ["pytest"]},
            )
        )
        assert (bad_task["accepted"], bad_task["reason"]) == (False, "invalid_code_task")

        spawned = client.portal.call(
            lambda: app.state.acp_tasks.spawn(
                caller,
                "edit:notes.txt:hello from child",
                "inv_edit",
                engine_id="fx",
                name="edit-worker",
                strategy={"owner": "acp", "repo_path": str(repo), "create_worktree": False},
            )
        )
        snap = settled_snap(spawned["handle"])
        assert (snap.status, snap.raw_status, snap.owner.parent_handle) == (
            "completed",
            "end_turn",
            anchor.handle,
        )
        report_blob = history.read_content(snap.result)
        assert [f["path"] for f in report_blob["code"]["files"]] == ["notes.txt"]
        assert "+hello from child" in report_blob["code"]["diff"]
        assert report_blob["answer"].startswith("edited:notes.txt")
        until(
            lambda: any(m.handle == snap.handle for m in history.session_mail(parent.id)),
            "child result published to parent",
        )

        # Owner cancel vs person Stop attribution + mid-run steer via acp_tasks.message.
        c_spawn = client.portal.call(
            lambda: app.state.acp_tasks.spawn(
                caller,
                "slow_cancel",
                "inv_c",
                engine_id="fx",
                strategy={"owner": "acp", "repo_path": str(repo), "create_worktree": False},
            )
        )
        until(
            lambda: app.state.acp_supervisor.is_active(c_spawn["session_id"]), "cancel child active"
        )
        client.portal.call(lambda: app.state.acp_tasks.cancel(c_spawn["handle"], caller=caller))
        assert settled_snap(c_spawn["handle"]).status == "cancelled"

        # Stop while the turn is being recorded, before the engine has a prompt to cancel.
        recording, release = threading.Event(), threading.Event()
        open_turn = turn_ledger.open_turn

        async def hold_turn(*args: Any, **kwargs: Any) -> turn_ledger.OpenTurn:
            turn = await open_turn(*args, **kwargs)
            recording.set()
            assert await asyncio.to_thread(release.wait, 10)
            return turn

        with monkeypatch.context() as gate:
            gate.setattr(turn_ledger, "open_turn", hold_turn)
            p_spawn = client.portal.call(
                lambda: app.state.acp_tasks.spawn(
                    caller,
                    "edit:cancelled.txt:must not run",
                    "inv_p",
                    engine_id="fx",
                    strategy={"owner": "acp", "repo_path": str(repo), "create_worktree": False},
                )
            )
            assert recording.wait(10)
            try:
                stopped = client.post(f"/v1/code/sessions/{p_spawn['session_id']}/cancel")
                assert stopped.json()["cancelled"]
            finally:
                release.set()
        p_snap = settled_snap(p_spawn["handle"])
        assert not (repo / "cancelled.txt").exists()
        assert (
            "**Stopped** by the person in the Code session"
            in history.read_content(p_snap.result)["answer"]
        )

        s_spawn = client.portal.call(
            lambda: app.state.acp_tasks.spawn(
                caller,
                "slow_steer",
                "inv_s",
                engine_id="fx",
                strategy={"owner": "acp", "repo_path": str(repo), "create_worktree": False},
            )
        )
        until(
            lambda: app.state.acp_supervisor.is_active(s_spawn["session_id"]), "steer child active"
        )
        steered = client.portal.call(
            lambda: app.state.acp_tasks.message(s_spawn["session_id"], "Call it --range.")
        )
        assert steered["accepted"] is True
        s_snap = settled_snap(s_spawn["handle"])
        assert "steered:Call it --range." in history.read_content(s_snap.result)["answer"]

        # #11 fx questions in the shared dock + #20 clio_ask_agent through real HTTP clio-bridge!
        # Use a delegated Code thread bound to the parent Agent so both ask_user_question and clio_ask_agent work.
        del_sid = s_spawn["session_id"]
        _start_bg_turn(client, del_sid, "bridge_ask_user:Which input?")
        q_card = wait_interaction(client, del_sid, "question")
        r_ans = client.post(
            f"/v1/sessions/{del_sid}/interactions/{q_card['id']}/respond",
            json={
                "action": "answer",
                "metadata": {
                    "answers": {
                        "q2": {"answer": "Parquet"},
                        "q1": {"selected_options": ["CSV"]},
                    }
                },
            },
        )
        assert r_ans.status_code == 200, r_ans.text
        _wait_idle(app, del_sid)
        q_reply = json.loads(_replies(app, del_sid)[-1])
        q_text = q_reply["content"][0]["text"]
        assert json.loads(q_text) == [
            {"question": "Which input?", "answer": "CSV"},
            {"question": "Output format?", "answer": "Parquet"},
        ]

        # Cancelling a question in the dock returns question_cancelled to fx.
        _start_bg_turn(client, del_sid, "bridge_ask_user:Cancel me?")
        q_cancel_card = wait_interaction(client, del_sid, "question")
        assert (
            client.post(
                f"/v1/sessions/{del_sid}/interactions/{q_cancel_card['id']}/respond",
                json={"action": "cancel"},
            ).status_code
            == 200
        )
        _wait_idle(app, del_sid)
        assert "question_cancelled" in _replies(app, del_sid)[-1]

        # Outside an active turn, ask_user_question is refused with question_turn_not_active.
        async def _ask_outside() -> str:
            bridge = CodeBridge(app)
            server, *_ = await bridge.attach(del_sid)
            headers = {h["name"]: h["value"] for h in server["headers"]}
            try:
                async with Client(StreamableHttpTransport(server["url"], headers=headers)) as c:
                    res = await c.call_tool(
                        "ask_user_question",
                        {
                            "questions": [
                                {"question": "Hi?", "options": [{"label": "Yes"}, {"label": "No"}]}
                            ]
                        },
                        raise_on_error=False,
                    )
                    return res.content[0].text if res.is_error else ""
            finally:
                await bridge.aclose()

        assert "question_turn_not_active" in client.portal.call(_ask_outside)

        # #20 clio_ask_agent: fake fx calls clio-bridge's clio_ask_agent over HTTP -> returns parent Agent's answer!
        r_ask_agent = client.post(
            f"/v1/code/sessions/{del_sid}/turns",
            json={"prompt": "bridge_ask_agent:What temperature unit?"},
        )
        assert r_ask_agent.status_code == 200, r_ask_agent.text
        assert "42 K" in r_ask_agent.json()["text"]

        # Standalone Code thread (no parent Agent) gets a typed refusal from clio_ask_agent.
        lone_sid = client.post(
            "/v1/code/sessions",
            json={
                "repo_path": str(repo),
                "create_worktree": False,
                "engine_id": "fx",
                "auth_mode": "proxy",
                "model": {"provider_id": "openai", "model_id": "gpt-4o-mini"},
            },
        ).json()["id"]
        r_lone_ask = client.post(
            f"/v1/code/sessions/{lone_sid}/turns",
            json={"prompt": "bridge_ask_agent:Who is parent?"},
        )
        assert (
            r_lone_ask.status_code == 200 and "no_agent_conversation" in r_lone_ask.json()["text"]
        )

        # #19 Send to Agent keeping intent (Agent -> Code -> Agent, plus standalone Code -> new Agent).
        agent_parent = app.state.sessions.create(
            workspace_id="ws_default",
            title="Planner",
            approval_mode="auto-edits",
            model={"provider_id": "openai", "model_id": "gpt-4o-mini"},
        )
        to_code = client.post(
            "/v1/code/sessions/handoff",
            json={
                "source_session_id": agent_parent.id,
                "repo_path": str(repo),
                "create_worktree": True,
                "engine_id": "fx",
                "prompt": "Write report.txt",
                "acceptance": ["pytest -q"],
                "approval_mode": "bypass",
                "start_turn": False,
            },
        ).json()
        code_sid = to_code["session_id"]
        assert (to_code["title"], to_code["approval_mode"]) == ("Write report.txt", "auto-edits")
        assert session_kind(app.state.sessions.get(code_sid)) == "code"
        assert (
            client.post(
                f"/v1/code/sessions/{code_sid}/turns", json={"prompt": "edit:report.txt:done\n"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/v1/code/sessions/{code_sid}/turns", json={"prompt": "run:pytest -q"}
            ).status_code
            == 200
        )
        to_agent = client.post(
            f"/v1/code/sessions/{code_sid}/handoff",
            json={"target_session_id": agent_parent.id, "note": "report ready"},
        ).json()
        assert to_agent["session_id"] == agent_parent.id
        assert to_agent["report"]["acceptance"] == ["pytest -q"]
        assert "report.txt" in [f["path"] for f in to_agent["report"]["files"]]
        assert accepted[-1][0] == agent_parent.id
        handoff_text = (
            next(
                m
                for m in app.state.messages[agent_parent.id]
                if m.id == to_agent["handoff_message_id"]
            )
            .parts[0]
            .text
        )
        assert "Goal: Write report.txt" in handoff_text
        assert "Note: report ready" in handoff_text
        assert "`pytest -q` (exit 0)" in handoff_text
        # Omitting target continues the originating Agent conversation.
        assert (
            client.post(f"/v1/code/sessions/{code_sid}/handoff", json={}).json()["session_id"]
            == agent_parent.id
        )

        # Standalone Code thread opens a new Agent session with defaults and reuses it on repeat handoff.
        app.state.session_defaults.update(
            UpdateSessionDefaultsRequest(provider_id="codex", model_id="gpt-6.2-sol")
        )
        new_ag = client.post(f"/v1/code/sessions/{lone_sid}/handoff", json={}).json()["session_id"]
        assert app.state.sessions.get(new_ag).model == {
            "provider_id": "codex",
            "model_id": "gpt-6.2-sol",
        }
        assert (
            client.post(f"/v1/code/sessions/{lone_sid}/handoff", json={}).json()["session_id"]
            == new_ag
        )

    # #21 Code-owned repo refused to Agent's shell: repo leaves write roots, refusal names spawn_agent_task.
    notes = tmp_path / "notes"
    notes.mkdir()
    policy = SimpleNamespace(allowed_roots=[repo, notes], write_roots=[])
    with write_scope.tool_code_owns_repositories_context(True):
        shell_roots = sandbox.effective_write_roots(
            sandbox.PROFILE_SHELL, policy=policy, workspace_root=str(repo)
        )
        assert repo not in shell_roots and notes in shell_roots
        boundary = diagnose_confined(
            sandbox.SandboxResult(
                mechanism="landlock",
                active=True,
                reason="",
                details={"write_roots": [str(p) for p in shell_roots]},
            ),
            exit_code=1,
            stderr=f"sh: 1: cannot create {repo / 'calc.py'}: Permission denied",
            command="echo x > calc.py",
            cwd=repo,
        )
    assert boundary is not None and boundary["request_roots"] == []
    assert f"{repo} is a git repository" in boundary["message"]
    assert "spawn_agent_task" in boundary["message"] and "agent acp" in boundary["message"]


# ---------------------------------------------------------------------------
# 7. Engine crash, forced stop, startup stop/steer, and server shutdown
# ---------------------------------------------------------------------------


def test_engine_crash_stop_and_shutdown_resilience(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_fx(
        monkeypatch,
        tmp_path,
        resume=True,
        steer_style="fx",
        sessions_file=tmp_path / "crash_sessions.json",
    )
    repo = init_git_repo(tmp_path / "repo")
    app = build_acceptance_app(tmp_path, monkeypatch)

    with TestClient(app) as client:
        sid = client.post(
            "/v1/code/sessions",
            json={"repo_path": str(repo), "engine_id": "fake-acp", "approval_mode": "ask"},
        ).json()["id"]
        first_acp = client.post(
            f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:hi"}
        ).json()["acp_session_id"]

        # Crash mid-turn -> process_exited + stderr tail; crash while asking -> engine_exited; next turn recovers.
        c_cr = app.state.bus.latest_event_id(sid)
        r_cr = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "crash"})
        assert r_cr.status_code == 502 and _err(r_cr)["error"] == "process_exited"
        assert events_of(app, sid, "code.turn.completed", c_cr)[-1]["reason"] == "process_exited"

        c_ca = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "crash_ask")
        ask_card = wait_interaction(client, sid, "permission")
        _wait_idle(app, sid)
        [ca_ev] = events_of(app, sid, "code.permission.cancelled", c_ca)
        assert (ca_ev["permission_id"], ca_ev["reason"]) == (
            ask_card["id"].removeprefix("permission:"),
            "engine_exited",
        )
        r_back = client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:back"})
        assert r_back.status_code == 200 and r_back.json()["text"] == "back"
        assert r_back.json()["acp_session_id"] == first_acp

        # SIGTERM during uvicorn server shutdown reads server_shutdown and fails pending steer cleanly.
        c_sd = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "slow_cancel")
        assert (
            client.post(f"/v1/code/sessions/{sid}/steer", json={"text": "go"}).json()["delivery"]
            == "steer"
        )
        app.state.uvicorn_server = SimpleNamespace(should_exit=True)
        app.state.acp_supervisor._workers[sid].client._process.send_signal(signal.SIGTERM)
        _wait_idle(app, sid)
        del app.state.uvicorn_server
        assert events_of(app, sid, "code.turn.completed", c_sd)[-1]["reason"] == "server_shutdown"
        assert events_of(app, sid, "code.worker.exited", c_sd)[-1]["reason"] == "server_shutdown"

        # Wedged engine (deaf_cancel): Stop force-stops after grace and thread recovers on next turn.
        monkeypatch.setattr(supervisor_mod, "_CANCEL_GRACE_S", 0.3)
        c_df = app.state.bus.latest_event_id(sid)
        _start_bg_turn(client, sid, "deaf_cancel")
        pid = app.state.acp_supervisor._workers[sid].client._process.pid
        assert client.post(f"/v1/code/sessions/{sid}/cancel").json()["cancelled"] is True
        _wait_idle(app, sid)
        assert events_of(app, sid, "code.worker.exited", c_df)[-1]["reason"] == "engine_stop_forced"
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert (
            client.post(f"/v1/code/sessions/{sid}/turns", json={"prompt": "echo:again"}).status_code
            == 200
        )

        # Stop while mute engine never answers initialize kills PID and records cancelled marker + steer settled.
        pid_file = tmp_path / "mute.pid"
        _mute_engine(pid_file)
        m_sid = client.post(
            "/v1/code/sessions", json={"repo_path": str(repo), "engine_id": "mute-acp"}
        ).json()["id"]
        res_m = client.post(
            f"/v1/code/sessions/{m_sid}/turns", json={"prompt": "hi", "wait": False}
        )
        assert res_m.status_code == 202
        mute_pid = int(until(lambda: pid_file.read_text() if pid_file.exists() else "", "mute pid"))
        assert (
            client.post(f"/v1/code/sessions/{m_sid}/steer", json={"text": "also"}).json()[
                "delivery"
            ]
            == "queued"
        )
        assert client.post(f"/v1/code/sessions/{m_sid}/cancel").json()["cancelled"] is True
        _wait_idle(app, m_sid)
        with pytest.raises(ProcessLookupError):
            os.kill(mute_pid, 0)
        assert events_of(app, m_sid, "code.steer.settled")[-1]["reason"] == "turn_cancelled"

        # Steer sent while engine is still starting joins that turn once open.
        open_orig = supervisor_mod.worker.open_acp_session
        opening, release = threading.Event(), threading.Event()

        async def _held_open(*args: Any) -> bool:
            opening.set()
            await asyncio.to_thread(release.wait, 10)
            return await open_orig(*args)

        monkeypatch.setattr(supervisor_mod.worker, "open_acp_session", _held_open)
        st_sid = client.post(
            "/v1/code/sessions", json={"repo_path": str(repo), "engine_id": "fake-acp"}
        ).json()["id"]
        assert (
            client.post(
                f"/v1/code/sessions/{st_sid}/turns", json={"prompt": "slow_steer", "wait": False}
            ).status_code
            == 202
        )
        assert opening.wait(10)
        assert (
            client.post(f"/v1/code/sessions/{st_sid}/steer", json={"text": "joined"}).json()[
                "delivery"
            ]
            == "queued"
        )
        release.set()
        _wait_idle(app, st_sid)
        assert "steered:joined" in _replies(app, st_sid)[-1]
