"""Releasing a session drops only its in-memory copy; clio-core keeps everything.

The reserved ``_events`` family holds the session's semantic event log and the
transcript atoms the UI reloads from. Release used to ERASE that family from clio-core
whenever a durable trace was configured -- the default -- trusting the trace to hold
the history. clio-core
is the one context store: release never erases it, whatever the trace backend.
"""

from __future__ import annotations

import gc
import os
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast
from uuid import uuid4

from clio_agent.arc.fold_sessions import FoldSession, live_session
from clio_agent.arc.memory import EVENTS_SCOPE, ARCMemory
from clio_agent.arc.schema import Invocation
from clio_agent.arc.segment_cache import INVOCATION_INDEX_SCOPE
from clio_agent.arc.storage import ClioCoreStore
from clio_agent.arc.working_set_fold import FoldingSegmentStore
from clio_agent.gact.semantic_events import SemanticEvent


class _ResidencyRecorder:
    def __init__(self) -> None:
        self.resident: dict[tuple[str, str], int] = {}
        self.dropped_scopes: list[str] = []

    def scope_resident(self, session_id: str, scope: str, nbytes: int) -> None:
        self.resident[(session_id, scope)] = nbytes

    def scope_dropped(self, session_id: str, scope: str) -> None:
        self.resident.pop((session_id, scope), None)
        if scope != INVOCATION_INDEX_SCOPE:
            self.dropped_scopes.append(scope)

    def scope_touched(self, session_id: str, scope: str) -> None:
        return None


def _event(sid: str) -> SemanticEvent:
    return SemanticEvent(
        event_type="turn.started",
        session_id=sid,
        trace_id="trace_t1",
        turn_id="t1",
        occurred_at="2026-09-30T00:00:00+00:00",
        payload={"input": "the needle is 42"},
    )


def _invocation(sid: str, trace_id: str, started_at: float, duration_ms: float) -> Invocation:
    return Invocation(
        trace_id=trace_id,
        session_id=sid,
        parent_trace_id=None,
        agent_id="DataExpert",
        tier=2,
        source="native",
        duration_ms=duration_ms,
        status="success",
        input={"query": "read"},
        output={"answer": trace_id},
        started_at=started_at,
        completed_at=started_at + 0.1,
    )


def _log(arc: ARCMemory, sid: str) -> list[str]:
    return [s.content["payload"]["input"] for s in arc.render_segments(sid, EVENTS_SCOPE)]


def test_release_keeps_the_session_event_log_in_clio_core(tmp_path: Path) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    arc.record_semantic_event(_event("s1"))
    assert _log(arc, "s1") == ["the needle is 42"]

    arc.release_session("s1")

    assert _log(ARCMemory(data_dir=str(tmp_path / "arc")), "s1") == ["the needle is 42"]


def test_flush_and_release_keeps_every_session_event_log(tmp_path: Path) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    arc.record_semantic_event(_event("s1"))

    arc.flush_and_release()

    assert _log(ARCMemory(data_dir=str(tmp_path / "arc")), "s1") == ["the needle is 42"]


def test_idle_workers_release_temporary_namespace_while_peer_stays_live(arc: ARCMemory) -> None:
    arc.record_semantic_event(_event("s1"))

    def use_namespace() -> weakref.ReferenceType[ClioCoreStore]:
        # The test store factory deliberately retains its stores until fixture teardown.
        store = ClioCoreStore(
            config_path=os.environ["CLIO_ARC_STORE_CONFIG"],
            namespace=f"temporary-{uuid4().hex}",
            kinds=("invocations",),
        )
        store.put("invocations", "record", b"temporary")
        store.clear()
        assert store.get("invocations", "record") is None
        return weakref.ref(store)

    with ThreadPoolExecutor(max_workers=1) as worker:
        ref = worker.submit(use_namespace).result()
    # Future publication can wake the caller just before the worker drops its locals.
    deadline = time.monotonic() + 2
    while ref() is not None and time.monotonic() < deadline:
        gc.collect()
        if ref() is not None:
            time.sleep(0.01)
    assert ref() is None
    arc.release_session("s1")
    assert _log(arc, "s1") == ["the needle is 42"]


