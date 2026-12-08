"""Tests for the per-RPC stall (failure-to-progress) guard (#948 S4).

The incident: a ZOMBIE clio-core daemon (RPC port still ACCEPTS connections while its
runtime is internally dead) makes a native op CONNECT and then never return, freezing
the caller (the event loop) forever. The #892 socket-probe gate cannot catch this — the
socket is alive — so this guard watches for FAILURE TO PROGRESS at the individual RPC
level: a call that returns nothing within ``stall_after_s`` is a stalled peer. It is
NOT an absolute/wall-clock bound: a call that responds (even just under the window) on a
later attempt SUCCEEDS — long-running work is never killed for duration.

Hermetic: the "stalled peer" is a callable that blocks on an Event (no daemon, no socket
double needed). Sabotage anchors are noted per-test — dropping the reconnect step or the
typed degrade turns the corresponding assertion red.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import pytest

import clio_agent.arc.rpc_liveness as rpc_liveness
from clio_agent.arc.clio_core_async_ops import TagIds
from clio_agent.arc.clio_core_liveness import ClioCoreRuntimeLostError, LivenessGate
from clio_agent.arc.rpc_liveness import (
    RPC_STALLED_REASON,
    LivenessPolicy,
    call_with_liveness,
    guard_store_op,
    resolve_liveness_policy,
)
from clio_agent.arc.storage import ClioCoreStore
from clio_agent.errors import format_error_response

# A fast policy so the stall window is a fraction of a second under test.
_FAST = LivenessPolicy(stall_after_s=0.05, retries=2, backoff_initial_s=0.0, backoff_max_s=0.0)
_NO_SLEEP = lambda _s: None  # noqa: E731 - trivial test seam


class _ReadyFuture:
    """A completed ``clio_cte_core_ext.Future`` stand-in."""

    def __init__(self, code: int = 0) -> None:
        self._code = code

    def done(self) -> bool:
        return True

    def wait(self, _max_sec: float = -1.0) -> int:
        return self._code


class _StallingCall:
    """A callable that STALLS (blocks) on its first ``stall_attempts`` invocations, then
    returns ``result``. Mirrors a zombie RPC: the stalled invocations are abandoned by
    the watcher (daemon threads) and released at teardown so nothing leaks past the test.
    """

    def __init__(self, stall_attempts: int, result: str = "ok") -> None:
        self.stall_attempts = stall_attempts
        self.result = result
        self.calls = 0
        self._lock = threading.Lock()
        self._release = threading.Event()

    def __call__(self) -> str:
        with self._lock:
            self.calls += 1
            n = self.calls
        if n <= self.stall_attempts:
            self._release.wait(10.0)  # abandoned by the watcher; released at teardown
            raise RuntimeError("released after abandonment (never observed by the caller)")
        return self.result

    def release(self) -> None:
        self._release.set()


@pytest.fixture
def released():
    """Release any abandoned stalling threads after the test."""
    calls: list[_StallingCall] = []
    yield calls
    for c in calls:
        c.release()


# --------------------------------------------------------------------------- #
# stall -> reconnect(N) -> typed degrade  (primary incident fix + sabotage anchor)
# --------------------------------------------------------------------------- #


def test_stalled_rpc_retries_with_reconnect_then_typed_degrade(released):
    """Every attempt stalls: the ladder reconnects before each retry and, exhausted,
    raises the typed ``arc_runtime_lost`` degrade (reason ``clio_core_rpc_stalled``).

    Sabotage: delete the ``_reconnect_before_retry`` call and ``reconnects`` stays 0;
    delete the final ``raise`` and this ``pytest.raises`` fails."""
    stall = _StallingCall(stall_attempts=99)  # never progresses
    released.append(stall)
    reconnects = {"n": 0}
    exhausted = {"reason": ""}

    def reconnect() -> None:
        reconnects["n"] += 1

    with pytest.raises(ClioCoreRuntimeLostError) as exc:
        call_with_liveness(
            stall,
            op_name="get",
            port=9413,
            reconnect=reconnect,
            policy=_FAST,
            on_exhausted=lambda r: exhausted.__setitem__("reason", r),
            _sleep=_NO_SLEEP,
        )
    payload = format_error_response(exc.value)
    assert payload["error"] == "arc_runtime_lost"
    assert payload["details"]["reason"] == RPC_STALLED_REASON
    assert payload["details"]["attempts"] == 3  # retries=2 -> 3 attempts
    # RECONNECT ran before each of the 2 retries (a zombie socket is never reused).
    assert reconnects["n"] == 2
    assert exhausted["reason"] == RPC_STALLED_REASON  # store quarantines on this


def test_reconnect_reconstructs_the_client_each_retry(released):
    """The reconnect seam is the client-rebuild; count the reconstructions == retries."""
    stall = _StallingCall(stall_attempts=99)
    released.append(stall)
    rebuilt: list[int] = []
    with pytest.raises(ClioCoreRuntimeLostError):
        call_with_liveness(
            stall,
            op_name="scan",
            port=9413,
            reconnect=lambda: rebuilt.append(1),
            policy=_FAST,
            _sleep=_NO_SLEEP,
        )
    assert sum(rebuilt) == _FAST.retries  # one rebuild before every retry


# --------------------------------------------------------------------------- #
# NOT an absolute kill: a call that responds on a later attempt SUCCEEDS
# --------------------------------------------------------------------------- #


def test_slow_call_that_progresses_on_retry_is_not_killed(released):
    """Attempt 1 stalls; after a reconnect, attempt 2 responds -> SUCCESS.

    Proves the guard bounds a STALL, not the total duration: there is no absolute
    wall-clock kill carried across attempts — a peer that starts responding recovers."""
    call = _StallingCall(stall_attempts=1, result="value-after-reconnect")
    released.append(call)
    reconnects = {"n": 0}
    result = call_with_liveness(
        call,
        op_name="get",
        port=9413,
        reconnect=lambda: reconnects.__setitem__("n", reconnects["n"] + 1),
        policy=_FAST,
        _sleep=_NO_SLEEP,
    )
    assert result == "value-after-reconnect"
    assert reconnects["n"] == 1  # exactly one reconnect, before the successful retry


def test_healthy_call_returns_immediately_without_reconnect():
    """A call that completes within the window returns its value; no reconnect, no raise."""
    reconnects = {"n": 0}
    out = call_with_liveness(
        lambda: 42,
        op_name="exists",
        port=9413,
        reconnect=lambda: reconnects.__setitem__("n", 1),
        policy=_FAST,
        _sleep=_NO_SLEEP,
    )
    assert out == 42
    assert reconnects["n"] == 0


def test_real_rpc_error_propagates_and_is_not_a_stall():
    """A call that RAISES completed (it responded) — the error propagates unmodified and
    is NOT retried as a stall (reconnect stays untouched)."""
    reconnects = {"n": 0}

    def boom():
        raise RuntimeError("PutBlob operation failed (rc=13)")

    with pytest.raises(RuntimeError, match="rc=13"):
        call_with_liveness(
            boom,
            op_name="put",
            port=9413,
            reconnect=lambda: reconnects.__setitem__("n", 1),
            policy=_FAST,
            _sleep=_NO_SLEEP,
        )
    assert reconnects["n"] == 0  # a real error is not a stall


# --------------------------------------------------------------------------- #
# store integration: a stalling native op degrades typed + quarantines
# --------------------------------------------------------------------------- #


class _StallingCte:
    """A fake ``clio_cte_core_ext`` whose blocking ``Tag(kind)`` lookup STALLS.

    A read's size and body are GIL-free async RPCs; its one blocking native call is
    resolving an uncached kind's tag id, which therefore runs on the stall watch."""

    def __init__(self, stall: _StallingCall) -> None:
        self._stall = stall

    def Tag(self, kind):  # noqa: N802 - mirrors the native API
        stall = self._stall

        class _Tag:
            def GetTagId(self):  # noqa: N802
                stall()  # blocks on the first invocation
                return 1

        return _Tag()


