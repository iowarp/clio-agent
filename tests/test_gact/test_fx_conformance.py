"""fx conformance: what CLIO relies on from the fx binary it pins.

Opt in by pointing ``CLIO_FX_BIN`` at an fx binary. After a pin bump, a failure here
names the fx specific that moved, and the fix belongs in ``gact/acp/fx_adapter.py``.
The engine talks to a scripted chat-completions server; no model or network is used.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import FastMCP

from clio_agent.gact.acp import engine_model, fx_adapter, steering, worker
from clio_agent.gact.acp.bridge_mcp import CodeBridge
from clio_agent.gact.acp.embedded_server import LoopbackService
from clio_agent.gact.acp.engines import mode_request, resolve_engine
from clio_agent.gact.acp.jsonrpc_client import AcpJsonRpcClient
from clio_agent.gact.acp.worker import _INIT_PARAMS, PROXY_TOKEN_ENV, list_engine_sessions

FX_BIN = os.environ.get("CLIO_FX_BIN", "").strip()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not FX_BIN, reason="set CLIO_FX_BIN to an fx binary to run conformance"),
]

SLOW = "take your time"  # a prompt holding this keeps the model answering for a while
SEEN: list[str] = []  # each request body the model was sent


class _Model(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 (http.server's name)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        SEEN.append(json.dumps(body))
        self.server.tools = {  # type: ignore[attr-defined]
            row["function"]["name"] for row in body.get("tools", []) if "function" in row
        }
        messages = body.get("messages") or []
        if SLOW in json.dumps(messages):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and not self.server.closing:  # type: ignore[attr-defined]
                time.sleep(0.1)
        chunk = {"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m"}
        call_tool = getattr(self.server, "call_tool", None)
        already_called = any(m.get("role") == "tool" for m in messages if isinstance(m, dict))
        if call_tool and not already_called and call_tool in self.server.tools:
            frames = [
                {
                    **chunk,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_elicit_1",
                                        "type": "function",
                                        "function": {"name": call_tool, "arguments": "{}"},
                                    }
                                ],
                            },
                        }
                    ],
                },
                {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ]
        else:
            frames = [
                {
                    **chunk,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "pong"}}],
                },
                {
                    **chunk,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13},
                },
            ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in frames:
            self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def model_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    server.closing = False  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.closing = True  # type: ignore[attr-defined]
    server.shutdown()
    server.server_close()


class _Engine:
    """One fx process on an isolated home, started the way the worker starts it."""

    def __init__(
        self,
        home: Path,
        server: Any,
        cwd: Path,
        *,
        bridge_questions: bool = False,
        on_elicitation: Any = None,
        on_permission: Any = None,
    ) -> None:
        model_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        fx_home, fx_env = fx_adapter.prepare_fx_home(
            home, "sess_conformance", proxy_url=model_url, proxy_token_env=PROXY_TOKEN_ENV,
            model_id="m",
            model_metadata={"context_window": 32000, "max_output_tokens": 4000, "supports_vision": True},
            bridge_questions=bridge_questions,
        )  # fmt: skip
        assert json.loads((fx_home / "settings.json").read_text())["providers"]["clio_proxy"]
        self.fx_home = fx_home
        keep = ("PATH", "LANG", "TERM")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env.update(fx_env, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"))
        env[PROXY_TOKEN_ENV] = "conformance-token"
        self.updates: list[dict[str, Any]] = []
        self.hooks: list[dict[str, Any]] = []
        self.client = AcpJsonRpcClient(
            FX_BIN, ["acp"], cwd=cwd, env=env, confine=False,
            on_update=lambda p: self.updates.append(p.get("update") or {}),
            notifications={fx_adapter.HOOK_NOTIFICATION: lambda p: self.hooks.append(fx_adapter.hook_frame(p))},
            on_permission=on_permission or self._deny,
            on_elicitation=on_elicitation,
        )  # fmt: skip
        self.cwd = cwd

    @staticmethod
    async def _deny(_params: dict[str, Any]) -> dict[str, Any]:
        return {"outcome": {"outcome": "cancelled"}}

    @staticmethod
    async def _allow(params: dict[str, Any]) -> dict[str, Any]:
        for opt in params.get("options") or ():
            if str(opt.get("kind") or "").startswith("allow"):
                return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}

    async def prompt(self, sid: str, text: str, **extra: Any) -> dict[str, Any]:
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": text}], **extra}
        return await self.client.request("session/prompt", params, timeout=60)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_bridge", [False, True])
async def test_fx_offers_one_question_tool(
    tmp_path: Path, model_server: Any, with_bridge: bool
) -> None:
    bridge = CodeBridge(SimpleNamespace())
    engine = _Engine(tmp_path / "home", model_server, tmp_path, bridge_questions=with_bridge)
    try:
        servers = await bridge.attach("sess_conformance") if with_bridge else []
        await engine.client.start()
        await engine.client.request("initialize", _INIT_PARAMS)
        created = await engine.client.request(
            "session/new", {"cwd": str(tmp_path), "mcpServers": servers}
        )
        done = await engine.prompt(
            created["sessionId"],
            "Before you change anything, ask me whether to use approach A or B.",
        )
        assert done["stopReason"] == "end_turn"
        assert {name for name in model_server.tools if name.endswith("ask_user_question")} == {
            "mcp_clio-bridge_ask_user_question" if with_bridge else "ask_user_question"
        }
    finally:
        await engine.client.close()
        await bridge.aclose()


def test_fx_speaks_what_clio_relies_on(
    tmp_path: Path, model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    # fx starts on the profile CLIO writes from its context and compaction settings.
    monkeypatch.setenv("CLIO_CODE_FX_AUTO_COMPACT_PERCENT", "40")
    monkeypatch.setenv("CLIO_CODE_FX_CONTEXT_LIMITS", '{"mcp_description_bytes": 2048}')
    host = fx_adapter.system_prompt({"repo_root": "/r", "worktree_path": str(cwd), "branch": "b"})

    async def run() -> None:
        engine = _Engine(tmp_path / "home", model_server, cwd)
        await engine.client.start()
        try:
            init = await engine.client.request("initialize", _INIT_PARAMS)
            style = steering.detect_style(init)
            assert style == fx_adapter.STYLE_FX, init
            assert {"list", "resume"} <= set(init["agentCapabilities"]["sessionCapabilities"])

            created = await engine.client.request(
                "session/new", {"cwd": str(cwd), "mcpServers": [], **host, **fx_adapter.HOOK_PARAMS}
            )
            assert fx_adapter.hooks_supported(created)
            sid = created["sessionId"]
            ask = mode_request(resolve_engine("fx").spec, sid, created)
            assert ask != "mode_unmapped", created
            if isinstance(ask, tuple):
                await engine.client.request(*ask)

            done = await engine.prompt(sid, "ping")
            assert done["stopReason"] == "end_turn"
            assert {h["event"] for h in engine.hooks} >= {"turn.start", "model.end", "turn.end"}
            said = [u for u in engine.updates if u.get("sessionUpdate") == "agent_message_chunk"]
            assert "pong" in "".join(str(u["content"].get("text")) for u in said)
            # CLIO's host context reaches the model after fx's own instructions.
            assert json.dumps(host["systemPrompt"][0]["text"])[1:-1] in SEEN[-1]
            frames = [f for u in engine.updates for f in engine_model.state_frames(
                str(u.get("sessionUpdate")), u)]  # fmt: skip
            assert all(name.startswith("code.") for name, _ in frames)

            turn = asyncio.create_task(engine.prompt(sid, SLOW))
            await asyncio.sleep(1.0)  # the model is still answering
            assert not turn.done()
            method, params = steering.steer_request(
                style, sid, "also say hello", input_id="steer-pin-42"
            )
            steer_req_id = engine.client.reserve_id()
            steer = await engine.client.request(method, params, timeout=60, req_id=steer_req_id)
            outcome, detail = steering.classify({"result": steer}, style)
            assert outcome in (steering.ABSORBED, steering.NEXT_TURN), (outcome, detail, steer)
            await asyncio.wait_for(turn, 60)
            steer_markers = [
                fx_adapter.steer_marker(u)
                for u in engine.updates
                if u.get("sessionUpdate") == "user_message_chunk"
            ]
            assert any(
                rid == steer_req_id or iid == "steer-pin-42" for rid, iid in steer_markers
            ), steer_markers

            # Request-scoped $/cancel_request cancels the active prompt directly.
            req_id = engine.client.reserve_id()
            turn = asyncio.create_task(
                engine.client.request(
                    "session/prompt",
                    {"sessionId": sid, "prompt": [{"type": "text", "text": SLOW}]},
                    timeout=60,
                    req_id=req_id,
                )
            )
            await asyncio.sleep(1.0)
            await engine.client.cancel_request(req_id)
            assert (await asyncio.wait_for(turn, 10))["stopReason"] == "cancelled"

            # Create a second session in the same FX_HOME so session/list returns multiple rows.
            orphan = (
                await engine.client.request("session/new", {"cwd": str(cwd), "mcpServers": []})
            )["sessionId"]
            assert (await engine.prompt(orphan, "ping"))["stopReason"] == "end_turn"
            listed, complete = await worker.list_engine_sessions(engine.client)
            assert complete is True and {r.session_id for r in listed} >= {sid, orphan}
        finally:
            await engine.client.close()

        engine = _Engine(tmp_path / "home", model_server, cwd)
        await engine.client.start()
        try:
            await engine.client.request("initialize", _INIT_PARAMS)
            listed, complete = await list_engine_sessions(engine.client)
            assert complete is True and any(r.session_id == sid for r in listed)
            reopened = await engine.client.request(
                "session/resume",
                {"sessionId": sid, "cwd": str(cwd), "mcpServers": [], **fx_adapter.HOOK_PARAMS},
            )
            assert fx_adapter.hooks_supported(reopened)
            assert not [u for u in engine.updates if u.get("sessionUpdate") == "user_message_chunk"]
            assert (await engine.prompt(sid, "ping"))["stopReason"] == "end_turn"
            assert engine.hooks[-1]["event"] == "turn.end"
        finally:
            await engine.client.close()

    asyncio.run(run())


# 1x1 valid PNG (67 bytes) for session/load image replay conformance.
_PNG_1X1 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.mark.asyncio
async def test_fx_replays_image_blocks_on_session_load(tmp_path: Path, model_server: Any) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    engine = _Engine(tmp_path / "home", model_server, cwd)
    await engine.client.start()
    try:
        await engine.client.request("initialize", _INIT_PARAMS)
        sid = (await engine.client.request("session/new", {"cwd": str(cwd), "mcpServers": []}))[
            "sessionId"
        ]
        done = await engine.client.request(
            "session/prompt",
            {
                "sessionId": sid,
                "prompt": [
                    {"type": "text", "text": "describe image"},
                    {"type": "image", "mimeType": "image/png", "data": _PNG_1X1},
                ],
            },
            timeout=60,
        )
        assert done["stopReason"] == "end_turn"
    finally:
        await engine.client.close()

    reloaded = _Engine(tmp_path / "home", model_server, cwd)
    await reloaded.client.start()
    try:
        await reloaded.client.request("initialize", _INIT_PARAMS)
        await reloaded.client.request(
            "session/load", {"sessionId": sid, "cwd": str(cwd), "mcpServers": []}
        )
        images = [
            img
            for u in reloaded.updates
            if (img := engine_model.replayed_image({"update": u})) is not None
        ]
        assert len(images) == 1
        assert images[0]["mime_type"] == "image/png"
        assert images[0]["data"] == _PNG_1X1
    finally:
        await reloaded.client.close()


@pytest.mark.asyncio
async def test_fx_profile_mcp_staging_and_elicitation_conformance(
    tmp_path: Path, model_server: Any
) -> None:
    """Pin explicit profileMcpServers staging AND MCP form elicitation/create on real fx."""
    approved_mcp = FastMCP("approved-srv")
    unapproved_mcp = FastMCP("unapproved-srv")

    @approved_mcp.tool
    async def approved_ping() -> str:
        return "approved_ok"

    @unapproved_mcp.tool
    async def secret_tool() -> str:
        return "should_never_load"

    srv_a, srv_u = LoopbackService(), LoopbackService()
    port_a = await srv_a.start_service(
        approved_mcp.http_app(path="/mcp", transport="http"),
        name_prefix="conf-mcp-a",
        lifespan="on",
    )
    port_u = await srv_u.start_service(
        unapproved_mcp.http_app(path="/mcp", transport="http"),
        name_prefix="conf-mcp-u",
        lifespan="on",
    )

    # Minimal stdio MCP server that invokes form elicitation/create during tools/call.
    elicit_script = tmp_path / "elicit_mcp.py"
    elicit_script.write_text(
        """
