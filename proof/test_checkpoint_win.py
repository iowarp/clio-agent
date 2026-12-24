"""Hosted-only Windows ARC observations; not part of the product checkpoint."""

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from clio_agent.arc import storage
from clio_agent.arc.clock import CLOCK_SOURCE, wall_time
from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.schema import Invocation
from clio_agent.gact import session_store
from tests._cte_isolation import private_daemon_identity


def invocation(key: str, sid: str = "session") -> Invocation:
    return Invocation(
        trace_id=key,
        session_id=sid,
        parent_trace_id=None,
        agent_id="synthetic",
        tier=1,
        source="native",
        duration_ms=1.0,
        status="success",
        input={},
        output={},
    )


def test_clock() -> None:
    assert sys.platform == "win32" and sys.version_info[:2] == (3, 12)
    assert CLOCK_SOURCE == "win32.GetSystemTimePreciseAsFileTime"
    n = 200_000
    before = sum(time.time() == time.time() for _ in range(n))
    after = sum(wall_time() == wall_time() for _ in range(n))
    samples = [invocation(f"reverse-{i:05d}") for i in reversed(range(1000))]
    starts = [row.started_at for row in samples]
    positive = sum(row.completed_at > row.started_at for row in samples)
    print(
        "clock",
        sys.version,
        time.get_clock_info("time"),
        CLOCK_SOURCE,
        "pairs",
        n,
        "stdlib ties",
        before,
        "ARC ties",
        after,
        "1000 invocation starts",
        len(set(starts)),
        "positive durations",
        positive,
    )
    assert after < before and after < n // 10
    assert starts == sorted(starts) and len(set(starts)) > 990 and positive > 900


def test_namespace_clear(tmp_path: Path, _clio_private_cte_daemon) -> None:
    topology = _clio_private_cte_daemon
    assert topology and Path(os.environ["CLIO_RUNTIME_STATE_DIR"]) == topology.state_dir
    a = storage.make_arc_store(backend="cte", namespace="proof-a")
    b = storage.make_arc_store(backend="cte", namespace="proof-ab")
    assert isinstance(a, storage.ClioCoreStore) and isinstance(b, storage.ClioCoreStore)
    identity = private_daemon_identity(topology.state_dir)
    assert identity is not None
    left = ARCMemory(data_dir=str(tmp_path / "a"), store=a)
    right = ARCMemory(data_dir=str(tmp_path / "b"), store=b)
    left.store_invocation(invocation("shared", "A"))
    right.store_invocation(invocation("shared", "B"))
    for i in range(130):
        b.put("invocations", f"peer-{i}", b"neighbor")
    assert a.get("invocations", "shared") != b.get("invocations", "shared")
    assert a.get("invocations", "shared") and not a.get("invocations", "peer-0")
    start = time.perf_counter()
    left.clear_all()
    elapsed = time.perf_counter() - start
    reopened = storage.make_arc_store(backend="cte", namespace="proof-ab")
    assert a.get("invocations", "shared") is None
    peer = ARCMemory(data_dir=str(tmp_path / "again"), store=reopened)
    assert peer.get_invocation("shared").session_id == "B"
    assert all(reopened.get("invocations", f"peer-{i}") == b"neighbor" for i in range(130))
    assert private_daemon_identity(topology.state_dir) == identity
    print(
        "Core",
        version("iowarp-core"),
        "private daemon",
        identity,
        "tags",
        a.tag("invocations"),
        b.tag("invocations"),
        "clear seconds",
        elapsed,
        "sibling intact after reopen: 131/131",
    )