def _stalling_store(cte, *, reconnect) -> ClioCoreStore:
    store = ClioCoreStore.__new__(ClioCoreStore)
    store._cte = cte
    store._client = object()
    store._tag_ids = TagIds(cte)
    store._config_path = ""
    store._log_level = "error"
    store._gate = LivenessGate(config_path="", probe=lambda _p: True, ttl_s=100.0)
    store._reconnect = reconnect  # type: ignore[method-assign]
    return store


def test_store_get_stall_degrades_typed_and_quarantines(monkeypatch, released):
    """A real ClioCoreStore.get whose native op never returns degrades to the typed
    error and QUARANTINES the gate (so the next op fails fast, not another full ladder).

    Sabotage: remove ``on_exhausted=self._gate.note_rpc_stalled`` from the store wiring
    and the ``quarantined`` assertion fails."""
    # Force the fast policy for the store path (no real config resolution / long waits).
    monkeypatch.setattr("clio_agent.arc.rpc_liveness.resolve_liveness_policy", lambda: _FAST)
    monkeypatch.setattr("clio_agent.arc.rpc_liveness.time.sleep", _NO_SLEEP)
    stall = _StallingCall(stall_attempts=99)
    released.append(stall)
    reconnects = {"n": 0}
    store = _stalling_store(
        _StallingCte(stall), reconnect=lambda: reconnects.__setitem__("n", reconnects["n"] + 1)
    )
    with pytest.raises(ClioCoreRuntimeLostError) as exc:
        store.get("conversations", "sess-x")
    assert exc.value.details["reason"] == RPC_STALLED_REASON
    assert reconnects["n"] == _FAST.retries  # reconnected before each retry
    assert store._gate.quarantined is True  # next op fails fast via _live()


