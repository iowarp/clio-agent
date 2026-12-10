"""Contracts for bounded provider phases, wedged-worker detachment, and non-blocking diagnostics."""

from __future__ import annotations

import asyncio
import io
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dspy.lm15 import Message, Request, TextPart
from dspy.lm15 import TimeoutError as LMTimeoutError
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.arc.runtime_log_pump import BoundedLog, FloodTracker, pump
from clio_agent.gact.events import Event, EventBus
from clio_agent.gact.routes.misc import register_misc_routes
from clio_agent.gact.runtime.globals import _TurnTimedOut
from clio_agent.gact.stream_failures import forward_error_info
from clio_agent.gact.turn_watchdog import await_turn_work
from clio_agent.providers.copilot.engine import AsyncCopilotEngine
from clio_agent.providers.copilot.sessions import SESSION_POOL
from clio_agent.providers.phase_bounds import ProviderPhaseTimeout
from clio_agent.providers.stream_queue import StreamProducer
from tests import _fake_copilot_sdk as fake_copilot


@pytest.mark.asyncio
async def test_copilot_hung_send_and_hung_stop_fails_bounded_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Copilot ``session.send`` that never returns ends within the configured bound,
    surfaces ``phase='send'`` on ``ErrorInfo``, and burns the wedged entry so the next
    turn on the same session succeeds."""
    sdk = fake_copilot.install(monkeypatch, hang_send=True, hang_stop=True, hang_force_stop=True)
    monkeypatch.setenv("CLIO_LM_STALL_WAIT_S", "0.05")
    monkeypatch.setenv("CLIO_LM_STREAM_SILENCE_S", "0.12")
    monkeypatch.setenv("CLIO_ARC_LIVENESS_STOP_NO_PROGRESS_S", "0.25")
    monkeypatch.setattr(
        "clio_agent.providers.copilot.sessions.active_gact_session_id",
        lambda: "sess_hung_send",
    )
    monkeypatch.setattr(
        "clio_agent.providers.copilot.engine.active_gact_session_id",
        lambda: "sess_hung_send",
    )

    engine = AsyncCopilotEngine("gpt-5")
    req = Request(
        model="gpt-5",
        messages=(Message(role="user", parts=(TextPart(text="Walk me through FreeCAD"),)),),
    )
    try:
        with pytest.raises(LMTimeoutError) as caught:
            await engine.complete(req)
        assert isinstance(caught.value.__cause__, ProviderPhaseTimeout)
        assert caught.value.__cause__.phase == "send"

        state = SimpleNamespace(
            sid="sess_hung_send",
            app=SimpleNamespace(state=SimpleNamespace(lm_config={"provider_id": "copilot"})),
            user_msg=SimpleNamespace(metadata={"effective_model": {"provider_id": "copilot"}}),
        )
        info = forward_error_info(state, caught.value, "")  # type: ignore[arg-type]
        assert info.error == "provider_error"
        assert info.details["reason"] == "model_request_timeout"
        assert info.details["phase"] == "send"
        assert "during send" in info.message

        sdk.hang_send = False
        sdk.hang_stop = False
        sdk.hang_force_stop = False
        recovered = await engine.complete(req)
        assert recovered.text == "Answer"
    finally:
        SESSION_POOL.release_session_resources("sess_hung_send")
        SESSION_POOL.reset_for_tests()


@pytest.mark.asyncio
async def test_stream_producer_retire_detaches_unresponsive_pump() -> None:
    """``StreamProducer.retire(timeout=...)`` detaches a pump stuck past cancellation."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run_loop() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run_loop, daemon=True)
    thread.start()
    ready.wait(timeout=2.0)

    release = threading.Event()

    async def _wedged() -> None:
        while not release.is_set():
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                # Simulates a native/SDK await that ignores cancellation.
                await asyncio.to_thread(release.wait, 1.0)

    try:
        producer = StreamProducer(loop, _wedged)
        retired = await producer.retire(timeout=0.08)
        assert retired is False
        assert producer.detached is True
    finally:
        release.set()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_turn_watchdog_detaches_task_ignoring_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a timed-out turn task swallows ``CancelledError``, the watchdog detaches it."""
    monkeypatch.setenv("CLIO_ARC_LIVENESS_STOP_NO_PROGRESS_S", "0.25")
    monkeypatch.setenv("CLIO_LM_STALL_WAIT_S", "0.25")
    monkeypatch.setenv("CLIO_LM_STREAM_SILENCE_S", "0.25")

    token = threading.Event()
    runner = SimpleNamespace(
        begin_timeout_stop=lambda _sid: (token.set(), True)[1],
        end_timeout_stop=lambda _sid: True,
    )
    bus = SimpleNamespace(last_publish_monotonic=lambda _sid: 0.0)
    state = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(bus=bus, turn_runner=runner)),
        sid="sess_wedged",
        turn_id="turn_wedged",
        bus=bus,
        turn_cancel_event=token,
        turn_progress_timeout_s=0.05,
        _watchdog_poll_s=0.02,
    )

    unblock = asyncio.Event()

    async def _swallows_cancel() -> str:
        while not unblock.is_set():
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                await unblock.wait()
        return "done"

    try:
        with pytest.raises(_TurnTimedOut) as caught:
            await await_turn_work(state, _swallows_cancel(), phase="setup")  # type: ignore[arg-type]
        assert caught.value.phase == "setup"
        assert caught.value.worker_detached is True
    finally:
        unblock.set()
        await asyncio.sleep(0)


def test_runtime_log_pump_creates_log_file_eagerly_on_zero_output(tmp_path: Path) -> None:
    """``clio-runtime.log`` exists on disk as soon as ``pump`` starts, even on 0 bytes."""
    target = tmp_path / "desktop" / "clio-runtime.log"
    log = BoundedLog(target, 64 * 1024)
    lines = pump(io.BytesIO(b""), log, FloodTracker(None, None, 1000))
    log.close()
    assert lines == 0
    assert target.is_file()


def test_session_events_returns_immediate_json_when_limit_or_json_accept_supplied() -> None:
    """``GET /v1/sessions/{sid}/events?limit=500`` returns a JSON snapshot immediately."""
    app = FastAPI()
    bus = EventBus()
    sess = SimpleNamespace(
        id="sess_json",
        status="running",
        to_wire=lambda: {
            "id": "sess_json",
            "title": "Test",
            "status": "running",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        },
    )
    app.state.bus = bus
    app.state.sessions = {"sess_json": sess}
    app.state.session_tasks = {}
    app.state.memory_events = {}
    app.state.shared_tokens = {}
    deps = SimpleNamespace(guard_direct_destructive_action=lambda **_kw: None)
    register_misc_routes(app, deps)  # type: ignore[arg-type]

    bus.publish(
        Event(
            type="session.status_changed",
            session_id="sess_json",
            payload={"status": "running"},
        )
    )

    with TestClient(app) as client:
        resp = client.get("/v1/sessions/sess_json/events?limit=500")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        body: dict[str, Any] = resp.json()
        assert body["session_id"] == "sess_json"
        assert body["status"] == "running"
        assert len(body["events"]) == 1
        assert body["events"][0]["type"] == "session.status_changed"
