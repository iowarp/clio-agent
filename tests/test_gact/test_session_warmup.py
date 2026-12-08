"""A session's MCP tool listings are ready in the background, before its first message.

When a session is created or an Agent Blueprint is activated, CLIO lists the declared
servers it has no listing for, concurrently in the background, and only builds the
environments of servers already listed: a server process starts when a call needs it.
A turn that arrives first waits only for the listings it needs (cached or joined).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact import session_warmup
from clio_agent.gact.app import build_app


@pytest.fixture(autouse=True)
def _isolate_preparation_state() -> Any:
    """A prior failed fake server must not affect another test's ready fleet."""
    from clio_agent.tools import mcp_prepare

    namespaces = ("geo", "ndp", "plot", "web", "user_only")
    for namespace in namespaces:
        mcp_prepare.forget(namespace)
    yield
    for namespace in namespaces:
        mcp_prepare.forget(namespace)


class _Executor:
    def __init__(self, specs: dict[str, Any], listed: tuple[str, ...] = ()) -> None:
        self._clio_namespace_specs = specs
        self.listed = listed  # namespaces whose tools the fleet already offers

    def to_dspy_tools(self) -> list[Any]:
        return [SimpleNamespace(name=f"{ns}_tool") for ns in self.listed]


class _Agent:
    def __init__(self, executor: _Executor, pack: dict[str, Any]) -> None:
        self.executor = executor
        self.pack = pack

    def _active_tool_executor(self) -> _Executor:
        return self.executor

    def _discover_plugin_servers(self, server_set: str = "") -> Any:
        del server_set
        return {"fixture-plugin": self.pack}  # {plugin: {server: declaration}}


def _specs(*names: str, always_load: tuple[str, ...] = ()) -> dict[str, Any]:
    return {n: SimpleNamespace(always_load=n in always_load) for n in names}


def test_declared_servers_start_concurrently_and_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    mounted: list[tuple[str, bool]] = []
    lock = threading.Lock()

    def mount(executor: Any, namespace: str, spec: Any, *, connect: bool = True) -> dict:
        del executor, spec
        time.sleep(0.3)  # a server's start-up
        with lock:
            mounted.append((namespace, connect))
        return {}

    monkeypatch.setattr("clio_agent.gact.mcp_readiness.mount_namespace_for_session", mount)
    specs = _specs("geo", "ndp", "plot", "web", "user_only", always_load=("web",))
    agent = _Agent(_Executor(specs), pack={"geo": {}, "ndp": {}, "plot": {}})

    started = time.monotonic()
    report = session_warmup.warm_session_servers(agent)
    elapsed = time.monotonic() - started

    # The agent's plugin servers and the always-load service; never a service the
    # session did not ask for.
    assert sorted(mounted) == [("geo", True), ("ndp", True), ("plot", True), ("web", True)]
    assert elapsed < 0.9, f"servers started one after another ({elapsed:.2f}s)"
    assert report == {"geo": "ready", "ndp": "ready", "plot": "ready", "web": "ready"}


def test_a_server_that_fails_to_start_is_reported_typed_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mount(executor: Any, namespace: str, spec: Any, *, connect: bool = True) -> dict:
        del executor, spec, connect
        if namespace == "geo":
            raise FileNotFoundError("uvx")
        return {}

    monkeypatch.setattr("clio_agent.gact.mcp_readiness.mount_namespace_for_session", mount)
    agent = _Agent(_Executor(_specs("geo", "ndp")), pack={"geo": {}, "ndp": {}})

    report = session_warmup.warm_session_servers(agent)

    assert report["ndp"] == "ready"
    assert report["geo"] and report["geo"] != "ready"  # the typed discovery reason


def _recorded_starts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    starts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        session_warmup,
        "start_session_warmup",
        lambda app, sid, *, trigger: starts.append((sid, trigger)),
    )
    return starts


def test_creating_a_session_starts_its_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts = _recorded_starts(monkeypatch)
    with TestClient(build_app(sessions_path=tmp_path / "s.json")) as c:
        sid = c.post("/v1/sessions", json={"title": "x"}).json()["id"]
    assert starts == [(sid, "session_created")]


def test_changing_the_session_agent_starts_its_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts = _recorded_starts(monkeypatch)
    with TestClient(build_app(sessions_path=tmp_path / "s.json")) as c:
        sid = c.post("/v1/sessions", json={"title": "x"}).json()["id"]
        changed = c.patch(f"/v1/sessions/{sid}/agent", json={"remove": ["document-runtime"]})
        assert changed.status_code == 200, changed.text
    assert starts == [(sid, "session_created"), (sid, "agent_changed")]