def test_guard_store_op_gate_blocks_dead_socket_before_stall_watch():
    """The decorator runs the cheap socket gate FIRST: a dead probe raises typed BEFORE
    a worker thread is ever spawned (no stall window paid for a plainly-dead daemon)."""

    class _Store:
        def __init__(self):
            self._gate = LivenessGate(config_path="", probe=lambda _p: False, ttl_s=0.0)
            self.reached = False

        def _live(self):
            self._gate.ensure_live(self._reconnect)

        def _reconnect(self):
            raise RuntimeError("daemon down")

        @guard_store_op("get")
        def get(self):
            self.reached = True
            return "should-not-reach"

    store = _Store()
    with pytest.raises(ClioCoreRuntimeLostError):
        store.get()
    assert store.reached is False


# --------------------------------------------------------------------------- #
# config round-trip: file -> env -> default (#985) + doc regeneration
# --------------------------------------------------------------------------- #


def test_policy_defaults(monkeypatch):
    for var in (
        "CLIO_ARC_LIVENESS_STALL_AFTER_S",
        "CLIO_ARC_LIVENESS_RETRIES",
        "CLIO_ARC_LIVENESS_BACKOFF_INITIAL_S",
        "CLIO_ARC_LIVENESS_BACKOFF_MAX_S",
    ):
        monkeypatch.delenv(var, raising=False)
    from clio_agent import conf

    conf.reload()
    policy = resolve_liveness_policy()
    assert (policy.stall_after_s, policy.retries) == (30.0, 3)
    assert (policy.backoff_initial_s, policy.backoff_max_s) == (2.0, 15.0)


def test_env_override_and_bad_value_fallback(monkeypatch):
    from clio_agent import conf

    monkeypatch.setenv("CLIO_ARC_LIVENESS_STALL_AFTER_S", "7.5")
    monkeypatch.setenv("CLIO_ARC_LIVENESS_RETRIES", "5")
    conf.reload()
    policy = resolve_liveness_policy()
    assert policy.stall_after_s == 7.5
    assert policy.retries == 5
    # A non-positive stall window must NOT silently disable the guard — it fails safe.
    monkeypatch.setenv("CLIO_ARC_LIVENESS_STALL_AFTER_S", "-1")
    conf.reload()
    assert resolve_liveness_policy().stall_after_s == 30.0


def test_env_reference_documents_the_knobs():
    """The four knobs are AST-discovered into docs/ENVIRONMENT.md (drift-guarded)."""
    from scripts.gen_env_reference import generate

    markdown, _dotenv = generate()
    for var in (
        "CLIO_ARC_LIVENESS_STALL_AFTER_S",
        "CLIO_ARC_LIVENESS_RETRIES",
        "CLIO_ARC_LIVENESS_BACKOFF_INITIAL_S",
        "CLIO_ARC_LIVENESS_BACKOFF_MAX_S",
    ):
        assert var in markdown


