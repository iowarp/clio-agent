"""Boot-boundary contract for emitting the ``sandbox.state`` conformance event off-loop.

``_construct_agent_async`` runs on the registered GACT server event loop. Calling
``sandbox.emit_boot_state_event`` directly on that loop triggers
:class:`~clio_agent.arc.loop_guard.LoopThreadStoreWrite` on ``_events`` and silently
drops the boot status event with ``reason=sandbox_state_emit_failed``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.arc import loop_guard
from clio_agent.arc.live import _MemoryStore
from clio_agent.arc.memory import ARCMemory
from clio_agent.gact import agent_initialization, server_boot
from clio_agent.gact.app import _construct_agent_async, build_app
from clio_agent.gact.artifacts import cas_gc, registry_boot
from clio_agent.gact.runtime.globals import _emit_semantic_event, _set_app_arc
from clio_agent.gact.trace_attribution import SYSTEM_TRACE_ID
from clio_agent.runtime import sandbox as sb


def _stub_boot_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    arc: ARCMemory,
    order: list[str],
) -> Any:
    """Stub heavy agent/bootstrap side effects while keeping the real ARC + loop-guard seam."""

    import clio_agent.agent as agent_mod
    import clio_agent.config as config_mod
    import clio_agent.gact.app as app_mod

    fake_agent = SimpleNamespace(arc=arc, _main_lm=object(), _dspy_adapter=object())

    async def _fake_process_arc_off_loop(app: Any) -> ARCMemory:
        def _record_boot_context() -> ARCMemory:
            _set_app_arc(app, arc)
            _emit_semantic_event(
                app,
                SYSTEM_TRACE_ID,
                "context.mode",
                status="completed",
                summary="CLIO runs on clio-core.",
                actor={"mechanism": "harness"},
                payload={"mode": "core"},
            )
            order.append("context.mode")
            return arc

        return await asyncio.to_thread(_record_boot_context)

    async def _fake_boot_fold(app: Any, loop: asyncio.AbstractEventLoop) -> bool:
        del app, loop
        order.append("artifact_registry")
        return True

    async def _fake_await_task_runtime_ready(app: Any) -> bool:
        del app
        return True

    def _fake_mark_ready(app: Any, agent: Any, *, boot: bool = False) -> None:
        del boot
        app.state.agent = agent
        order.append("agent_ready")

    monkeypatch.setattr(server_boot, "process_arc_off_loop", _fake_process_arc_off_loop)
    monkeypatch.setattr(
        server_boot,
        "ensure_agent_sdk_preloaded",
        lambda: SimpleNamespace(configure=lambda **_kw: None),
    )
    monkeypatch.setattr(config_mod, "load_config_from_env", lambda: object())
    monkeypatch.setattr(agent_mod, "ClioAgent", lambda **_kw: fake_agent)
    monkeypatch.setattr(agent_initialization, "update_provider_profile", lambda _a, _ag: None)
    monkeypatch.setattr(registry_boot, "boot_fold_artifact_registry_offloop", _fake_boot_fold)
    monkeypatch.setattr(agent_initialization, "mark_agent_ready", _fake_mark_ready)
    monkeypatch.setattr(server_boot, "await_task_runtime_ready", _fake_await_task_runtime_ready)
    monkeypatch.setattr(cas_gc, "start_boot_cas_gc", lambda _a, _l: None)
    monkeypatch.setattr(app_mod, "_lazy_install_tool_runtime_hooks", lambda _a: None)
    return fake_agent


def test_boot_emits_single_sandbox_state_event_off_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), store=_MemoryStore())
    app = build_app(sessions_path=tmp_path / "sessions.json", arc=arc)
    sandbox_state = sb.SandboxResult(
        mechanism=sb.MECHANISM_LANDLOCK,
        active=True,
        reason=sb.REASON_FENCE_ACTIVE,
        details={"probe": "boot-boundary"},
    )
    app.state.sandbox = sandbox_state

    order: list[str] = []
    fake_agent = _stub_boot_dependencies(monkeypatch, arc=arc, order=order)

    emit_threads: list[int] = []
    emit_started = threading.Event()
    allow_emit_finish = threading.Event()
    real_emit = sb.emit_boot_state_event

    def _observed_emit(target_app: Any, state: sb.SandboxResult | None) -> None:
        emit_threads.append(threading.get_ident())
        emit_started.set()
        assert allow_emit_finish.wait(timeout=5.0), (
            "event loop did not advance during off-loop emit"
        )
        real_emit(target_app, state)
        order.append("sandbox.state")

    monkeypatch.setattr(sb, "emit_boot_state_event", _observed_emit)

    loop_thread_id: list[int] = []
    loop_ticked_during_emit = False

    async def _run() -> None:
        nonlocal loop_ticked_during_emit
        loop = asyncio.get_running_loop()
        loop_thread_id.append(threading.get_ident())
        loop_guard.reset_guard_hits()
        loop_guard.register_server_loop(loop)
        try:
            boot_task = asyncio.create_task(_construct_agent_async(app))
            # Prove the server event loop stays responsive while the emit runs off-loop.
            while not emit_started.is_set() and not boot_task.done():
                await asyncio.sleep(0.005)
            assert emit_started.is_set()
            loop_ticked_during_emit = True
            allow_emit_finish.set()
            await boot_task
        finally:
            allow_emit_finish.set()
            loop_guard.unregister_server_loop(loop)

    caplog.set_level(logging.WARNING, logger="clio_agent.runtime.sandbox_doctor")
    try:
        asyncio.run(_run())
        write_hits = [hit for hit in loop_guard.guard_hits() if hit[0] == "write"]
        assert write_hits == []
        assert loop_ticked_during_emit is True
        assert emit_threads and emit_threads[0] != loop_thread_id[0]
        assert app.state.agent is fake_agent
        assert order == ["context.mode", "sandbox.state", "artifact_registry", "agent_ready"]
        assert not any("sandbox_state_emit_failed" in rec.getMessage() for rec in caplog.records)

        arc_events = [seg.content for seg in arc._live.iter_session_event_segments(SYSTEM_TRACE_ID)]
        arc_types = [ev.get("event_type") for ev in arc_events]
        assert arc_types == ["context.mode", "sandbox.state"]
        sandbox_ev = arc_events[1]
        assert sandbox_ev["payload"] == {
            "mechanism": sb.MECHANISM_LANDLOCK,
            "active": True,
            "reason": sb.REASON_FENCE_ACTIVE,
            "details": {"probe": "boot-boundary"},
        }

        trace_backend = getattr(app.state, "semantic_trace_backend", None)
        if trace_backend is not None and callable(getattr(trace_backend, "close", None)):
            trace_backend.close()
        trace_file = tmp_path / "semantic_traces" / f"{SYSTEM_TRACE_ID}.semantic.jsonl"
        assert trace_file.is_file()
        trace_rows = [
            json.loads(line)
            for line in trace_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        sandbox_trace_rows = [row for row in trace_rows if row.get("event_type") == "sandbox.state"]
        assert len(sandbox_trace_rows) == 1
        assert [row.get("event_type") for row in trace_rows][:2] == [
            "context.mode",
            "sandbox.state",
        ]
        assert sandbox_trace_rows[0]["payload"] == {
            "mechanism": sb.MECHANISM_LANDLOCK,
            "active": True,
            "reason": sb.REASON_FENCE_ACTIVE,
            "details": {"probe": "boot-boundary"},
        }
    finally:
        loop_guard.reset_guard_hits()
        trace_backend = getattr(app.state, "semantic_trace_backend", None)
        if trace_backend is not None and callable(getattr(trace_backend, "close", None)):
            trace_backend.close()


def test_boot_sandbox_state_emit_failure_logs_reason_and_keeps_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import clio_agent.gact.runtime.globals as gact_globals

    arc = ARCMemory(data_dir=str(tmp_path / "arc"), store=_MemoryStore())
    app = build_app(sessions_path=tmp_path / "sessions.json", arc=arc)
    app.state.sandbox = sb.SandboxResult(
        mechanism=sb.MECHANISM_NONE,
        active=False,
        reason=sb.REASON_NOT_INSTALLED,
    )

    order: list[str] = []
    fake_agent = _stub_boot_dependencies(monkeypatch, arc=arc, order=order)
    real_emit = gact_globals._emit_semantic_event

    def _fail_sandbox_emit(
        target_app: Any, sid: str, event_type: str, **kwargs: Any
    ) -> dict[str, Any]:
        if event_type == "sandbox.state":
            raise RuntimeError("simulated store failure")
        return real_emit(target_app, sid, event_type, **kwargs)

    monkeypatch.setattr(gact_globals, "_emit_semantic_event", _fail_sandbox_emit)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        loop_guard.reset_guard_hits()
        loop_guard.register_server_loop(loop)
        try:
            await _construct_agent_async(app)
        finally:
            loop_guard.unregister_server_loop(loop)

    caplog.set_level(logging.WARNING, logger="clio_agent.runtime.sandbox_doctor")
    try:
        asyncio.run(_run())
        assert [hit for hit in loop_guard.guard_hits() if hit[0] == "write"] == []
        assert app.state.agent is fake_agent
        assert order == ["context.mode", "artifact_registry", "agent_ready"]
        warnings = [rec.getMessage() for rec in caplog.records]
        assert any(
            "reason=sandbox_state_emit_failed" in msg and "simulated store failure" in msg
            for msg in warnings
        )
    finally:
        loop_guard.reset_guard_hits()
        trace_backend = getattr(app.state, "semantic_trace_backend", None)
        if trace_backend is not None and callable(getattr(trace_backend, "close", None)):
            trace_backend.close()