def test_a_listed_server_is_provisioned_but_not_started(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server process starts only when a call needs it; its env may be built ahead."""
    mounted: list[str] = []
    provisioned: list[str] = []

    def mount(executor: Any, namespace: str, spec: Any, *, connect: bool = True) -> dict:
        del executor, spec, connect
        mounted.append(namespace)
        return {}

    monkeypatch.setattr("clio_agent.gact.mcp_readiness.mount_namespace_for_session", mount)
    monkeypatch.setattr(
        "clio_agent.tools.mcp_prepare.provision",
        lambda namespace, spec, **_: provisioned.append(namespace) or "provisioned",
    )
    executor = _Executor(_specs("geo", "ndp"), listed=("geo",))

    report = session_warmup.warm_session_servers(_Agent(executor, pack={"geo": {}, "ndp": {}}))

    assert mounted == ["ndp"], "only the server with no listing starts, to list its tools"
    assert provisioned == ["geo"]
    assert report == {"geo": "listed", "ndp": "ready"}


def test_one_warmup_per_session_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    runs: list[str] = []

    def warm(app: Any, sid: str, trigger: str) -> None:
        del app
        runs.append(trigger)
        release.wait(5)

    monkeypatch.setattr(session_warmup, "session_warmup_enabled", lambda: True)
    monkeypatch.setattr(session_warmup, "_warm_and_release", _wrap(warm))
    app = SimpleNamespace(state=SimpleNamespace(agent=_Agent(_Executor({}), pack={})))
    first = session_warmup.start_session_warmup(app, "s1", trigger="session_created")
    second = session_warmup.start_session_warmup(app, "s1", trigger="conversation_opened")
    other = session_warmup.start_session_warmup(app, "s2", trigger="conversation_opened")
    release.set()
    for thread in (first, other):
        assert isinstance(thread, threading.Thread)
        thread.join(5)

    assert second is None, "a session already warming is not warmed twice"
    assert sorted(runs) == ["conversation_opened", "session_created"]
    third = session_warmup.start_session_warmup(app, "s1", trigger="conversation_opened")
    assert third is not None, "once done, the next opening may warm again"
    assert isinstance(third, threading.Thread)
    third.join(5)


def _wrap(warm: Any) -> Any:
    def run(app: Any, sid: str, trigger: str) -> None:
        try:
            warm(app, sid, trigger)
        finally:
            session_warmup._release(sid)

    return run


def test_a_turn_starts_no_warmup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn builds its request from listings; a server it calls starts at that call."""
    from .conftest import complete_turn

    starts = _recorded_starts(monkeypatch)
    from .test_post_messages import FakeClioAgent

    app = build_app(sessions_path=tmp_path / "s.json", agent=FakeClioAgent())
    with TestClient(app) as c:
        sid = c.post("/v1/sessions", json={"title": "x"}).json()["id"]
        complete_turn(c, sid, "hi")
    # complete_turn polls GET /messages, and each newest-page read opens the
    # conversation (its own trigger); the turn itself adds none.
    assert starts[0] == (sid, "session_created")
    assert {trigger for _, trigger in starts[1:]} <= {"conversation_opened"}


class _LeasingAgent:
    def __init__(self) -> None:
        self.leases: list[str] = []

    def lease_workspace_fleet(self, root: str, *, wait: bool = True) -> Any:
        from contextlib import contextmanager

        @contextmanager
        def lease() -> Any:
            self.leases.append(root)
            try:
                yield
            finally:
                self.leases.remove(root)

        return lease()


def _app_with_session(agent: Any) -> Any:
    session = SimpleNamespace(workspace_id="ws1")
    workspace = SimpleNamespace(root_path="D:/work")
    return SimpleNamespace(
        state=SimpleNamespace(
            agent=agent,
            sessions={"s1": session},
            workspaces={"ws1": workspace},
        )
    )


def test_a_session_waiting_on_its_user_keeps_its_servers_until_the_next_turn() -> None:
    """Field report (2026-09-30): after answering a question the session sat on
    "Setting up session" -- the idle reaper had closed its servers meanwhile."""
    agent = _LeasingAgent()
    app = _app_with_session(agent)

    session_warmup.hold_session_fleet(app, "s1")
    assert agent.leases == ["D:/work"]
    session_warmup.hold_session_fleet(app, "s1")  # a second pause does not stack
    assert agent.leases == ["D:/work"]

    session_warmup.release_session_fleet("s1")
    assert agent.leases == []


def test_a_hold_ends_by_itself_when_nobody_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_warmup, "hold_while_waiting_s", lambda: 0.2)
    agent = _LeasingAgent()
    session_warmup.hold_session_fleet(_app_with_session(agent), "s1")
    assert agent.leases == ["D:/work"]
    deadline = time.monotonic() + 5
    while agent.leases and time.monotonic() < deadline:
        time.sleep(0.05)
    assert agent.leases == []


