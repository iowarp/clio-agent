"""Tests for fx subagent tool-call mapping and real /compact + usage_update compaction events."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.gact.acp import engine_state, fx_adapter, turn_ledger
from clio_agent.gact.acp.types import AcpError, AcpUsage
from clio_agent.gact.events import Event
from clio_agent.gact.sessions import SessionStore


class _Bus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event: Event) -> None:
        self.events.append((event.type, dict(event.payload)))


def _make_app(tmp_path: Any) -> tuple[Any, str, _Bus]:
    sessions = SessionStore(tmp_path / "sessions.json")
    sess = sessions.create(
        workspace_id="ws_default",
        title="Code",
        metadata={"session_kind": "code", "code": {"engine_id": "fx"}},
    )
    bus = _Bus()
    app = SimpleNamespace(state=SimpleNamespace(sessions=sessions, messages={sess.id: []}, bus=bus))
    return app, sess.id, bus


def _text_block(text: str) -> list[dict[str, Any]]:
    return [{"type": "content", "content": {"type": "text", "text": text}}]


def test_subagent_tool_calls_and_reports_emit_delegate_status_without_raw_tool_rows(
    tmp_path: Any,
) -> None:
    app, sid, bus = _make_app(tmp_path)
    acc = turn_ledger.TurnAccumulator()

    # Opening a subagent message emits running status and hides the raw JSON tool row.
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call_1",
                "name": "subagent",
                "kind": "other",
                "status": "pending",
                "rawInput": {"action": "message", "agent": "inspector", "message": "audit a.py"},
            }
        },
    )
    # Tool ack for message is hidden (does not mark completed before the report arrives).
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call_1",
                "status": "completed",
                "content": _text_block(
                    json.dumps({"ok": True, "result": "Sent.", "error_code": None})
                ),
            }
        },
    )
    # Wait/status/close subagent housekeeping calls are hidden too.
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call_wait",
                "name": "subagent",
                "kind": "other",
                "rawInput": {"action": "wait"},
            }
        },
    )
    # Structured report updates the same agent row in place.
    report = json.dumps(
        {
            "agent": "inspector",
            "child_id": "ch_1",
            "work_id": "w_1",
            "outcome": "completed",
            "output": "a.py has 2 issues",
        }
    )
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call_1",
                "content": _text_block(fx_adapter._SUBAGENT_REPORT + report + "\n"),
            }
        },
    )
    # A child's own tool call (non-subagent name) still renders as a normal tool row.
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "subagent:inspector:call_sh",
                "name": "shell",
                "kind": "execute",
                "status": "pending",
            }
        },
    )

    assert bus.events[:2] == [
        (
            "code.subagent.status",
            {"agent": "inspector", "status": "running", "current_call": "audit a.py"},
        ),
        (
            "code.subagent.status",
            {
                "agent": "inspector",
                "status": "completed",
                "work_id": "w_1",
                "outcome": "a.py has 2 issues",
            },
        ),
    ]
    assert len(bus.events) == 3
    ev_type, ev_payload = bus.events[2]
    assert ev_type == "code.tool.update"
    assert {
        k: ev_payload[k] for k in ("sessionUpdate", "toolCallId", "name", "kind", "status")
    } == {
        "sessionUpdate": "tool_call",
        "toolCallId": "subagent:inspector:call_sh",
        "name": "shell",
        "kind": "execute",
        "status": "pending",
    }
    assert ev_payload["tool"]["presentation"]["action"] == "Run"
    assert len(acc.tool_calls) == 1


def test_subagent_errors_stops_and_cross_turn_lost_report(tmp_path: Any) -> None:
    app, sid, bus = _make_app(tmp_path)
    acc = turn_ledger.TurnAccumulator()

    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call",
                "toolCallId": "call_stop",
                "name": "subagent",
                "rawInput": {"action": "stop", "agent": "worker"},
            }
        },
    )
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call_stop",
                "status": "completed",
                "content": _text_block(json.dumps({"ok": True, "result": "Stopped."})),
            }
        },
    )
    # Cross-turn report (call_prev opened in an earlier turn, not in acc.subagent_calls).
    lost = json.dumps(
        {
            "agent": "auditor",
            "child_id": "ch_2",
            "work_id": "w_2",
            "outcome": "lost",
            "cause": "process exited",
        }
    )
    turn_ledger.apply_acp_update(
        app,
        sid,
        acc,
        {
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call_prev",
                "content": _text_block(fx_adapter._SUBAGENT_REPORT + lost + "\n"),
            }
        },
    )

    assert bus.events == [
        ("code.subagent.status", {"agent": "worker", "status": "stopped"}),
        (
            "code.subagent.status",
            {
                "agent": "auditor",
                "status": "failed",
                "work_id": "w_2",
                "cause": "process exited",
            },
        ),
    ]


@pytest.mark.asyncio
async def test_manual_compact_and_followup_usage_drop(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, sid, bus = _make_app(tmp_path)
    handle = SimpleNamespace(
        session_id=sid,
        acp_session_id="acp_1",
        proxy=None,
        notes=[],
        user_cancelled=False,
        engine_spec=SimpleNamespace(id="fx"),
        session_result={"_meta": {"fx": {"hooksVersion": 1}}},
    )

    async def _start(*_a: Any, **_kw: Any) -> str:
        return "turn_cmp_1"

    async def _fin(*_a: Any, **_kw: Any) -> Any:
        return None

    monkeypatch.setattr(turn_ledger, "record_turn_start", _start)
    monkeypatch.setattr(turn_ledger, "finalize_turn_ledger", _fin)

    # Prior turn recorded 40,000 tokens used.
    acc0 = turn_ledger.TurnAccumulator()
    frames = turn_ledger.apply_acp_update(
        app, sid, acc0, {"update": {"sessionUpdate": "usage_update", "used": 40000, "size": 200000}}
    )
    await engine_state.keep(app, sid, frames)
    bus.events.clear()

    # /compact succeeds (no synthesized in_progress) and records pending compaction.
    turn = await turn_ledger.open_turn(app, handle, "/compact")
    assert turn.compact
    await turn_ledger.finish_turn(app, handle, turn, {"stopReason": "end_turn"}, None)
    comp_events = [p for t, p in bus.events if t == "code.compaction.progress"]
    assert comp_events == [
        {
            "compaction_id": turn.turn_id,
            "status": "completed",
            "origin": "manual",
            "before_tokens": 40000,
        }
    ]
    assert app.state.sessions.get(sid).metadata["code_engine"]["pending_compaction"] == {
        "compaction_id": turn.turn_id,
        "before": 40000,
    }

    # Next turn's usage_update reports the lower post-compaction context and clears pending state.
    bus.events.clear()
    acc1 = turn_ledger.TurnAccumulator()
    frames = turn_ledger.apply_acp_update(
        app, sid, acc1, {"update": {"sessionUpdate": "usage_update", "used": 9500, "size": 200000}}
    )
    await engine_state.keep(app, sid, frames)
    assert [t for t, _ in bus.events] == ["code.compaction.progress", "code.context.update"]
    assert bus.events[0][1] == {
        "compaction_id": turn.turn_id,
        "status": "completed",
        "origin": "manual",
        "before_tokens": 40000,
        "after_tokens": 9500,
        "summary": "Context reduced from 40,000 to 9,500 tokens.",
    }
    assert app.state.sessions.get(sid).metadata["code_engine"]["pending_compaction"] is None


@pytest.mark.asyncio
async def test_failed_compact_and_auto_compaction_usage_drop(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, sid, bus = _make_app(tmp_path)
    handle = SimpleNamespace(
        session_id=sid,
        acp_session_id="acp_1",
        proxy=None,
        notes=[],
        user_cancelled=False,
        engine_spec=SimpleNamespace(id="fx"),
        session_result={"_meta": {"fx": {"hooksVersion": 1}}},
    )

    async def _start(*_a: Any, **_kw: Any) -> str:
        return "turn_cmp_2"

    async def _fin(*_a: Any, **_kw: Any) -> Any:
        return None

    monkeypatch.setattr(turn_ledger, "record_turn_start", _start)
    monkeypatch.setattr(turn_ledger, "finalize_turn_ledger", _fin)

    # /compact fails cleanly when fx says there is nothing to compact.
    turn = await turn_ledger.open_turn(app, handle, "/compact")
    await turn_ledger.finish_turn(app, handle, turn, None, AcpError("No context to compact."))
    assert [p for t, p in bus.events if t == "code.compaction.progress"] == [
        {
            "compaction_id": turn.turn_id,
            "status": "failed",
            "origin": "manual",
            "error": "No context to compact.",
        }
    ]
    assert "pending_compaction" not in app.state.sessions.get(sid).metadata.get("code_engine", {})

    # Auto-compaction: context drops within the same window size without /compact.
    bus.events.clear()
    acc = turn_ledger.TurnAccumulator()
    await engine_state.keep(
        app,
        sid,
        turn_ledger.apply_acp_update(
            app,
            sid,
            acc,
            {"update": {"sessionUpdate": "usage_update", "used": 120000, "size": 200000}},
        ),
    )
    await engine_state.keep(
        app,
        sid,
        turn_ledger.apply_acp_update(
            app,
            sid,
            acc,
            {"update": {"sessionUpdate": "usage_update", "used": 30000, "size": 200000}},
        ),
    )
    # Switching model (different window size) does not fabricate an auto-compaction drop.
    await engine_state.keep(
        app,
        sid,
        turn_ledger.apply_acp_update(
            app,
            sid,
            acc,
            {"update": {"sessionUpdate": "usage_update", "used": 10000, "size": 128000}},
        ),
    )
    drops = [p for t, p in bus.events if t == "code.compaction.progress"]
    assert drops == [
        {
            "compaction_id": "auto_120000_30000",
            "status": "completed",
            "origin": "auto",
            "before_tokens": 120000,
            "after_tokens": 30000,
            "summary": "Context reduced from 120,000 to 30,000 tokens.",
        }
    ]
    assert isinstance(acc.acp_usage, AcpUsage)
