"""Boundary contract tests for ARC high-resolution UTC wall clock (#820)."""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from clio_agent.arc.clock import CLOCK_SOURCE, utcnow, utcnow_iso, wall_time
from clio_agent.arc.live import _MemoryStore, build_event_content
from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.schema import Invocation
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.task_event_lane import append_lane
from clio_agent.gact.task_event_merge import session_log_segments


def test_wall_clock_matches_utc_epoch_and_formats_iso() -> None:
    before = time.time()
    ts = wall_time()
    dt = utcnow()
    iso = utcnow_iso()
    after = time.time()

    assert abs(ts - before) < 0.2
    assert abs(ts - after) < 0.2
    assert dt.tzinfo == timezone.utc
    assert abs(dt.timestamp() - ts) < 0.05

    parsed = datetime.fromisoformat(iso)
    assert parsed.tzinfo == timezone.utc
    assert abs(parsed.timestamp() - ts) < 0.05

    if sys.platform == "win32" and sys.version_info < (3, 13):
        assert CLOCK_SOURCE == "win32.GetSystemTimePreciseAsFileTime"
    else:
        assert CLOCK_SOURCE == "stdlib"


def test_rapid_live_projection_preserves_durations_and_shared_turn_times(tmp_path: Path) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), store=_MemoryStore())
    sid = "sess-rapid-live"
    for i in range(10):
        turn_id = f"turn-{i:02d}"
        arc.on_semantic_event(
            SemanticEvent(
                event_type="turn.started",
                session_id=sid,
                trace_id=turn_id,
                turn_id=turn_id,
                status="running",
                payload={"input": f"q{i}"},
            )
        )
        arc.on_semantic_event(
            SemanticEvent(
                event_type="turn.completed",
                session_id=sid,
                trace_id=turn_id,
                turn_id=turn_id,
                status="completed",
                payload={"final_message": {"content": f"a{i}"}},
            )
        )

    projected = arc.project_live_invocations(sid)
    assert [inv.trace_id for inv in projected] == [f"turn-{i:02d}" for i in range(10)]
    assert all(inv.duration_ms > 0.0 for inv in projected)
    started = [inv.started_at for inv in projected]
    assert started == sorted(started)

    # Multi-expert turn intentionally shares turn start/completion times with distinct trace IDs.
    shared_sid = "sess-shared-turn"
    arc.on_semantic_event(
        SemanticEvent(
            event_type="turn.started",
            session_id=shared_sid,
            trace_id="turn-shared",
            turn_id="turn-shared",
            status="running",
            payload={"input": "multi"},
        )
    )
    arc.on_semantic_event(
        SemanticEvent(
            event_type="expert.response.completed",
            session_id=shared_sid,
            trace_id="turn-shared",
            turn_id="turn-shared",
            status="completed",
            actor={"agent_id": "expert_a"},
            payload={"answer": "a"},
        )
    )
    arc.on_semantic_event(
        SemanticEvent(
            event_type="expert.response.completed",
            session_id=shared_sid,
            trace_id="turn-shared",
            turn_id="turn-shared",
            status="completed",
            actor={"agent_id": "expert_b"},
            payload={"answer": "b"},
        )
    )
    arc.on_semantic_event(
        SemanticEvent(
            event_type="turn.completed",
            session_id=shared_sid,
            trace_id="turn-shared",
            turn_id="turn-shared",
            status="completed",
            payload={"final_message": {"content": "done"}},
        )
    )
    shared = arc.project_live_invocations(shared_sid)
    assert [inv.trace_id for inv in shared] == [
        "turn-shared:expert_a",
        "turn-shared:expert_b",
    ]
    assert shared[0].started_at == shared[1].started_at
    assert shared[0].completed_at == shared[1].completed_at
    assert shared[0].duration_ms == shared[1].duration_ms


def test_rapid_cross_lane_merge_and_store_invocation_preserve_order(tmp_path: Path) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), store=_MemoryStore())
    for r in range(5):
        sid = f"sess-merge-{r}"
        turn_id = f"t-{r}"
        seq_events = [
            ("events", "turn.started", 1),
            ("lane", "task.observed", 2),
            ("events", "tool.call.started", 3),
            ("lane", "task.observed", 4),
            ("events", "tool.call.completed", 5),
            ("events", "turn.completed", 6),
        ]
        for where, etype, seq in seq_events:
            ev = SemanticEvent(
                event_type=etype,
                session_id=sid,
                trace_id=f"tr-{r}",
                turn_id=turn_id,
                status="running" if etype.endswith(".started") else "completed",
                payload={"seq": seq},
            )
            if where == "events":
                arc.on_semantic_event(ev)
            else:
                content = build_event_content(ev)
                assert content is not None
                append_lane(arc, sid, content, turn_id=turn_id)
        merged = list(session_log_segments(arc, sid))
        observed = [int(seg.content["payload"]["seq"]) for seg in merged]
        assert observed == [1, 2, 3, 4, 5, 6]

    expected_trace_ids: list[str] = []
    for i in range(10):
        tid = f"inv-{i:02d}"
        expected_trace_ids.append(tid)
        inv = Invocation(
            trace_id=tid,
            session_id="sess-store",
            parent_trace_id=None,
            agent_id="DataExpert",
            tier=2,
            source="native",
            duration_ms=1.0,
            status="success",
            input={"i": i},
            output={"ok": True},
        )
        arc.store_invocation(inv)

    by_agent = arc.get_invocations_by_agent("DataExpert", limit=20)
    assert [inv.trace_id for inv in by_agent] == list(reversed(expected_trace_ids))
