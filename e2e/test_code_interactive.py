"""Journey: exclusive server-fenced interactive fx PTY lease on a Code thread."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from conftest import MODEL_ID, Clio
from websockets.typing import Subprotocol

pytestmark = pytest.mark.e2e

_REFUSALS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("prompt", "turns", {"prompt": "blocked", "wait": False}),
    ("steer", "steer", {"text": "blocked"}),
    ("land", "git/land", {}),
    ("revert", "git/revert", {}),
    ("rewind", "rewind", {"turn_id": "turn_none", "mode": "files"}),
    ("second_lease", "interactive", {"who": "second"}),
)


async def _drive_pty(
    ws_url: str, token: str, started_at: float, on_open: Callable[[], None]
) -> tuple[float, int]:
    first_paint_s: float | None = None
    output = bytearray()
    async with websockets.connect(
        ws_url,
        subprotocols=[Subprotocol("clio.terminal.v1")],
        additional_headers={"Authorization": f"Bearer {token}"},
        max_size=None,
    ) as ws:
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=15.0))
        assert ready["type"] == "ready" and ready["shell"] == "fx" and ready["running"]

        async def drain_until(done: Callable[[], bool], budget: float) -> None:
            nonlocal first_paint_s
            end = time.monotonic() + budget
            while time.monotonic() < end and not done():
                with contextlib.suppress(TimeoutError):  # poll until output matches
                    frame = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    if isinstance(frame, bytes) and frame:
                        first_paint_s = first_paint_s or (time.monotonic() - started_at)
                        output.extend(frame)

        await drain_until(lambda: b"fx" in output and len(output) >= 120, 15.0)
        assert first_paint_s is not None, f"fx produced no PTY output: {output!r}"
        await asyncio.to_thread(on_open)

        await ws.send(json.dumps({"type": "input", "data": "ping tui\r"}))
        await drain_until(lambda: b"TUI proxy reply ok." in output, 20.0)
        assert b"TUI proxy reply ok." in output, f"missing proxy reply: {bytes(output[-400:])!r}"

        await ws.send(json.dumps({"type": "input", "data": "/exit\r"}))
        end, sent_eof = time.monotonic() + 15.0, False
        while time.monotonic() < end:
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=2.0)
            except TimeoutError:
                if not sent_eof:
                    sent_eof = True
                    await ws.send(json.dumps({"type": "input", "data": "\x04"}))
                continue
            if isinstance(frame, bytes):
                output.extend(frame)
            elif (msg := json.loads(frame)).get("type") == "exit":
                raw = msg.get("exit_code")
                return first_paint_s, raw if isinstance(raw, int) else 0
    pytest.fail(f"fx did not exit after /exit and Ctrl-D: {bytes(output[-300:])!r}")


@pytest.mark.timeout(600)
@pytest.mark.skipif(sys.platform == "win32", reason="interactive PTY requires POSIX")
def test_code_interactive_lease_lifecycle(
    own_clio: Callable[..., Clio], monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    clio = own_clio(extra_env={"GIT_CONFIG_GLOBAL": os.devnull})
    fx = (
        os.environ.get("CLIO_FX_BIN")
        or subprocess.check_output(
            [sys.executable, "-m", "clio_agent.gact.acp", "--cache-root", str(clio.root)],
            env=clio.env(),
            text=True,
        ).strip()
    )
    clio.extra_env["CLIO_FX_BIN"] = str(Path(fx).expanduser().resolve(strict=True))

    repo = clio.workspace / "interactive-demo"
    repo.mkdir()
    (repo / "hello.txt").write_text("hello\n", encoding="utf-8")
    git_cmds = (
        ("init", "-b", "main"),
        ("config", "user.name", "CLIO Tester"),
        ("config", "user.email", "t@e.org"),
        ("add", "hello.txt"),
        ("commit", "-m", "Init"),
    )
    for cmd in git_cmds:
        subprocess.run(["git", *cmd], cwd=repo, env=clio.env(), check=True)

    clio.model.play(
        [
            {"when": {"user": "before lease"}, "reply": {"text": "Initial ACP turn ok."}},
            {"when": {"user": "ping tui"}, "reply": {"text": "TUI proxy reply ok."}},
            {"when": {"user": "after lease"}, "reply": {"text": "Post-lease turn ok."}},
        ]
    )
    clio.start()

    req = {
        "repo_path": str(repo),
        "create_worktree": True,
        "engine_id": "fx",
        "model": {"provider_id": "lm_studio", "model_id": MODEL_ID},
        "approval_mode": "ask",
    }
    sid = clio.post("/v1/code/sessions", req)["id"]
    code, hdrs = f"/v1/code/sessions/{sid}", {"Authorization": f"Bearer {clio.token}"}

    t1 = clio.post(f"{code}/turns", {"prompt": "Confirm before lease", "wait": True})
    assert t1["stop_reason"] == "end_turn"
    before = clio.get(f"/v1/sessions/{sid}")
    acp_sid = before["metadata"]["code"]["acp_session_id"]
    assert acp_sid
    tokens_before = int(before.get("tokens_input") or 0) + int(before.get("tokens_output") or 0)

    t0 = time.monotonic()
    lease = clio.post(f"{code}/interactive", {"who": "e2e-tester", "cols": 100, "rows": 30})
    assert (lease["session_id"], lease["who"], lease["acp_session_id"]) == (
        sid,
        "e2e-tester",
        acp_sid,
    ) and lease["pid"] > 0

    def check_conflicts() -> None:
        rec = clio.get(f"/v1/sessions/{sid}")["metadata"]["code"]["interactive_lease"]
        assert (rec["who"], rec["pid"], rec["since"]) == (
            "e2e-tester",
            lease["pid"],
            lease["since"],
        )
        with httpx.Client(base_url=clio.url, headers=hdrs, timeout=30.0) as http:
            for label, suffix, body in _REFUSALS:
                resp = http.post(f"{code}/{suffix}", json=body)
                assert resp.status_code == 409, f"{label}: {resp.status_code} {resp.text}"
                err = resp.json().get("error") or {}
                assert (
                    err.get("error") if isinstance(err, dict) else err
                ) == "code_interactive_open", label

    ws_url = f"ws://127.0.0.1:{clio.port}{lease['stream_path']}&cols=100&rows=30"
    first_paint_s, exit_code = asyncio.run(_drive_pty(ws_url, clio.token, t0, check_conflicts))
    assert first_paint_s < 10.0 and exit_code == 0

    after = clio.get(f"/v1/sessions/{sid}")
    assert "interactive_lease" not in after["metadata"]["code"]
    assert (
        int(after.get("tokens_input") or 0) + int(after.get("tokens_output") or 0) > tokens_before
    )
    with httpx.Client(base_url=clio.url, headers=hdrs, timeout=30.0) as http:
        assert http.get(f"{code}/interactive").status_code == 404

    turn = clio.post(f"{code}/turns", {"prompt": "Confirm after lease", "wait": True})
    assert turn["stop_reason"] == "end_turn" and "Post-lease turn ok." in turn["text"]
