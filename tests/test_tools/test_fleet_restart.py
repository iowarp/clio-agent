"""Drain-aware fleet restart (#1033): the primitive that makes ``grant_applied_live`` true.

A workspace-shared fleet child is spawned once and keeps its compile-time write territory, so
a mid-session write-root grant would never reach it until it respawned. ``request_restart``
closes+evicts an IDLE fleet now (lazy rebuild picks up the widened territory) and DEFERS a
busy/leased one to the reaper's idle pass — it must NEVER tear down a fleet with a call in
flight. It also wires the previously-unused ``close_child_channel`` seam so per-child net
listeners stop leaking on every teardown (reap OR restart).
"""

from __future__ import annotations

import threading

from clio_agent.tools.reaper import (
    RESTART_DEFERRED_BUSY,
    RESTART_NO_RESIDENT,
    RESTART_RESTARTED_LIVE,
    WorkspaceExecutorReaper,
)
from clio_agent.tools.workspace_root import canonical_workspace_root


class FakeExecutor:
    def __init__(self, idle_s: float = 0.0, busy: bool = False) -> None:
        self._idle_s = idle_s
        self.busy = busy
        self.closed = False
        self.close_calls = 0

    def idle_for(self) -> float:
        return self._idle_s

    def close(self) -> None:
        self.close_calls += 1
        self.closed = True


class ProbeExplodingExecutor:
    """busy probe raises — the restart must fail SAFE (defer, never close)."""

    def __init__(self) -> None:
        self.closed = False

    @property
    def busy(self) -> bool:
        raise RuntimeError("probe blew up")

    def idle_for(self) -> float:
        raise RuntimeError("probe blew up")

    def close(self) -> None:
        self.closed = True


def _reaper(registry, *, leases=None, closer=None, ttl=10_000.0, cap=100):
    closed_roots: list[str] = []

    def _default_closer(root: str, _executor: object) -> int:
        closed_roots.append(root)
        return 1

    reaper = WorkspaceExecutorReaper(
        registry,
        threading.Lock(),
        leases=leases if leases is not None else {},
        ttl_s=ttl,
        max_resident=cap,
        tick_s=3600,  # never ticks on its own
        channel_closer=closer or _default_closer,
    )
    reaper._closed_roots = closed_roots  # type: ignore[attr-defined] — test observation
    return reaper


# --------------------------------------------------------------------------- #
# request_restart: idle → live, busy/leased → deferred, empty → no resident
# --------------------------------------------------------------------------- #


def test_request_restart_idle_closes_evicts_and_closes_channels() -> None:
    executor = FakeExecutor(idle_s=5)
    registry = {"/ws/r": executor}
    reaper = _reaper(registry)

    assert reaper.request_restart("/ws/r") == RESTART_RESTARTED_LIVE
    assert executor.closed and executor.close_calls == 1
    assert "/ws/r" not in registry, "idle fleet must be evicted so the next spawn rebuilds it"
    assert reaper._closed_roots == ["/ws/r"], "per-child net channels must be closed on restart"


def test_request_restart_busy_defers_and_never_closes() -> None:
    busy = FakeExecutor(idle_s=10_000, busy=True)
    registry = {"/ws/b": busy}
    reaper = _reaper(registry)

    assert reaper.request_restart("/ws/b") == RESTART_DEFERRED_BUSY
    assert not busy.closed, "a busy executor must NEVER be closed mid-call"
    assert "/ws/b" in registry
    assert "/ws/b" in reaper._pending_restarts
    assert reaper._closed_roots == [], "no channel close while the fleet is still live"


def test_request_restart_leased_defers() -> None:
    leased = FakeExecutor(idle_s=10_000)
    registry = {"/ws/turn": leased}
    reaper = _reaper(registry, leases={"/ws/turn": 1})

    assert reaper.request_restart("/ws/turn") == RESTART_DEFERRED_BUSY
    assert not leased.closed
    assert "/ws/turn" in reaper._pending_restarts


def test_request_restart_no_resident_child() -> None:
    reaper = _reaper({})
    assert reaper.request_restart("/ws/missing") == RESTART_NO_RESIDENT
    assert reaper._pending_restarts == set()


def test_request_restart_probe_failure_fails_safe_deferred() -> None:
    broken = ProbeExplodingExecutor()
    registry = {"/ws/x": broken}
    reaper = _reaper(registry)

    assert reaper.request_restart("/ws/x") == RESTART_DEFERRED_BUSY
    assert not broken.closed, "an unjudgeable executor is deferred, never closed"
    assert "/ws/x" in reaper._pending_restarts


# --------------------------------------------------------------------------- #
# drain: a deferred restart fires on the reaper's next idle pass
# --------------------------------------------------------------------------- #