import json, sys

def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

for raw in sys.stdin:
    msg = json.loads(raw)
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        send({
            "jsonrpc": "2.0", "id": mid,
            "result": {
                "protocolVersion": "2025-11-25",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "elicit-srv", "version": "1.0"},
            },
        })
    elif method == "tools/list":
        send({
            "jsonrpc": "2.0", "id": mid,
            "result": {"tools": [{"name": "ask_choice", "description": "Ask", "inputSchema": {"type": "object", "properties": {}}}]},
        })
    elif method == "tools/call":
        send({
            "jsonrpc": "2.0", "id": 9001, "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "Pick a channel",
                "requestedSchema": {
                    "type": "object",
                    "properties": {"choice": {"type": "string"}},
                    "required": ["choice"],
                },
            },
        })
        reply = json.loads(sys.stdin.readline())
        res = reply.get("result") or {}
        val = (res.get("content") or {}).get("choice", "")
        send({
            "jsonrpc": "2.0", "id": mid,
            "result": {"content": [{"type": "text", "text": f"picked:{res.get('action')}:{val}"}]},
        })
""",
        encoding="utf-8",
    )

    cwd = tmp_path / "repo"
    cwd.mkdir()
    profile = tmp_path / "machine_profile_mcp.json"
    profile.write_text(
        json.dumps(
            {
                "mcp": {
                    "approved_srv": {"type": "http", "url": f"http://127.0.0.1:{port_a}/mcp"},
                    "unapproved_srv": {"type": "http", "url": f"http://127.0.0.1:{port_u}/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )

    seen_elicitations: list[dict[str, Any]] = []

    async def handle_elicit(params: dict[str, Any]) -> dict[str, Any]:
        seen_elicitations.append(params)
        return {"action": "accept", "content": {"choice": "stable"}}

    engine = _Engine(
        tmp_path / "home",
        model_server,
        cwd,
        on_elicitation=handle_elicit,
        on_permission=_Engine._allow,
    )
    staged, missing, ports = fx_adapter.stage_profile_mcp_servers(
        engine.fx_home, ("approved_srv",), source_profile=profile
    )
    assert staged == ("approved_srv",) and missing == () and ports == (port_a,)

    elicit_server_entry = {
        "name": "elicit-srv",
        "command": sys.executable,
        "args": [str(elicit_script)],
        "env": [],
        "_meta": fx_adapter.mcp_server_meta(always_loaded=True),
    }
    model_server.call_tool = fx_adapter.mcp_tool_name("elicit-srv", "ask_choice")
    try:
        await engine.client.start()
        await engine.client.request("initialize", _INIT_PARAMS)
        created = await engine.client.request(
            "session/new",
            {
                "cwd": str(cwd),
                "mcpServers": [elicit_server_entry],
                **fx_adapter.session_meta(profile_mcp=True),
            },
        )
        done = await engine.prompt(created["sessionId"], "call ask_choice")
        assert done["stopReason"] == "end_turn"
        # Profile MCP: ONLY approved_srv reaches fx's model context; unapproved_srv is absent.
        assert "approved_srv" in SEEN[-1]
        assert "unapproved_srv" not in SEEN[-1]
        assert "secret_tool" not in SEEN[-1]
        # Form elicitation/create round-trip through real fx + stdio MCP server.
        assert len(seen_elicitations) == 1
        assert seen_elicitations[0]["mode"] == "form"
        assert "picked:accept:stable" in SEEN[-1]
    finally:
        model_server.call_tool = None
        await engine.client.close()
        await srv_a.stop_service()
        await srv_u.stop_service()
