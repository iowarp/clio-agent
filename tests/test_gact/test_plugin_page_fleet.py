"""Tests for borrowing a live conversation fleet for global plugin pages."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from clio_agent.gact import plugin_page_fleet, plugin_prebuild, session_warmup, view_fleet
from clio_agent.gact.plugin_pages import PAGE_METADATA_KEY, PAGE_WORKSPACE
from clio_agent.tools.fleet_key import fleet_key
from clio_agent.tools.workspace_root import canonical_workspace_root


class _FakeInner:
    def __init__(
        self,
        servers: dict[str, Any],
        clients: dict[str, Any] | None = None,
    ) -> None:
        self._namespace_servers = dict(servers)
        self._namespace_clients = dict(clients or {})
        self._namespace_locks: dict[str, asyncio.Lock] = {}
        self.evicted: list[str] = []

    async def _evict_namespace_client(self, namespace: str) -> None:
        self.evicted.append(namespace)
        self._namespace_clients.pop(namespace, None)


class _FakeExecutor:
    def __init__(
        self,
        servers: dict[str, Any],
        *,
        clients: dict[str, Any] | None = None,
        closed: bool = False,
    ) -> None:
        self._async_executor = _FakeInner(servers, clients=clients)
        self.closed = closed
        self._clio_warmed_namespaces = set(clients or ())


class _FakeAgent:
    def __init__(
        self,
        executors: dict[str, Any],
        leases: dict[str, int] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._executors = dict(executors)
        self._leases = dict(leases or {})

    def _workspace_state(self) -> tuple[threading.Lock, dict[str, Any], dict[str, int]]:
        return self._lock, self._executors, self._leases


def _make_app(
    *,
    ws_default_root: str,
    agent: _FakeAgent,
    sessions: dict[str, Any] | None = None,
    connections: dict[Any, Any] | None = None,
    tabs: Any = None,
) -> Any:
    record = SimpleNamespace(
        id="clio-relay",
        host={"navigation": {"id": "compute", "server": "clio-relay"}},
    )
    plugin_svc = SimpleNamespace(store=SimpleNamespace(records=lambda: [record]))
    workspaces = {PAGE_WORKSPACE: SimpleNamespace(root_path=ws_default_root)}
    external_tasks = SimpleNamespace(
        connections=dict(connections or {}),
        _pool_opening={},
        _closing=False,
    )
    state = SimpleNamespace(
        agent=agent,
        plugin_service=plugin_svc,
        workspaces=workspaces,
        sessions=dict(sessions or {}),
        external_tasks=external_tasks,
        plugin_tabs=tabs,
    )
    return SimpleNamespace(state=state)


def test_borrowed_executor_isolates_conversations_and_prefers_connected(tmp_path: Any) -> None:
    ws_default = canonical_workspace_root(str(tmp_path / "default"))
    wing = canonical_workspace_root(str(tmp_path / "wing"))
    copper = canonical_workspace_root(str(tmp_path / "copper"))

    default_proxy = object()
    wing_proxy = object()
    copper_proxy = object()
    variant_proxy = object()

    default_exec = _FakeExecutor({"clio-relay": default_proxy}, clients={"clio-relay": object()})
    wing_exec = _FakeExecutor({"clio-relay": wing_proxy})
    copper_exec = _FakeExecutor({"clio-relay": copper_proxy}, clients={"clio-relay": object()})
    variant_exec = _FakeExecutor({"clio-relay": variant_proxy}, clients={"clio-relay": object()})

    agent = _FakeAgent(
        {
            fleet_key(ws_default, ""): default_exec,
            fleet_key(wing, ""): wing_exec,
            fleet_key(copper, ""): copper_exec,
            fleet_key(wing, "custom"): variant_exec,
        }
    )
    page_sess = SimpleNamespace(
        id="sess_page",
        workspace_id=PAGE_WORKSPACE,
        metadata={PAGE_METADATA_KEY: {"plugin": "clio-relay", "page": "compute"}},
    )
    conv_sess = SimpleNamespace(id="sess_wing", workspace_id="ws_wing", metadata={})
    app = _make_app(
        ws_default_root=ws_default,
        agent=agent,
        sessions={"sess_page": page_sess, "sess_wing": conv_sess},
    )

    # Conversations never borrow another workspace's fleet.
    assert plugin_page_fleet.borrowed_executor(app, "sess_wing", agent) is None
    # Page borrows the connected plain non-page fleet (copper), ignoring ws_default and variant.
    assert plugin_page_fleet.borrowed_executor(app, "sess_page", agent) is copper_exec

    # When copper closes, page falls back to wing (unconnected plain non-page fleet).
    copper_exec.closed = True
    assert plugin_page_fleet.borrowed_executor(app, "sess_page", agent) is wing_exec

    # When no non-page fleet remains, page returns None to use its own ws_default fleet.
    wing_exec.closed = True
    assert plugin_page_fleet.borrowed_executor(app, "sess_page", agent) is None


@pytest.mark.asyncio
async def test_handover_retires_idle_ws_default_and_rebinds_page(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_default = canonical_workspace_root(str(tmp_path / "default"))
    wing = canonical_workspace_root(str(tmp_path / "wing"))

    default_proxy = object()
    wing_proxy = object()
    default_exec = _FakeExecutor({"clio-relay": default_proxy}, clients={"clio-relay": object()})
    wing_exec = _FakeExecutor({"clio-relay": wing_proxy}, clients={"clio-relay": object()})
    agent = _FakeAgent({fleet_key(ws_default, ""): default_exec, fleet_key(wing, ""): wing_exec})

    default_host = SimpleNamespace(
        pool=("clio-relay", "anon", f"in-process:{id(default_proxy):x}"),
        broken=False,
        superseded=False,
        calls={},
        leases={},
        settling=[],
        rpcs={},
    )
    page_sess = SimpleNamespace(
        id="sess_page",
        workspace_id=PAGE_WORKSPACE,
        metadata={PAGE_METADATA_KEY: {"plugin": "clio-relay", "page": "compute"}},
    )
    rebound: list[tuple[str, str, str]] = []
    tabs = SimpleNamespace(
        watching_proxy=lambda key, proxy: key == ("sess_page", "clio-relay", "compute")
        and proxy is default_proxy,
        rebind=AsyncMock(side_effect=lambda key: rebound.append(key)),
    )
    app = _make_app(
        ws_default_root=ws_default,
        agent=agent,
        sessions={"sess_page": page_sess},
        connections={"k1": default_host},
        tabs=tabs,
    )

    released: list[str] = []
    retired: list[tuple[set[str], str, str]] = []
    monkeypatch.setattr(session_warmup, "release_session_fleet", lambda sid: released.append(sid))
    monkeypatch.setattr(session_warmup, "held_sessions", lambda: ("sess_page",))
    monkeypatch.setattr(view_fleet, "held_views", lambda: ())

    async def fake_retire_owned(tasks: Any, owners: set[str], root: str, reason: str) -> int:
        del tasks
        retired.append((set(owners), root, reason))
        return 1

    monkeypatch.setattr("clio_agent.gact.external_task_connections.retire_owned", fake_retire_owned)

    handed_over = await plugin_page_fleet.handover_prestarted_server(app, "clio-relay")

    assert handed_over is True
    assert released == ["sess_page"]
    assert rebound == [("sess_page", "clio-relay", "compute")]
    assert default_exec._async_executor.evicted == ["clio-relay"]
    assert "clio-relay" not in default_exec._clio_warmed_namespaces
    assert retired == [({f"in-process:{id(default_proxy):x}"}, ws_default, "page_server_borrowed")]


@pytest.mark.asyncio
async def test_handover_skips_when_ws_default_has_conversation_or_busy_host(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_default = canonical_workspace_root(str(tmp_path / "default"))
    wing = canonical_workspace_root(str(tmp_path / "wing"))
    default_proxy = object()
    wing_proxy = object()
    default_exec = _FakeExecutor({"clio-relay": default_proxy}, clients={"clio-relay": object()})
    wing_exec = _FakeExecutor({"clio-relay": wing_proxy}, clients={"clio-relay": object()})
    agent = _FakeAgent({fleet_key(ws_default, ""): default_exec, fleet_key(wing, ""): wing_exec})

    conv_in_default = SimpleNamespace(id="sess_conv", workspace_id=PAGE_WORKSPACE, metadata={})
    busy_host = SimpleNamespace(
        pool=("clio-relay", "anon", f"in-process:{id(default_proxy):x}"),
        broken=False,
        superseded=False,
        calls={"t1": object()},
        leases={},
        settling=[],
        rpcs={},
    )
    app = _make_app(
        ws_default_root=ws_default,
        agent=agent,
        sessions={"sess_conv": conv_in_default},
        connections={"k1": busy_host},
    )

    # Case 1: non-page conversation is viewing ws_default -> keep ws_default's relay.
    monkeypatch.setattr(view_fleet, "held_views", lambda: ("sess_conv",))
    monkeypatch.setattr(session_warmup, "held_sessions", lambda: ())
    assert await plugin_page_fleet.handover_prestarted_server(app, "clio-relay") is False
    assert default_exec._async_executor.evicted == []

    # Case 2: no conversation in ws_default, but ws_default's relay has an active call -> defer.
    monkeypatch.setattr(view_fleet, "held_views", lambda: ())
    assert await plugin_page_fleet.handover_prestarted_server(app, "clio-relay") is False
    assert default_exec._async_executor.evicted == []


def test_should_rebind_on_drop_respects_viewers_and_live_fleets(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_default = canonical_workspace_root(str(tmp_path / "default"))
    copper = canonical_workspace_root(str(tmp_path / "copper"))
    copper_exec = _FakeExecutor({"clio-relay": object()})
    agent = _FakeAgent({fleet_key(copper, ""): copper_exec})
    page_sess = SimpleNamespace(
        id="sess_page",
        workspace_id=PAGE_WORKSPACE,
        metadata={PAGE_METADATA_KEY: {"plugin": "clio-relay", "page": "compute"}},
    )
    app = _make_app(
        ws_default_root=ws_default,
        agent=agent,
        sessions={"sess_page": page_sess},
    )

    monkeypatch.setattr(view_fleet, "held_views", lambda: ())
    # Another live fleet exists -> rebind even when page is not actively viewed.
    assert (
        plugin_page_fleet.should_rebind_on_drop(app, "sess_page", "clio-relay", "compute") is True
    )

    # No live fleet and nobody viewing -> do not wake ws_default.
    copper_exec.closed = True
    assert (
        plugin_page_fleet.should_rebind_on_drop(app, "sess_page", "clio-relay", "compute") is False
    )

    # Actively viewed -> rebind so it falls back to ws_default.
    monkeypatch.setattr(view_fleet, "held_views", lambda: ("sess_page",))
    assert (
        plugin_page_fleet.should_rebind_on_drop(app, "sess_page", "clio-relay", "compute") is True
    )


def test_prestart_skips_when_live_conversation_fleet_exists(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_default = canonical_workspace_root(str(tmp_path / "default"))
    wing = canonical_workspace_root(str(tmp_path / "wing"))
    agent = _FakeAgent({fleet_key(wing, ""): _FakeExecutor({"clio-relay": object()})})
    app = _make_app(ws_default_root=ws_default, agent=agent)
    loop = asyncio.new_event_loop()
    try:
        app.state.mcp_app_loop = loop
        record = SimpleNamespace(
            id="clio-relay",
            host={"navigation": {"id": "compute", "server": "clio-relay"}},
        )
        monkeypatch.setattr(plugin_prebuild, "prestart_s", lambda: 1800.0)
        assert plugin_prebuild.prestart(app, record) is None
    finally:
        loop.close()