def test_malformed_env_value_falls_back_to_default_with_warning(monkeypatch, caplog):
    """A PARSE-unparseable knob (``"thirty"``) must NOT raise an untyped ValueError on
    the ARC op path: it emits a structured warning and falls back to the safe default,
    so ops proceed. (Adversarial-review finding [2]: the four casts were unguarded.)

    Sabotage: drop the try/except in ``_resolve_guarded`` and ``resolve_liveness_policy``
    raises ValueError here instead of returning the default."""
    from clio_agent import conf

    monkeypatch.setenv("CLIO_ARC_LIVENESS_STALL_AFTER_S", "thirty")
    conf.reload()
    with caplog.at_level(logging.WARNING, logger="clio_agent.arc.rpc_liveness"):
        policy = resolve_liveness_policy()  # must not raise
    assert policy.stall_after_s == 30.0  # safe default, guard still active
    assert any("CLIO_ARC_LIVENESS_STALL_AFTER_S" in r.getMessage() for r in caplog.records), (
        "a malformed knob must emit a structured warning naming it (no silent fallback)"
    )


# --------------------------------------------------------------------------- #
# finding [3]: per-RPC granularity — a progressing multi-blob clear is NOT killed
# --------------------------------------------------------------------------- #


def test_clear_over_many_blobs_each_prompt_succeeds(monkeypatch):
    """Each guarded delete RPC responds well under ``stall_after_s`` but the TOTAL clear
    exceeds it. With per-RPC guarding (not whole-method) the clear SUCCEEDS — a
    legitimately long, progressing op is never misclassified as a stalled peer.

    ``clear`` guards one listing RPC per kind and one ``store_delete_many`` RPC per batch
    of deletes, so the unit under the window is a batch. 130 blobs make three batches;
    each takes 0.4 s against a 1 s window (0.6 s of headroom for a loaded runner) and the
    three take 1.2 s in total, so only the total exceeds the window. (Twelve blobs were a
    single 1.2 s batch, which passed or failed with whatever daemon process the runner
    happened to resolve.)

    The daemon's work is pinned flat, so any RPC still unanswered after a whole window
    is judged stalled whatever runs on the machine.

    Sabotage: re-wrap ``clear`` as ``@guard_store_op`` (one whole-method window) and the
    1.2 s clear stalls attempt-1, retries from the top thrice, and raises here instead."""
    from clio_agent.arc import daemon_progress, storage

    window = LivenessPolicy(stall_after_s=1.0, retries=2, backoff_initial_s=0.0, backoff_max_s=0.0)
    monkeypatch.setattr("clio_agent.arc.rpc_liveness.resolve_liveness_policy", lambda: window)
    monkeypatch.setattr(daemon_progress, "daemon_work", lambda: 0.0)
    # No ``time.sleep`` patch here: ``rpc_liveness.time`` IS the ``time`` module, so patching
    # its ``sleep`` also turned the per-RPC delay below into a no-op -- the test never had a
    # total longer than the window, and its sabotage check could not fail. The ladder's
    # backoff is already 0 in ``window``.

    batches: list[int] = []
    delete_many = storage.store_delete_many

    def slow_delete_many(store, kind, names):
        time.sleep(0.4)  # each batch RPC: 0.4 s (< the 1 s window); 3x in total: > the window
        batches.append(len(names))
        delete_many(store, kind, names)

    monkeypatch.setattr(storage, "store_delete_many", slow_delete_many)

    from clio_agent.arc.storage import ARC_KINDS

    _BLOBS = [f"b{i}" for i in range(1, 131)]

    class _Tag:
        def __init__(self, blobs):
            self._blobs = blobs

        def GetTagId(self):  # noqa: N802 - native API shape
            return 1

        def GetContainedBlobs(self):  # noqa: N802 - native API shape
            return list(self._blobs)

    class _Cte:
        def Tag(self, kind):  # noqa: N802 - native API shape
            # Twelve blobs on the first kind, none elsewhere.
            return _Tag(_BLOBS if kind == ARC_KINDS[0] else [])

    class _Client:
        def __init__(self):
            self.deleted: list[str] = []

        def AsyncDelBlob(self, tag_id, name):  # noqa: N802 - native API shape
            self.deleted.append(name)
            return _ReadyFuture(0)

    client = _Client()
    store = _stalling_store(_Cte(), reconnect=lambda: None)
    store._client = client
    store.clear()  # must NOT raise
    assert batches == [64, 64, 2]  # three guarded RPCs, so only the total exceeds the window
    assert client.deleted == _BLOBS
    assert store._gate.quarantined is False  # no spurious stall/quarantine