def test_deferred_restart_drains_on_idle_pass() -> None:
    executor = FakeExecutor(idle_s=5, busy=True)
    registry = {"/ws/d": executor}
    reaper = _reaper(registry, ttl=10_000.0)  # ttl high: only the restart pass can close it

    assert reaper.request_restart("/ws/d") == RESTART_DEFERRED_BUSY
    # Still busy: the drain pass must NOT close it.
    assert reaper.reap_once() == []
    assert not executor.closed and "/ws/d" in registry

    # Call finished → idle. The drain closes it (reason grant_restart), NOT idle_ttl
    # (ttl is far higher than idle), and closes its channels.
    executor.busy = False
    assert reaper.reap_once() == ["/ws/d"]
    assert executor.closed and "/ws/d" not in registry
    assert "/ws/d" not in reaper._pending_restarts
    assert reaper._closed_roots == ["/ws/d"]


def test_pending_restart_dropped_when_no_longer_resident() -> None:
    executor = FakeExecutor(idle_s=10_000, busy=True)
    registry = {"/ws/g": executor}
    reaper = _reaper(registry)
    assert reaper.request_restart("/ws/g") == RESTART_DEFERRED_BUSY

    # Something else evicted it (e.g. an LRU reap on another path); the pending flag
    # must clear on the next pass rather than trying to close a ghost.
    registry.pop("/ws/g")
    assert reaper.reap_once() == []
    assert reaper._pending_restarts == set()
    assert reaper._closed_roots == []


# --------------------------------------------------------------------------- #
# the leak fix: a plain idle reap ALSO closes the fleet's net channels
# --------------------------------------------------------------------------- #


def test_idle_reap_closes_net_channels() -> None:
    stale = FakeExecutor(idle_s=500)
    registry = {"/ws/s": stale}
    reaper = _reaper(registry, ttl=100.0)

    assert reaper.reap_once() == ["/ws/s"]
    assert stale.closed
    assert reaper._closed_roots == ["/ws/s"], "reaped fleet's per-child channels must be closed"


def test_channel_closer_error_never_aborts_teardown() -> None:
    def _boom(root: str, _executor: object) -> int:
        raise RuntimeError("channel close blew up")

    stale = FakeExecutor(idle_s=500)
    registry = {"/ws/s": stale}
    reaper = _reaper(registry, ttl=100.0, closer=_boom)

    # The executor still closes + evicts; the channel-close error is typed, not fatal.
    assert reaper.reap_once() == ["/ws/s"]
    assert stale.closed and registry == {}


def test_reap_close_error_still_closes_net_channels() -> None:
    """#1033 leak-fix (error path): if executor.close() raises, the fleet is still popped, so its
    per-child net channels MUST still close — else they leak toward _MAX_CHILD_CHANNELS while the
    next lazy rebuild orphans their ids. Symmetric with request_restart's close-error handling."""

    class CloseExplodingExecutor(FakeExecutor):
        def close(self) -> None:  # already popped from the registry; close raises
            self.close_calls += 1
            raise RuntimeError("close blew up")

    stale = CloseExplodingExecutor(idle_s=500)
    registry = {"/ws/s": stale}
    reaper = _reaper(registry, ttl=100.0)

    # close() raised → the root is not counted as cleanly reaped, but it IS evicted and its
    # per-child channels are closed anyway (the leak fix must cover the error path too).
    assert reaper.reap_once() == []
    assert stale.close_calls == 1 and registry == {}
    assert reaper._closed_roots == ["/ws/s"], (
        "channels must close even when executor.close() raises"
    )


# --------------------------------------------------------------------------- #
# ClioAgent.request_fleet_restart delegation → the next executor rebuilds live
# --------------------------------------------------------------------------- #


def test_agent_request_fleet_restart_evicts_then_rebuilds(monkeypatch) -> None:
    from clio_agent.tools.execution import tool_workspace_context
    from tests.test_gact.test_workspace_tool_executor import (
        _bare_agent,  # type: ignore[attr-defined]
    )

    agent = _bare_agent()
    lock, executors, leases = agent._workspace_state()
    agent._workspace_reaper = WorkspaceExecutorReaper(
        executors, lock, leases=leases, tick_s=3600, channel_closer=lambda _key, _executor: 0
    )

    built: list[str] = []

    class RebuiltExecutor:
        def __init__(self, gateway) -> None:
            self.gateway = gateway
            self.closed = False
            self.busy = False

        def idle_for(self) -> float:
            return 0.0

        def close(self) -> None:
            self.closed = True

    def fake_build(*, cwd=None, set_catalog=False, server_set=""):
        built.append(cwd)
        return f"gateway:{cwd}"

    monkeypatch.setattr(agent, "_build_tool_gateway", fake_build)
    monkeypatch.setattr(
        "clio_agent.tools.workspace_fleet.create_sync_tool_executor",
        lambda gw, **k: RebuiltExecutor(gw),
    )
    monkeypatch.setattr("clio_agent.tools.workspace_fleet.namespace_proxies", lambda gw: {})

    with tool_workspace_context("/ws/r"):
        first = agent._active_tool_executor()  # builds + caches the fleet
        assert agent.request_fleet_restart("/ws/r") == RESTART_RESTARTED_LIVE
        assert first.closed, "the idle fleet was closed by the restart"
        second = agent._active_tool_executor()  # rebuilds with the widened territory

    assert second is not first, "a restarted fleet must be rebuilt, not handed out closed"
    # ``request_fleet_restart`` and the resolve share ONE key rule, which is the
    # only reason an exact-string registry lookup finds the turn-bound fleet.
    restart_root = canonical_workspace_root("/ws/r")
    assert built == [restart_root, restart_root], (
        "the rebuild re-invokes the gateway builder (new roots)"
    )