def test_guarded_eviction_aborts_during_live_session_and_normal_close_retires(
    tmp_path: Path,
) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), working_set_fold=True)
    arc.append_segment("s1", "notes", "observation", {"text": "active-fold"})
    fold_store = cast(FoldingSegmentStore, arc._segments)

    entered = threading.Event()
    allow_exit = threading.Event()
    captured: list[FoldSession] = []

    def _worker() -> None:
        with live_session(lambda: fold_store._session("s1")) as state:
            captured.append(state)
            entered.set()
            assert allow_exit.wait(timeout=5.0)

    worker = threading.Thread(target=_worker)
    worker.start()
    try:
        assert entered.wait(timeout=5.0)
        t0 = time.monotonic()
        res = arc.release_session("s1", should_abort=lambda: False)
        elapsed = time.monotonic() - t0
        assert res["aborted"] == 1
        assert elapsed < 1.0
    finally:
        allow_exit.set()
        worker.join(timeout=5.0)

    assert len(captured) == 1
    state = captured[0]
    assert not state.retired
    assert not state.dropped
    assert [s.content["text"] for s in arc.render_segments("s1", "notes")] == ["active-fold"]

    # Normal unguarded close waits for an active live_session and then retires cleanly.
    entered2 = threading.Event()
    allow_exit2 = threading.Event()
    close_done = threading.Event()
    close_res: list[dict[str, int]] = []

    def _worker2() -> None:
        with live_session(lambda: fold_store._session("s1")):
            entered2.set()
            assert allow_exit2.wait(timeout=5.0)

    def _closer() -> None:
        close_res.append(arc.release_session("s1"))
        close_done.set()

    worker2 = threading.Thread(target=_worker2)
    closer = threading.Thread(target=_closer)
    worker2.start()
    try:
        assert entered2.wait(timeout=5.0)
        closer.start()
        assert not close_done.wait(timeout=0.1)
    finally:
        allow_exit2.set()
        worker2.join(timeout=5.0)
        closer.join(timeout=5.0)

    assert close_done.is_set()
    assert close_res == [close_res[0]] and close_res[0]["aborted"] == 0
    assert state.retired
    assert state.dropped

    reloaded = ARCMemory(data_dir=str(tmp_path / "arc"), working_set_fold=True)
    assert [s.content["text"] for s in reloaded.render_segments("s1", "notes")] == ["active-fold"]


def test_invocation_residency_counts_distinct_keys_and_reloads_after_eviction(
    tmp_path: Path,
) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    rec = _ResidencyRecorder()
    arc._segments.set_residency(rec)

    ts = 1_700_000_000.0
    arc.store_invocation(_invocation("s1", "tr-same", ts, 10.0))
    first_bytes = rec.resident[("s1", INVOCATION_INDEX_SCOPE)]
    assert first_bytes > 0

    # Updating the identical (session_id, timestamp, trace_id) key keeps residency flat.
    arc.store_invocation(_invocation("s1", "tr-same", ts, 25.0))
    assert rec.resident[("s1", INVOCATION_INDEX_SCOPE)] == first_bytes

    # A distinct trace_id sharing the exact same timestamp increases residency.
    arc.store_invocation(_invocation("s1", "tr-other", ts, 30.0))
    assert rec.resident[("s1", INVOCATION_INDEX_SCOPE)] == first_bytes * 2

    evicted = arc.release_session("s1", should_abort=lambda: False)
    assert evicted["aborted"] == 0
    assert evicted["index"] == 2
    assert ("s1", INVOCATION_INDEX_SCOPE) not in rec.resident

    reloaded = ARCMemory(data_dir=str(tmp_path / "arc"))
    inv_same = reloaded.get_invocation("tr-same")
    inv_other = reloaded.get_invocation("tr-other")
    assert inv_same is not None and inv_same.duration_ms == 25.0
    assert inv_other is not None and inv_other.duration_ms == 30.0


def test_guarded_eviction_partial_segment_abort_reactivation_and_reload(tmp_path: Path) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), working_set_fold=False)
    rec = _ResidencyRecorder()
    arc._segments.set_residency(rec)
    arc.record_semantic_event(_event("s1"))
    arc.append_segment("s1", "notes", "observation", {"text": "keep-me"})

    # Flip should_abort true as soon as the first scope is dropped mid-eviction.
    partial = arc.release_session("s1", should_abort=lambda: bool(rec.dropped_scopes))
    assert partial["aborted"] == 1
    assert partial["segments"] == 1

    # Reactivated session stays intact and readable; subsequent idle eviction drops hot state.
    assert _log(arc, "s1") == ["the needle is 42"]
    assert [s.content["text"] for s in arc.render_segments("s1", "notes")] == ["keep-me"]

    idle = arc.release_session("s1", should_abort=lambda: False)
    assert idle["aborted"] == 0

    reloaded = ARCMemory(data_dir=str(tmp_path / "arc"), working_set_fold=False)
    assert _log(reloaded, "s1") == ["the needle is 42"]
    assert [s.content["text"] for s in reloaded.render_segments("s1", "notes")] == ["keep-me"]