# --------------------------------------------------------------------------- #
# finding [4]: the stall-watch worker pool is bounded (the documented leak cap)
# --------------------------------------------------------------------------- #


def test_stall_watch_pool_is_bounded_and_reused():
    """Many healthy guarded ops reuse pooled workers rather than spawning one thread per
    op: the total workers ever created never exceeds the bound (the leak cap)."""
    for _ in range(50):
        assert (
            call_with_liveness(
                lambda: 7,
                op_name="get",
                port=9413,
                reconnect=lambda: None,
                policy=_FAST,
                _sleep=_NO_SLEEP,
            )
            == 7
        )
    assert rpc_liveness._pool_threads_started <= rpc_liveness._STALL_WATCH_MAX_WORKERS


# --------------------------------------------------------------------------- #
# finding [1]: after the first ladder a zombie fails FAST (rate-limited), then a
# healthy daemon un-quarantines via the RPC-level probe
# --------------------------------------------------------------------------- #


class _ZombieCte:
    """A zombie ``clio_cte_core_ext``: the blocking tag lookup HANGS until released;
    after ``heal()`` it answers (a healthy daemon that answers the RPC-level probe)."""

    def __init__(self) -> None:
        self._healthy = threading.Event()
        self._release = threading.Event()

    def heal(self) -> None:
        self._healthy.set()

    def release(self) -> None:
        self._release.set()

    def Tag(self, kind):  # noqa: N802 - native API shape
        outer = self

        class _Tag:
            def GetTagId(self):  # noqa: N802 - native API shape
                if outer._healthy.is_set():
                    return 1  # healthy: the lookup answers immediately
                outer._release.wait(10.0)  # zombie: hang until abandoned + released
                raise RuntimeError("released after abandonment (never observed)")

        return _Tag()

    PoolQuery = type("PoolQuery", (), {"Dynamic": staticmethod(lambda: "dynamic")})

    def client(self) -> Any:
        """The client side: the RPC-level health probe is a GIL-free ``AsyncTagQuery``."""
        outer = self

        class _Future:
            def done(self) -> bool:  # a zombie never answers until released or healed
                return outer._healthy.is_set() or outer._release.is_set()

            def wait(self, _max_sec: float = -1.0) -> int:
                return 0 if outer._healthy.is_set() else 1

        class _NotFound:
            def done(self) -> bool:
                return True

            def wait(self, _max_sec: float = -1.0) -> int:
                return 1  # GetBlobSize's "no such blob"

        class _Client:
            def AsyncTagQuery(self, _regex, _max, _query):  # noqa: N802 - native API shape
                return _Future()

            def AsyncGetBlobSize(self, _tag_id, _name):  # noqa: N802 - native API shape
                return _NotFound()

        return _Client()


