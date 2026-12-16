"""Deterministic unit tests for M1 ACP core seams."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from clio_agent.arc.task_types import BackendReference
from clio_agent.gact.acp import engine_model, fx_adapter, turn_ledger, worker
from clio_agent.gact.acp.engines import mode_request, resolve_engine
from clio_agent.gact.acp.fx_adapter import prepare_fx_home
from clio_agent.gact.acp.turn_ledger import OpenTurn, TurnAccumulator, apply_acp_update
from clio_agent.gact.acp.types import AcpEngineSpec, AcpError, AcpUsage


def test_backend_reference_acp_validates_and_serializes() -> None:
    ref = BackendReference(
        owner="acp",
        server="fx",
        session="acp_1234",
        transport="stdio",
        placement="local",
    )
    assert ref.owner == "acp"
    dumped = ref.model_dump()
    assert dumped["owner"] == "acp"
    assert dumped["server"] == "fx"
    assert dumped["session"] == "acp_1234"
    roundtripped = BackendReference.model_validate_json(ref.model_dump_json())
    assert roundtripped == ref


def test_engine_hook_diagnostics_never_forward_free_text_or_untrusted_data() -> None:
    frame = {
        "version": 1,
        "contentCaptured": False,
        "type": "model.start",
        "stepIndex": 0,
        "timestamp": 123,
        "data": {"input": "sensitive"},
        "turnId": "sensitive",
    }
    assert fx_adapter.hook_frame(frame) == {"event": "model.start", "step": 0, "timestamp": 123}
    for field in ("version", "type", "stepIndex", "timestamp"):
        assert fx_adapter.hook_frame({**frame, field: "sensitive"}) == {
            "reason": "unsupported_hook_frame"
        }
    assert fx_adapter.hook_frame({**frame, "contentCaptured": True}) == {
        "reason": "hook_content_not_disabled"
    }


def test_prepare_fx_home_never_writes_raw_token_and_locks_env(tmp_path: Path) -> None:
    fx_home, env = prepare_fx_home(
        tmp_path,
        "sess_fx_1",
        proxy_url="http://127.0.0.1:45678/v1",
        proxy_token_env="CLIO_ACP_PROXY_TOKEN",
        model_id="gpt-4o-mini",
        bridge_questions=True,
    )

    settings_path = fx_home / "settings.json"
    raw_text = settings_path.read_text(encoding="utf-8")

    parsed = json.loads(raw_text)
    assert parsed["permission"] == {"ask_user_question": "deny"}
    provider = parsed["providers"]["clio_proxy"]
    assert provider["protocol"] == "openai-chat-completions"
    assert provider["auth"] == {"type": "bearer", "env": "CLIO_ACP_PROXY_TOKEN"}

    assert env["FX_HOME"] == str(fx_home)
    assert env["FX_PERMISSION_MODE"] == "ask"
    assert env["TMPDIR"] == str(fx_home / "tmp")
    assert env["XDG_CACHE_HOME"] == str(fx_home / "cache")
    assert "127.0.0.1" in env["NO_PROXY"]
    assert "localhost" in env["NO_PROXY"]
    assert "auto_compact_percent" not in parsed and "context_limits" not in parsed


def test_fx_profile_takes_clios_context_settings_as_fx_checks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_CODE_FX_AUTO_COMPACT_PERCENT", "40")
    limits = {"mcp_description_bytes": 2048, "skill_file_bytes": "off"}
    monkeypatch.setenv("CLIO_CODE_FX_CONTEXT_LIMITS", json.dumps(limits))
    fx_home, _ = prepare_fx_home(
        tmp_path, "sess_fx_2", proxy_url=None, proxy_token_env="T", model_id="m"
    )
    parsed = json.loads((fx_home / "settings.json").read_text(encoding="utf-8"))
    assert (parsed["auto_compact_percent"], parsed["context_limits"]) == (40, limits)
    for env, value in (
        ("CLIO_CODE_FX_AUTO_COMPACT_PERCENT", "90"),
        ("CLIO_CODE_FX_CONTEXT_LIMITS", '{"mcp_bytes": 1}'),
        ("CLIO_CODE_FX_CONTEXT_LIMITS", '{"skill_file_bytes": -1}'),
    ):
        with monkeypatch.context() as patched:
            patched.setenv(env, value)
            with pytest.raises(AcpError) as refused:
                fx_adapter.profile_settings()
        assert refused.value.reason == "engine_setting_invalid"


def test_acp_updates_keep_engine_messages_apart() -> None:
    app = SimpleNamespace(state=SimpleNamespace(bus=MagicMock()))
    acc = TurnAccumulator()
    for mid, text in (("m1", "I'll look."), ("m1", " Then fix."), ("m2", "Fixed.")):
        update = {"sessionUpdate": "agent_message_chunk", "messageId": mid}
        apply_acp_update(app, "sess_x", acc, {"update": {**update, "content": {"text": text}}})
    assert "".join(acc.text_chunks) == "I'll look. Then fix.\n\nFixed."


def _model_option(*values: str) -> dict[str, Any]:
    options = [{"value": v, "name": v} for v in values or ("default", "opus", "sonnet")]
    return {"id": "model", "category": "model", "currentValue": "default", "options": options}


def _mode_option(current: str, *values: str) -> dict[str, Any]:
    options = [{"value": v, "name": v} for v in values]
    return {"id": "mode", "category": "mode", "currentValue": current, "options": options}


# An engine that advertises ACP modes only, as a vendor CLI may.
_MODES_ONLY = AcpEngineSpec(id="modes", name="Modes", command="m", ask_mode="confirm")


@pytest.mark.parametrize(
    ("engine", "session", "want"),
    [
        # fx already asks for every gated action.
        ("fx", {"configOptions": [_mode_option("ask", "auto", "ask", "full-access")]}, None),
        # claude-agent-acp starts in ``auto``; CLIO's relay needs its asking mode.
        (
            "claude-code",
            {"configOptions": [_mode_option("auto", "default", "acceptEdits", "plan", "auto")]},
            ("session/set_config_option", {"configId": "mode", "value": "default"}),
        ),
        (
            _MODES_ONLY,
            {"modes": {"currentModeId": "agent", "availableModes": [{"id": "confirm"}]}},
            ("session/set_mode", {"modeId": "confirm"}),
        ),
        (_MODES_ONLY, {"configOptions": [_mode_option("build", "build")]}, "mode_unmapped"),
    ],
)
def test_the_engine_is_kept_in_its_one_asking_mode(
    engine: str | AcpEngineSpec, session: dict[str, Any], want: Any
) -> None:
    spec = engine if isinstance(engine, AcpEngineSpec) else resolve_engine(engine).spec
    got = mode_request(spec, "acp_1", session)
    if isinstance(want, tuple):
        assert got == (want[0], {"sessionId": "acp_1", **want[1]})
    else:
        assert got == want


def test_the_engine_follows_the_model_unless_one_is_named_or_pinned() -> None:
    from clio_agent.gact.acp.engines import choose_engine

    follows = {"engine_id": "fx", "engine_pinned": False}
    assert choose_engine(follows, "claude_code") == "claude-code"
    assert choose_engine(follows, "openai") == "fx"
    assert choose_engine({"engine_id": "codex"}, "openai") == "fx"  # a deleted engine
    pinned = {"engine_id": "fake-acp", "engine_pinned": True}
    assert choose_engine(pinned, "claude_code") == "fake-acp"
    assert choose_engine(pinned, "claude_code", "fx") == "fx"


@pytest.mark.parametrize(
    ("session", "want"),
    [
        (
            {"configOptions": [_mode_option("default", "default", "opus"), _model_option()]},
            ("session/set_config_option", {"configId": "model", "value": "opus"}),
        ),
        ({"configOptions": [{**_model_option(), "currentValue": "opus"}]}, None),
        (
            {"configOptions": [_model_option("default", "sonnet")]},
            ("session/set_config_option", {"configId": "model", "value": "opus"}),
        ),
        (
            {"models": {"currentModelId": "a", "availableModels": [{"modelId": "opus"}]}},
            ("session/set_model", {"modelId": "opus"}),
        ),
        ({"configOptions": [_mode_option("default", "opus")]}, "model_unmapped"),
    ],
)
def test_model_request_reads_the_engines_advertised_models(
    session: dict[str, Any], want: Any
) -> None:
    from clio_agent.gact.acp.engines import model_request

    got = model_request("acp_1", session, "opus")
    if isinstance(want, tuple):
        assert got == (want[0], {"sessionId": "acp_1", **want[1]})
    else:
        assert got == want


def test_native_engine_paths_follow_the_xdg_dirs_it_inherits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact.acp.engines import native_write_roots

    spec = AcpEngineSpec(
        id="xdg",
        name="XDG",
        command="xdg-acp",
        auth_mode="native",
        home_dirs=(".local/share/xdg",),
        auth_files=(".local/share/xdg/auth.json",),
    )
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert native_write_roots(spec) == [tmp_path / "data" / "xdg"]
    (tmp_path / "data" / "xdg").mkdir(parents=True)
    (tmp_path / "data" / "xdg" / "auth.json").write_text("{}")
    status = resolve_engine("xdg", [spec])
    assert status.auth_state == "credentials_found"
    assert str(tmp_path / "data" / "xdg" / "auth.json") in status.auth_detail
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    claude = resolve_engine("claude-code")
    assert native_write_roots(claude.spec) == [tmp_path / "claude"]
    assert claude.auth_state == "credentials_missing"
    assert str(tmp_path / "claude" / ".credentials.json") in claude.auth_detail


def test_an_engine_notice_stays_out_of_the_reply_and_in_the_thread() -> None:
    published: list[Any] = []
    app = SimpleNamespace(state=SimpleNamespace(bus=SimpleNamespace(publish=published.append)))
    acc = TurnAccumulator()
    update = {"sessionUpdate": "notice", "severity": "info", "title": "[context] shortened"}
    apply_acp_update(app, "sess_1", acc, {"update": update})
    assert acc.text_chunks == []
    assert [(e.type, e.payload["title"]) for e in published] == [
        ("code.notice", "[context] shortened")
    ]
    # Kept with the turn, so a reloaded thread still shows it.
    assert acc.timeline == [
        {"type": "code.notice", "payload": {"severity": "info", "title": "[context] shortened"}}
    ]


def test_the_engines_report_of_a_proxy_refusal_stays_out_of_the_reply() -> None:
    app = SimpleNamespace(state=SimpleNamespace(bus=MagicMock()))
    acc = TurnAccumulator()
    message = "lm_studio kept failing (upstream_rate_limited, HTTP 429) through 4 resends"
    body = json.dumps({"error": {"message": message, "type": "x", "code": "x", "param": None}})
    other = json.dumps({"error": {"message": "something else"}})
    echoes = (
        f"HTTP 424: {body}",
        "HTTP 424",
        "HTTP error",
        "configured provider authentication failed · HTTP 424",
    )
    kept = (f"HTTP 500: {body}", f"HTTP 424: {other}", "HTTP 424: ok", "HTTP 500")

    def send(text: str) -> None:
        chunk = {"sessionUpdate": "agent_message_chunk", "content": {"text": text}}
        apply_acp_update(app, "sess_1", acc, {"update": chunk})

    send("HTTP error")  # before any refusal is recorded this is the model's own text
    acc.record(
        "code.model.failed",
        {"reason": "upstream_retry_budget_exhausted", "status": 424, "message": message},
    )
    for text in echoes + kept:
        send(text)
    # Only the engine's echo of the recorded refusal is dropped; any other text stays the reply.
    assert [chunk.strip() for chunk in acc.text_chunks] == ["HTTP error", *kept]


@pytest.mark.asyncio
async def test_a_turn_the_proxy_refused_ends_with_its_reason_under_the_acp_stop_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended: list[dict[str, Any]] = []

    async def finalize(app: Any, handle: Any, acc: Any, **kw: Any) -> None:
        ended.append(kw)

    monkeypatch.setattr(turn_ledger, "finalize_turn_ledger", finalize)
    app = SimpleNamespace(state=SimpleNamespace())
    handle = SimpleNamespace(session_id="sess_1", proxy=None, user_cancelled=False)

    def opened(*frames: dict[str, Any]) -> OpenTurn:
        turn = OpenTurn(turn_id="msg_1", acc=TurnAccumulator(), proxy_before=AcpUsage())
        for frame in frames:
            turn.acc.record("code.model.failed", frame)
        return turn

    signin = {"reason": "upstream_unauthorized", "status": 401, "message": "bad key"}
    resent = {
        "reason": "upstream_rate_limited",
        "status": 429,
        "message": "slow",
        "transient": True,
    }
    for stop, frames in (
        ("refused", (resent, signin)),
        ("refusal", (resent,)),
        ("max_output_tokens", ()),
        ("max_model_turns", ()),
    ):
        await turn_ledger.finish_turn(app, handle, opened(*frames), {"stopReason": stop}, None)
    got = [(e["stop_reason"], e["error_text"], e["error_reason"]) for e in ended]
    assert got == [
        ("refusal", "bad key", "upstream_unauthorized"),
        # Only a call the proxy refused for good names the cause; a resent one does not.
        ("refusal", None, None),
        ("max_tokens", None, None),
        ("max_turn_requests", None, None),
    ]


def test_the_claude_engine_runs_the_claude_cli_the_provider_selects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from clio_agent.providers.components import client_binary

    def select(path: str) -> None:
        client = client_binary.ClientBinary(path=path, version="2.1.0", source="installed")
        selection = client_binary.ClientSelection(client if path else None, "test", None, None)
        monkeypatch.setattr(client_binary, "claude_client", lambda: selection)

    select("/opt/claude/bin/claude")
    pinned = resolve_engine("claude-code")
    assert ("CLAUDE_CODE_EXECUTABLE", "/opt/claude/bin/claude") in pinned.spec.env_overlay
    select("")
    missing = resolve_engine("claude-code")
    assert (missing.available, missing.reason_code) == (False, "claude_cli_not_found")
    assert "claude" in missing.fix


def test_engine_state_reads_context_fill_retry_commands_and_plan() -> None:
    app = SimpleNamespace(state=SimpleNamespace(bus=MagicMock()))
    acc = TurnAccumulator()
    retry = {"state": "retrying", "attempt": 2, "message": "busy", "cause": "overloaded"}
    compact = {"name": "compact", "description": "Summarize context into a fresh window"}
    for update in (
        {"sessionUpdate": "usage_update", "used": 1_000, "size": 4_000},
        {"sessionUpdate": "session_info_update", "_meta": {"fx": {"modelResponseRecovery": retry}}},
        # fx main sends the title with the recovery status, and can list a command twice.
        {
            "sessionUpdate": "session_info_update",
            "title": "Fix add",
            "updatedAt": "2026-12-03",
            "_meta": {"fx": {"modelResponseRecovery": None}},
        },
        {"sessionUpdate": "available_commands_update", "availableCommands": [compact, compact, {}]},
        {"sessionUpdate": "plan", "entries": [{"content": "fix add", "status": "in_progress"}]},
    ):
        apply_acp_update(app, "sess_x", acc, {"update": update})
    assert [(e["type"], e["payload"]) for e in acc.timeline] == [
        ("code.context.update", {"used": 1_000, "size": 4_000, "percent": 25.0}),
        ("code.model.retry", {**retry, "need": ""}),
        ("code.model.retry", {"state": "cleared"}),
        ("code.engine.session_info", {"title": "Fix add", "updated_at": "2026-12-03"}),
        ("code.engine.commands", {"commands": [{**compact, "hint": ""}]}),
        (
            "code.plan.update",
            {"entries": [{"content": "fix add", "status": "in_progress", "priority": ""}]},
        ),
    ]


def test_fx_learns_the_models_window_and_effort_wire() -> None:
    row = {
        "capabilities": {
            "limits": {"max_context_window_tokens": 328_000, "max_output_tokens": 128_000},
            "supports": {"reasoning_effort": ["low", "max"], "adaptive_thinking": True},
        }
    }
    facts = engine_model.copilot_facts(row)
    meta = fx_adapter.model_metadata(facts, "anthropic-messages")
    assert (meta["context_window"], meta["max_output_tokens"]) == (328_000, 128_000)
    assert meta["reasoning_efforts"]["max"] == {
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": "max"},
    }


def test_archive_and_delete_call_session_close_and_delete_removes_fx_home(
    tmp_path: Path,
) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from clio_agent.gact.acp.supervisor import AcpSupervisor
    from clio_agent.gact.acp.types import AcpEngineSpec
    from clio_agent.gact.acp.worker import AcpWorkerHandle

    published: list[tuple[str, dict[str, Any]]] = []
    bus = SimpleNamespace(publish=lambda ev: published.append((ev.type, ev.payload)))
    app = SimpleNamespace(state=SimpleNamespace(bus=bus, instance_home=tmp_path))
    sup = AcpSupervisor(app, instance_home=tmp_path, confine=False, enable_bridge_mcp=False)
    spec = AcpEngineSpec(id="fx", name="fx", command="fx", args=("acp",))

    def make_handle(sid: str, acp_sid: str, handler: Any) -> AcpWorkerHandle:
        client = SimpleNamespace(
            is_running=True,
            request=AsyncMock(side_effect=handler),
            close=AsyncMock(),
        )
        handle = AcpWorkerHandle(
            session_id=sid,
            engine_spec=spec,
            auth_mode="proxy",
            provider_id="copilot",
            model_id="claude-sonnet-5.5",
            cwd=str(tmp_path),
            client=client,
            acp_session_id=acp_sid,
        )
        sup._workers[sid] = handle
        return handle

    calls: list[tuple[str, dict[str, Any]]] = []

    async def ok_close(method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {}

    h1 = make_handle("sess_arch1", "acp_1", ok_close)
    out = asyncio.run(sup.close_session("sess_arch1", reason="archived"))
    assert out == {
        "method": "session/close",
        "closed": True,
        "acp_session_id": "acp_1",
        "reason": "archived",
    }
    assert calls == [("session/close", {"sessionId": "acp_1"})]
    assert "sess_arch1" not in sup._workers
    assert h1.client.close.await_count == 1
    assert published[-1] == ("code.session.closed", out)

    calls.clear()
    published.clear()
    fx_home = tmp_path / "fx" / "sessions_home" / "sess_del1"
    fx_home.mkdir(parents=True)
    (fx_home / "settings.json").write_text("{}", encoding="utf-8")

    make_handle("sess_del1", "acp_2", ok_close)
    out_rm = asyncio.run(sup.remove_session("sess_del1"))
    assert calls == [("session/close", {"sessionId": "acp_2"})]
    assert out_rm == {
        "method": "session/close",
        "closed": True,
        "acp_session_id": "acp_2",
        "reason": "deleted",
    }
    assert not fx_home.exists()
    assert published == [("code.session.closed", out_rm)]


@pytest.mark.asyncio
async def test_engine_state_keep_persists_context_for_reload() -> None:
    from clio_agent.gact.acp import engine_state

    record = SimpleNamespace(id="sess_ctx", title="Check", metadata={})
    updates: list[dict[str, Any]] = []

    def update(sid: str, *, metadata_patch: dict[str, Any] | None = None, **_: Any) -> Any:
        assert sid == "sess_ctx"
        if metadata_patch:
            record.metadata = {**record.metadata, **metadata_patch}
            updates.append(metadata_patch)
        return record

    sessions = SimpleNamespace(get=lambda sid: record if sid == "sess_ctx" else None, update=update)
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions))
    ctx = {"used": 12_700, "size": 328_000, "percent": 3.9}
    await engine_state.keep(app, "sess_ctx", [("code.context.update", ctx)])
    await engine_state.keep(app, "sess_ctx", [("code.context.update", ctx)])
    assert record.metadata["code_engine"]["context"] == ctx
    assert len(updates) == 1


class _Reopening:
    """An engine client that answers from a script and records every request."""

    def __init__(self, caps: dict[str, Any], answers: dict[str, Any]) -> None:
        self.caps, self.answers, self.sent = caps, answers, []

    async def request(self, method: str, params: dict[str, Any], **_: Any) -> Any:
        self.sent.append((method, params))
        if method == "initialize":
            return {"agentCapabilities": self.caps}
        answer = self.answers[method]
        if isinstance(answer, AcpError):
            raise answer
        return answer


@pytest.mark.parametrize(
    ("caps", "answers", "resumed", "reason"),
    [
        # fx: the engine lists the saved session, so it resumes without a replay.
        (
            {"loadSession": True, "sessionCapabilities": {"list": {}, "resume": {}}},
            {"session/list": {"sessions": [{"sessionId": "acp_1"}]}, "session/resume": {}},
            "session/resume",
            None,
        ),
        # Not in the engine's store: a new conversation, with the reason.
        (
            {"loadSession": True, "sessionCapabilities": {"list": {}, "resume": {}}},
            {"session/list": {"sessions": []}, "session/new": {"sessionId": "acp_2"}},
            None,
            "acp_session_not_listed",
        ),
        # An engine with only session/load replays it.
        ({"loadSession": True}, {"session/load": {}}, "session/load", None),
    ],
)
@pytest.mark.asyncio
async def test_a_thread_reopens_its_engine_conversation_the_way_the_engine_offers(
    caps: dict[str, Any], answers: dict[str, Any], resumed: str | None, reason: str | None
) -> None:
    bus = MagicMock()
    app = SimpleNamespace(state=SimpleNamespace(bus=bus))
    handle = worker.AcpWorkerHandle(
        "sess_r",
        resolve_engine("fx").spec,
        "proxy",
        "p",
        "m",
        "/wt",
        client=_Reopening(caps, answers),
    )  # type: ignore[arg-type]
    meta = {"acp_session_id": "acp_1", "repo_root": "/repo", "worktree_path": "/wt", "branch": "b"}
    assert await worker.open_acp_session(app, handle, meta) is bool(resumed)
    sent = dict(handle.client.sent)
    if resumed:
        assert handle.acp_session_id == "acp_1" and resumed in sent and "session/new" not in sent
        return
    [event] = [c.args[0] for c in bus.publish.call_args_list]
    assert (event.type, event.payload["reason"]) == ("code.worker.resume_failed", reason)
    assert handle.notes == [{"type": "code.worker.resume_failed", "payload": event.payload}]
    # A new fx session carries CLIO's host context, appended to fx's own instructions.
    new = sent["session/new"]
    assert new["systemPromptMode"] == "append" and "on branch b" in new["systemPrompt"][0]["text"]


@pytest.mark.asyncio
async def test_a_refused_resume_of_a_listed_session_is_an_error_not_a_lost_conversation() -> None:
    caps = {"sessionCapabilities": {"list": {}, "resume": {}}}
    refused = AcpError("MCP servers are unavailable", details={"error": {"code": -32602}})
    client = _Reopening(caps, {"session/list": {"sessions": [{"sessionId": "acp_1"}]},
                               "session/resume": refused})  # fmt: skip
    app = SimpleNamespace(state=SimpleNamespace(bus=MagicMock()))
    handle = worker.AcpWorkerHandle(
        "sess_r", resolve_engine("fx").spec, "proxy", "p", "m", "/wt", client=client
    )  # type: ignore[arg-type]
    with pytest.raises(AcpError, match="MCP servers"):
        await worker.open_acp_session(app, handle, {"acp_session_id": "acp_1"})