def test_a_warmup_with_every_server_listed_does_no_discovery() -> None:
    """A repeated warm-up costs nothing once its servers' tools are known: it may
    not re-read plugin servers then."""

    class _NoDiscovery(_Agent):
        def _discover_plugin_servers(self, server_set: str = "") -> Any:
            raise AssertionError("discovery ran although every server was listed")

    # "user_only" is a configured service this session does not use: never listed.
    executor = _Executor(_specs("geo", "ndp", "user_only"), listed=("geo", "ndp"))
    executor._clio_warmed_namespaces = frozenset({"geo", "ndp"})  # type: ignore[attr-defined]

    assert session_warmup.warm_session_servers(_NoDiscovery(executor, pack={})) == {}


def test_a_changed_server_set_still_warms_its_new_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    """A warm default must not suppress a later agent's server-set preparation."""
    from clio_agent.tools.execution import tool_server_set_context

    mounted: list[str] = []

    def mount(executor: Any, namespace: str, spec: Any, *, connect: bool = True) -> dict:
        mounted.append(namespace)
        return {}

    monkeypatch.setattr("clio_agent.gact.mcp_readiness.mount_namespace_for_session", mount)
    executor = _Executor(_specs("web", "science", always_load=("web",)), listed=("web",))
    executor._clio_warmed_namespaces = frozenset({"web"})  # type: ignore[attr-defined]
    with tool_server_set_context("servers-science"):
        report = session_warmup.warm_session_servers(_Agent(executor, pack={"science": {}}))
    assert mounted == ["science"]
    assert report == {"science": "ready", "web": "listed"}


def test_opening_a_conversation_starts_its_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B3: opening a conversation (its newest page) loads its agent's servers; paging
    back through older messages does not."""
    starts = _recorded_starts(monkeypatch)
    with TestClient(build_app(sessions_path=tmp_path / "s.json")) as c:
        sid = c.post("/v1/sessions", json={"title": "x"}).json()["id"]
        assert c.get(f"/v1/sessions/{sid}/messages").status_code == 200
        c.get(f"/v1/sessions/{sid}/messages", params={"before": "msg_unknown"})
    assert starts == [(sid, "session_created"), (sid, "conversation_opened")]


def test_a_warmup_asked_for_before_the_agent_is_ready_runs_when_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opening a conversation right after start is never dropped: it waits for the agent."""
    monkeypatch.setattr(session_warmup, "session_warmup_enabled", lambda: True)
    app = SimpleNamespace(state=SimpleNamespace(agent=None))
    warmed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        session_warmup,
        "start_revision_warmup",
        lambda app, work, *, name, aborted: warmed.append((name, "started")),
    )

    assert session_warmup.start_session_warmup(app, "s1", trigger="conversation_opened") is None
    assert warmed == []

    app.state.agent = _Agent(_Executor({}), pack={})
    session_warmup.start_deferred_warmups(app)
    session_warmup.start_deferred_warmups(app)  # drained once

    assert warmed == [("clio-warmup-s1", "started")]
    session_warmup._release("s1")


def test_opening_a_conversation_does_not_restart_a_failed_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from clio_agent.tools import mcp_prepare

    mounted: list[str] = []

    def mount(executor: Any, namespace: str, spec: Any, *, connect: bool = True) -> dict:
        mounted.append(namespace)
        return {}

    monkeypatch.setattr("clio_agent.gact.mcp_readiness.mount_namespace_for_session", mount)
    mcp_prepare.record(
        "geo", mcp_prepare.FAILED, "provision", reason="mcp_prepare_provision_failed"
    )
    try:
        agent = _Agent(_Executor(_specs("geo", "ndp")), pack={"geo": {}, "ndp": {}})
        report = session_warmup.warm_session_servers(agent, retry_failed=False)
        assert mounted == ["ndp"]
        assert report == {"geo": "mcp_prepare_provision_failed", "ndp": "ready"}

        session_warmup.warm_session_servers(agent)  # a turn (or reconnect) tries again
        assert sorted(mounted) == ["geo", "ndp", "ndp"]
    finally:
        mcp_prepare.forget("geo")
        mcp_prepare.forget("ndp")