def test_zombie_store_second_op_fails_fast_then_probe_recovers(monkeypatch):
    """The blocker end-to-end on a real ``ClioCoreStore``: op A pays ONE ladder and
    quarantines; op B (immediately, same turn) fails fast typed in ~microseconds
    (rate-limited — no second ladder, no event-loop freeze); once the daemon is healthy
    the spaced RPC-level probe un-quarantines and ops resume.

    Sabotage: revert to socket-gated recovery and op B re-runs the full ladder (its
    wall time jumps from ~ms to ~the ladder), turning the fast-fail assertion red."""
    monkeypatch.setattr("clio_agent.arc.rpc_liveness.resolve_liveness_policy", lambda: _FAST)
    monkeypatch.setattr("clio_agent.arc.rpc_liveness.time.sleep", _NO_SLEEP)
    clock = {"t": 1000.0}
    monkeypatch.setattr("clio_agent.arc.clio_core_liveness.time.monotonic", lambda: clock["t"])

    cte = _ZombieCte()
    store = _stalling_store(cte, reconnect=lambda: None)
    store._client = cte.client()
    try:
        # Op A: the zombie hangs -> ladder exhausts -> typed degrade + quarantine.
        with pytest.raises(ClioCoreRuntimeLostError) as exc_a:
            store.get("conversations", "sess-a")
        assert exc_a.value.details["reason"] == RPC_STALLED_REASON
        assert store._gate.quarantined is True

        # Op B (immediately): rate-limited by the armed recovery clock -> fails FAST,
        # no worker thread, no second ladder.
        started = time.perf_counter()
        with pytest.raises(ClioCoreRuntimeLostError) as exc_b:
            store.get("conversations", "sess-b")
        elapsed = time.perf_counter() - started
        assert exc_b.value.details["reason"] == "clio_core_reconnect_backoff"
        assert elapsed < 0.5, f"second op should fail fast, took {elapsed:.3f}s"

        # Daemon recovers; advance past the recovery back-off so the RPC probe runs.
        cte.heal()
        clock["t"] += 31.0
        assert store.get("conversations", "sess-c") is None  # probe answers -> op proceeds
        assert store._gate.quarantined is False
    finally:
        cte.heal()
        cte.release()


def test_an_unlocatable_daemon_degrades_typed_unresolved_not_stalled(released, monkeypatch):
    """No daemon process can be located, so its progress is unknown: the ladder ends
    ``clio_core_daemon_pid_unresolved`` (quarantined, recovers via an RPC probe), never
    a misattributed ``clio_core_rpc_stalled``.

    Sabotage: map every unfinished wait to ``RPC_STALLED_REASON`` -> the reason assert fails.
    """
    from clio_agent.arc import daemon_progress
    from clio_agent.arc.clio_core_liveness import DAEMON_PID_UNRESOLVED_REASON

    def unresolved() -> float:
        raise daemon_progress.DaemonPidUnresolved("no pidfile, no listener")

    monkeypatch.setattr(daemon_progress, "daemon_work", unresolved)
    stall = _StallingCall(stall_attempts=99)
    released.append(stall)
    exhausted = {"reason": ""}
    with pytest.raises(ClioCoreRuntimeLostError) as exc:
        call_with_liveness(
            stall,
            op_name="get",
            port=9413,
            reconnect=lambda: None,
            policy=_FAST,
            on_exhausted=lambda r: exhausted.__setitem__("reason", r),
            _sleep=_NO_SLEEP,
        )
    payload = format_error_response(exc.value)
    assert payload["details"]["reason"] == DAEMON_PID_UNRESOLVED_REASON
    assert payload["details"]["wait"] == "daemon_pid_unresolved"
    assert exhausted["reason"] == DAEMON_PID_UNRESOLVED_REASON
    assert "could not be located" in str(exc.value)


def test_the_rpc_starts_only_after_the_baseline_progress_sample(monkeypatch):
    """The native call is handed to the worker AFTER the daemon-work baseline is read.

    The clio-core binding holds the GIL for a whole blocking RPC: a caller still
    sampling when the worker's call takes the GIL is frozen mid-Python, where CPython
    3.13's ``faulthandler`` cannot walk its stack, so a hang dump loses the caller's
    (the test's) frames. Started after the baseline, the caller is already parked in
    its wait.

    Sabotage: submit the call before ``wait_while_progressing`` samples -> the call runs
    during the (slow, GIL-releasing) first sample and sees no baseline taken.
    """
    from clio_agent.arc import daemon_progress

    samples = {"n": 0}

    def slow_sample() -> float:
        time.sleep(0.2)  # releases the GIL: a call already submitted would run now
        samples["n"] += 1
        return float(samples["n"])

    monkeypatch.setattr(daemon_progress, "daemon_work", slow_sample)
    out = call_with_liveness(
        lambda: samples["n"],
        op_name="get",
        port=9413,
        reconnect=lambda: None,
        policy=_FAST,
        _sleep=_NO_SLEEP,
    )
    assert out == 1  # the call saw the baseline already taken