def test_agent_request_fleet_restart_without_reaper_is_typed_no_resident() -> None:
    from tests.test_gact.test_workspace_tool_executor import (
        _bare_agent,  # type: ignore[attr-defined]
    )

    agent = _bare_agent()  # a bare stub has no reaper — a typed skip, never a silent success
    assert agent.request_fleet_restart("/ws/x") == RESTART_NO_RESIDENT
    assert agent.request_fleet_restart("") == RESTART_NO_RESIDENT


# --------------------------------------------------------------------------- #
# defer_restart_if_active (#1244): a catalog invalidation never closes a fleet
# under a live turn - busy/leased defers to the idle pass, idle closes inline.
# --------------------------------------------------------------------------- #


def test_defer_restart_if_active_busy_fleet_defers() -> None:
    executor = FakeExecutor(busy=True)
    reaper = _reaper({"/ws/r": executor})

    assert reaper.defer_restart_if_active("/ws/r", executor, {}) is True
    assert "/ws/r" in reaper._pending_restarts
    assert executor.closed is False, "a busy fleet must NEVER be closed by the caller"


def test_defer_restart_if_active_leased_fleet_defers() -> None:
    executor = FakeExecutor(busy=False)
    reaper = _reaper({"/ws/r": executor})

    assert reaper.defer_restart_if_active("/ws/r", executor, {"/ws/r": 1}) is True
    assert "/ws/r" in reaper._pending_restarts


def test_defer_restart_if_active_idle_unleased_allows_inline_close() -> None:
    executor = FakeExecutor(busy=False)
    reaper = _reaper({"/ws/r": executor})

    assert reaper.defer_restart_if_active("/ws/r", executor, {}) is False
    assert "/ws/r" not in reaper._pending_restarts


def test_defer_restart_if_active_probe_error_fails_safe() -> None:
    executor = ProbeExplodingExecutor()
    reaper = _reaper({"/ws/r": executor})

    assert reaper.defer_restart_if_active("/ws/r", executor, {}) is True, (
        "an unprovable-idle fleet must defer, never be closed inline"
    )


def test_request_restart_restarts_a_fleet_held_only_for_residency() -> None:
    executor = FakeExecutor(idle_s=5)
    registry = {"/ws/r": executor}
    reaper = _reaper(registry, leases={"/ws/r": 1})
    reaper.residency["/ws/r"] = 1

    assert reaper.request_restart("/ws/r") == RESTART_RESTARTED_LIVE
    assert executor.closed and "/ws/r" not in registry


def test_request_restart_defers_a_turn_lease_beside_residency() -> None:
    executor = FakeExecutor(idle_s=5)
    registry = {"/ws/r": executor}
    reaper = _reaper(registry, leases={"/ws/r": 2})
    reaper.residency["/ws/r"] = 1

    assert reaper.request_restart("/ws/r") == RESTART_DEFERRED_BUSY
    assert not executor.closed


def test_residency_hold_still_prevents_reaping() -> None:
    executor = FakeExecutor(idle_s=50_000)
    registry = {"/ws/r": executor}
    reaper = _reaper(registry, leases={"/ws/r": 1}, ttl=1.0)
    reaper.residency["/ws/r"] = 1

    reaper.reap_once()
    assert not executor.closed and "/ws/r" in registry


def test_defer_restart_if_active_closes_inline_under_residency_only() -> None:
    executor = FakeExecutor(busy=False)
    leases = {"/ws/r": 1}
    reaper = _reaper({"/ws/r": executor}, leases=leases)
    reaper.residency["/ws/r"] = 1

    assert reaper.defer_restart_if_active("/ws/r", executor, leases) is False
    assert "/ws/r" not in reaper._pending_restarts