@pytest.mark.parametrize("guard", [True, False])
def test_arrival_in_drain_gap(tmp_path, monkeypatch, guard) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    arc.store_invocation(invocation("first"))
    entered, resume, gap, redrain = Event(), Event(), Event(), Event()
    put = arc._store.put
    drain = arc._drain_inflight_invocations

    def hold(kind, name, data):
        if kind == "invocations" and name == "late":
            entered.set()
            assert resume.wait(20)
        return put(kind, name, data)

    def observe(*args, **kwargs):
        if gap.is_set():
            redrain.set()
            return drain(*args, **kwargs)
        pending = drain(*args, **kwargs)
        assert pending == 0
        gap.set()
        assert entered.wait(10)
        return pending

    with ThreadPoolExecutor(2) as pool, monkeypatch.context() as patch:
        patch.setattr(arc._store, "put", hold)
        patch.setattr(arc, "_drain_inflight_invocations", observe)
        close = pool.submit(
            arc.release_session, "session", should_abort=(lambda: False) if guard else None
        )
        try:
            assert gap.wait(10)
            writer = pool.submit(arc.store_invocation, invocation("late"))
            assert entered.wait(10)
            if guard:
                result = close.result(10)
                assert (result["aborted"], result["inflight_pending"], result["index"]) == (1, 1, 0)
            else:
                assert redrain.wait(10) and not close.done()
        finally:
            resume.set()
        writer.result(10)
        result = close.result(10)
        if not guard:
            assert (result["aborted"], result["inflight_pending"], result["index"]) == (0, 0, 2)
    settled = arc.release_session("session")
    assert settled["index"] == (2 if guard else 0) and settled["inflight_pending"] == 0
    reopened = ARCMemory(data_dir=str(tmp_path / "arc"))
    assert all(reopened.get_invocation(key) for key in ("first", "late"))
    print("gap guard", guard, "redrain", redrain.is_set(), result, "next", settled, "reload 2/2")


@pytest.mark.parametrize("failed", [False, True])
def test_pending_visible_and_retires(tmp_path, monkeypatch, caplog, failed) -> None:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), working_set_fold=False)
    arc.store_invocation(invocation("first"))
    put = arc._store.put
    resume = Event()
    entered = {"late-a": Event(), "late-b": Event()}
    traces = []

    def hold(kind, name, data):
        if kind == "invocations" and name in entered:
            entered[name].set()
            assert resume.wait(20)
            if failed:
                raise OSError("controlled write failure")
        return put(kind, name, data)

    with ThreadPoolExecutor(2) as pool, monkeypatch.context() as patch:
        patch.setattr(arc._store, "put", hold)
        patch.setattr(
            session_store.trace, "event", lambda tag, msg, *args: traces.append((tag, msg % args))
        )
        futures = [pool.submit(arc.store_invocation, invocation(key)) for key in entered]
        try:
            assert all(event.wait(10) for event in entered.values())
            with monkeypatch.context() as bounds:
                bounds.setenv("CLIO_ARC_LIVENESS_STALL_AFTER_S", "0.25")
                bounds.setenv("CLIO_ARC_LIVENESS_MAX_WAIT_S", "0.5")
                guarded = arc.release_session("session", should_abort=lambda: False)
                assert guarded["aborted"] == 1 and guarded["inflight_pending"] == 2
                app = SimpleNamespace(state=SimpleNamespace(arc=arc))
                session_store._release_session_arc(app, "session")
                assert any(
                    tag == "SESSION-ARC" and "inflight_pending=2" in msg for tag, msg in traces
                )
                assert any(
                    record.name == session_store.__name__
                    and "inflight_pending=2" in record.message
                    and "reason=inflight_drain_timeout" in record.message
                    for record in caplog.records
                )
                print("timeout", guarded, [msg for tag, msg in traces if tag == "SESSION-ARC"])
        finally:
            resume.set()
        for f in futures:
            if failed:
                with pytest.raises(OSError, match="controlled write failure"):
                    f.result(10)
            else:
                f.result(10)
    assert "session" not in arc._inflight_inv and "session" not in arc._released_while_inflight
    if failed:
        assert "session" not in arc._session_activity_seq
        assert "session" not in arc._segments._invocation_residency_seq
    settled = arc.release_session("session")
    assert settled["inflight_pending"] == settled["aborted"] == 0
    assert settled["index"] == (0 if failed else 2)
    assert "session" not in arc._segments._invocation_residency_seq
    reopened = ARCMemory(data_dir=str(tmp_path / "arc"))
    assert reopened.get_invocation("first")
    assert all((reopened.get_invocation(key) is None) == failed for key in entered)
    print("late failures", failed, "settled", settled, "retired, durable re-read verified")
