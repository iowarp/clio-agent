"""``clio-agent code run`` streams its run over SSE, turns Ctrl-C into a cancel, or returns at once."""

from __future__ import annotations

import json
from functools import partial

import httpx
import pytest

from clio_agent import client
from clio_agent.ui.code_cli import run_code_cli


def _sse_frame(event_id: int, event_type: str, payload: dict[str, object]) -> bytes:
    body = json.dumps({"type": event_type, "payload": payload})
    return f"id: {event_id}\nevent: {event_type}\ndata: {body}\n\n".encode()


def _run(
    monkeypatch: pytest.MonkeyPatch, *options: str, interrupts: int = 0
) -> tuple[int, list[tuple[str, str]]]:
    """Interrupt only the CLI's SSE stream, never another thread's sleep."""
    calls: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal interrupts
        call = request.method, request.url.path
        calls.append(call)
        if call == ("POST", "/v1/code/runs"):
            assert json.loads(request.content)["wait"] is False
            return httpx.Response(202, json={"session_id": "sess_run", "state": "running"})
        if call == ("POST", "/v1/code/runs/sess_run/cancel"):
            return httpx.Response(200, json={"session_id": "sess_run", "cancelled": True})
        if call == ("GET", "/v1/code/runs/sess_run"):
            return httpx.Response(200, json={"session_id": "sess_run", "state": "running"})
        assert call == ("GET", "/v1/sessions/sess_run/events")
        if interrupts:
            interrupts -= 1
            raise KeyboardInterrupt
        result = {"outcome": "cancelled", "exit_code": 130}
        frames = _sse_frame(
            1,
            "code.run.finished",
            {"session_id": "sess_run", "state": "finished", "result": result},
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames)

    monkeypatch.setattr(
        client, "ClioClient", partial(client.ClioClient, transport=httpx.MockTransport(handle))
    )
    return run_code_cli(["run", "--repo", "/r", "--prompt", "go", *options]), calls


def test_the_first_ctrl_c_cancels_the_run_and_waits_for_its_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls = _run(monkeypatch, interrupts=1)
    assert code == 130
    assert ("POST", "/v1/code/runs/sess_run/cancel") in calls
    assert calls[-1] == ("GET", "/v1/sessions/sess_run/events")
    assert json.loads(capsys.readouterr().out)["outcome"] == "cancelled"


def test_a_second_ctrl_c_stops_waiting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls = _run(monkeypatch, interrupts=2)
    assert code == 130
    assert calls.count(("POST", "/v1/code/runs/sess_run/cancel")) == 1
    assert not capsys.readouterr().out


def test_no_wait_prints_the_thread_and_leaves_the_run_going(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls = _run(monkeypatch, "--no-wait")
    assert code == 0
    assert calls == [("POST", "/v1/code/runs")]
    assert json.loads(capsys.readouterr().out) == {"session_id": "sess_run", "state": "running"}