def test_defer_restart_if_active_defers_a_turn_lease_beside_residency() -> None:
    executor = FakeExecutor(busy=False)
    leases = {"/ws/r": 2}
    reaper = _reaper({"/ws/r": executor}, leases=leases)
    reaper.residency["/ws/r"] = 1

    assert reaper.defer_restart_if_active("/ws/r", executor, leases) is True
    assert "/ws/r" in reaper._pending_restarts


def test_deferred_restart_drains_while_only_residency_holds() -> None:
    executor = FakeExecutor(idle_s=5)
    registry = {"/ws/r": executor}
    leases = {"/ws/r": 2}
    reaper = _reaper(registry, leases=leases)
    reaper.residency["/ws/r"] = 1
    assert reaper.defer_restart_if_active("/ws/r", executor, leases) is True

    leases["/ws/r"] = 1  # the turn ended; the conversation is still on screen
    assert reaper.reap_once() == ["/ws/r"]
    assert executor.closed and "/ws/r" not in registry


# --------------------------------------------------------------------------- #
# accepted tasks carry across a restart; a call waiting on its reply does not
# --------------------------------------------------------------------------- #


class HeldExecutor(FakeExecutor):
    """A fleet whose one proxy a holder reports as held (tasks or calls)."""

    def __init__(self, idle_s: float = 5.0) -> None:
        super().__init__(idle_s=idle_s)
        self._namespace_servers = {"relay": object()}


def _held_by(kind: str):
    from clio_agent.tools import fleet_close_listeners

    return fleet_close_listeners.hold(lambda _proxies: kind)


def test_request_restart_restarts_a_fleet_held_only_by_accepted_tasks() -> None:
    executor = HeldExecutor()
    registry = {"/ws/job": executor}
    reaper = _reaper(registry)
    release = _held_by("tasks")
    try:
        assert reaper.request_restart("/ws/job") == RESTART_RESTARTED_LIVE
    finally:
        release()
    assert executor.closed and "/ws/job" not in registry


def test_request_restart_defers_a_call_waiting_on_its_reply() -> None:
    executor = HeldExecutor()
    registry = {"/ws/call": executor}
    reaper = _reaper(registry)
    release = _held_by("calls")
    try:
        assert reaper.request_restart("/ws/call") == RESTART_DEFERRED_BUSY
    finally:
        release()
    assert not executor.closed and "/ws/call" in reaper._pending_restarts


def test_deferred_restart_drains_while_only_accepted_tasks_hold() -> None:
    executor = HeldExecutor()
    executor.busy = True
    registry = {"/ws/serve": executor}
    reaper = _reaper(registry)
    release = _held_by("tasks")
    try:
        assert reaper.request_restart("/ws/serve") == RESTART_DEFERRED_BUSY
        executor.busy = False  # the turn ended; the relay serve task still runs
        assert reaper.reap_once() == ["/ws/serve"]
    finally:
        release()
    assert executor.closed and "/ws/serve" not in reaper._pending_restarts


def test_accepted_tasks_still_keep_a_fleet_from_the_idle_reap() -> None:
    executor = HeldExecutor(idle_s=10_000)
    registry = {"/ws/keep": executor}
    reaper = _reaper(registry, ttl=10.0)
    release = _held_by("tasks")
    try:
        assert reaper.reap_once() == []
    finally:
        release()
    assert not executor.closed and "/ws/keep" in registry


def test_an_open_live_view_holds_its_fleet_against_reap_and_restart() -> None:
    """FX-D12: a view's live service does not carry across a close, so it waits."""
    from clio_agent.tools import fleet_close_listeners

    executor = HeldExecutor(idle_s=10_000)
    registry = {"/ws/view": executor}
    reaper = _reaper(registry, ttl=10.0)
    views = ["paraview view a1 (conversation sess_a)"]
    release = fleet_close_listeners.hold_views(lambda fleet: views if fleet is executor else [])
    try:
        assert reaper.reap_once() == []
        assert reaper.request_restart("/ws/view") == RESTART_DEFERRED_BUSY
        assert reaper.reap_once() == [] and not executor.closed
        views.clear()  # the person closed the view
        assert reaper.reap_once() == ["/ws/view"]
    finally:
        release()
    assert executor.closed and "/ws/view" not in reaper._pending_restarts


def test_a_failing_view_probe_keeps_the_fleet() -> None:
    from clio_agent.tools import fleet_close_listeners

    def probe(_fleet: object) -> list[str]:
        raise TimeoutError("mcp_app_registry_busy")

    executor = HeldExecutor(idle_s=10_000)
    registry = {"/ws/busy": executor}
    reaper = _reaper(registry, ttl=10.0)
    release = fleet_close_listeners.hold_views(probe)
    try:
        assert reaper.reap_once() == []
        assert reaper.request_restart("/ws/busy") == RESTART_DEFERRED_BUSY
    finally:
        release()
    assert not executor.closed
