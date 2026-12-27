"""Contract tests for MCP background watch quiesce at the shared shutdown boundary.

During server shutdown, ``host_semantics_boot.stop`` and
``external_task_connections.close_connections`` retire kept-alive shared direct MCP
connections before executors close (so ``cleanup_all_mcp_apps`` keeps its teardown
ordering). Background ``subscriptions/listen`` watches must stop ONLY for the
closing application's own executors and held connections — preserving normal
runtime recovery and independent executors sharing the same event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from mcp.client.subscriptions import SubscriptionLost

from clio_agent.arc.task_types import BackendReference
from clio_agent.gact import external_task_connections, host_semantics_boot
from clio_agent.gact.external_tasks import ExternalConnection, ExternalTasks
from clio_agent.tools.mcp_executor import AsyncMCPToolExecutor


class _FakeDirectClient(Client):
    """Minimal ``fastmcp.Client`` double with controllable connect/disconnect events."""

    def __init__(self, namespace: str, instance_id: int) -> None:
        self.namespace = namespace
        self.instance_id = instance_id
        self._fake_session = SimpleNamespace(namespace=namespace, instance_id=instance_id)
        self._protocol_version = "2026-07-28"
        self.transport = SimpleNamespace()
        self.unconfirmed_adoptions: tuple[Any, ...] = ()
        self._connected = False
        self.closed_event = asyncio.Event()

    @property
    def session(self) -> Any:
        return self._fake_session

    @property
    def protocol_version(self) -> str:
        return self._protocol_version

    @property
    def initialize_result(self) -> Any:
        return None

    @property
    def server_capabilities(self) -> Any:
        return None

    @property
    def instructions(self) -> str | None:
        return None

    def is_connected(self) -> bool:
        return self._connected

    async def close(self) -> None:
        self._connected = False
        self.closed_event.set()

    async def __aenter__(self) -> _FakeDirectClient:
        self._connected = True
        self.closed_event.clear()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()


class _PrimaryClient:
    """Minimal primary gateway client double for ``AsyncMCPToolExecutor.start``."""

    protocol_version = "2026-07-28"

    async def __aenter__(self) -> _PrimaryClient:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def list_tools(self) -> list[Any]:
        return []


async def _fake_pooled(
    owner: ExternalTasks,
    server: str,
    configured: _FakeDirectClient,
    auth_scope: str,
    pool_owner: Any,
    kind: str,
) -> ExternalConnection:
    entered = await configured.__aenter__()
    key = (server, auth_scope, f"fake:{entered.instance_id}")
    host = ExternalConnection(
        backend=BackendReference(
            owner="external_mcp",
            server=server,
            auth_scope=auth_scope,
            session=f"sess-{entered.instance_id}",
            transport="StdioTransport",
        ),
        isolated=True,
        cache_key=key,
    )
    host.client = entered  # type: ignore[assignment]
    host.stack.push_async_exit(entered)
    owner.connections[key] = host
    return host


class _DirectWatchEnv:
    """Shared fake direct-client + ``listen`` harness for watch lifecycle contract tests."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from clio_agent.tools import mcp_listen, mcp_task_routing

        self.clients: dict[tuple[str, int], _FakeDirectClient] = {}
        self.connects: dict[str, int] = {}
        self.listens: dict[str, list[tuple[str, int]]] = {}
        self._waiters: list[tuple[str, int, str | None, asyncio.Event]] = []

        monkeypatch.setattr(
            mcp_task_routing,
            "resolve_namespace_route",
            lambda namespace: mcp_task_routing.NamespaceRouteDecision(
                use_direct=True, reason="test_direct"
            ),
        )
        monkeypatch.setattr(external_task_connections, "_pooled", _fake_pooled)
        monkeypatch.setattr("mcp.client.subscriptions.listen", self._listen)

        orig_watch_resource = mcp_listen.watch_resource

        async def _fast_watch_resource(*args: Any, **kwargs: Any) -> None:
            kwargs["retry_after"] = 0.01
            kwargs["max_retry_after"] = 0.05
            await orig_watch_resource(*args, **kwargs)

        monkeypatch.setattr(mcp_listen, "watch_resource", _fast_watch_resource)

    def make_executor(self, namespace: str) -> AsyncMCPToolExecutor:
        def factory() -> _FakeDirectClient:
            count = self.connects.get(namespace, 0) + 1
            self.connects[namespace] = count
            client = _FakeDirectClient(namespace, count)
            self.clients[(namespace, count)] = client
            return client

        gateway = FastMCP(f"{namespace}-gateway")
        gateway._clio_namespace_direct_factories = {namespace: factory}  # type: ignore[attr-defined]
        return AsyncMCPToolExecutor(
            gateway,
            client_factory=lambda _server: _PrimaryClient(),  # type: ignore[arg-type]
            preloaded_tools={},
            namespace_servers={namespace: object()},
        )

    def waiter(self, namespace: str, count: int, *, kind: str | None = None) -> asyncio.Event:
        event = asyncio.Event()
        self._waiters.append((namespace, count, kind, event))
        self._check_waiters()
        return event

    def _check_waiters(self) -> None:
        for namespace, target, kind, event in self._waiters:
            events = self.listens.get(namespace, ())
            matched = sum(1 for k, _ in events if k == kind) if kind is not None else len(events)
            if matched >= target:
                event.set()

    @contextlib.asynccontextmanager
    async def _listen(
        self,
        session: Any,
        *,
        tools_list_changed: bool = False,
        resource_subscriptions: list[str] | None = None,
    ) -> AsyncIterator[AsyncIterator[Any]]:
        kind = "tools" if tools_list_changed else "resource"
        client = self.clients[(session.namespace, session.instance_id)]
        if not client.is_connected():
            raise RuntimeError("Client is not connected.")
        self.listens.setdefault(session.namespace, []).append((kind, session.instance_id))
        self._check_waiters()

        async def _events() -> AsyncIterator[Any]:
            await client.closed_event.wait()
            raise SubscriptionLost("connection closed")
            yield  # pragma: no cover

        yield _events()


@pytest.mark.asyncio
async def test_shutdown_retires_an_unfinished_direct_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending warmup must release its transport without waiting for the server."""
    from fastmcp.client.transports import StdioTransport

    from clio_agent.tools.shared_direct_connections import ConnectionClosing

    entered, retired = asyncio.Event(), asyncio.Event()

    @contextlib.asynccontextmanager
    async def connecting(**kwargs: Any) -> AsyncIterator[Any]:
        entered.set()
        try:
            await asyncio.Event().wait()
            yield
        finally:
            retired.set()

    transport = StdioTransport(command="unused", args=[])
    monkeypatch.setattr(transport, "connect_session", connecting)
    app = SimpleNamespace(state=SimpleNamespace(task_history=None, task_recovery=None))
    tasks = ExternalTasks(app)
    warmup = asyncio.create_task(
        external_task_connections.hold(tasks, "demo", "scope", object(), Client(transport))
    )
    await asyncio.wait_for(entered.wait(), timeout=2)
    await asyncio.wait_for(external_task_connections.close_connections(tasks), timeout=2)
    with pytest.raises(ConnectionClosing):
        await warmup
    assert retired.is_set()


@pytest.mark.asyncio
async def test_close_connections_quiesces_held_watches_without_respawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retiring shared direct connections at shutdown must not respawn watched servers."""

    env = _DirectWatchEnv(monkeypatch)
    app = SimpleNamespace(state=SimpleNamespace(task_history=None, task_recovery=None))
    tasks = ExternalTasks(app)
    executor = env.make_executor("demo")
    await executor.start()
    try:
        both_started = env.waiter("demo", 2)
        assert (
            await executor.set_resource_subscription("demo", "a2ui://demo/status", subscribed=True)
            is True
        )
        await asyncio.wait_for(both_started.wait(), timeout=2.0)
        assert env.connects["demo"] == 1

        # Shared shutdown lifecycle boundary: close_connections must quiesce held watches
        # BEFORE retiring the shared direct client, so neither watch reconnects/spawns.
        await external_task_connections.close_connections(tasks)
        await asyncio.sleep(0.05)

        assert env.connects["demo"] == 1
        assert not executor._resource_watches
        assert not executor.__dict__.get("_clio_tools_watches")
        # Executor remains open until finalize_desktop_shutdown so cleanup_all_mcp_apps
        # preserves its shutdown ordering.
        assert executor.closed is False

        assert (
            await executor.set_resource_subscription("demo", "a2ui://demo/status", subscribed=True)
            is False
        )
        executor._namespace_succeeded("demo")
        await executor.reset_namespace("demo")
        assert env.connects["demo"] == 1
    finally:
        await executor.aclose()


@pytest.mark.asyncio
async def test_resource_watch_still_recovers_while_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal runtime disconnects still trigger watch_resource reconnect and catch-up."""

    from clio_agent.tools import mcp_resource_updates

    env = _DirectWatchEnv(monkeypatch)
    updates: list[tuple[str, str]] = []
    remove_listener = mcp_resource_updates.add_listener(lambda ns, uri: updates.append((ns, uri)))

    executor = env.make_executor("demo")
    await executor.start()
    try:
        first_started = env.waiter("demo", 1, kind="resource")
        second_started = env.waiter("demo", 2, kind="resource")
        assert (
            await executor.set_resource_subscription("demo", "a2ui://demo/status", subscribed=True)
            is True
        )
        await asyncio.wait_for(first_started.wait(), timeout=2.0)
        assert env.connects["demo"] == 1

        await env.clients[("demo", 1)].close()
        await asyncio.wait_for(second_started.wait(), timeout=2.0)
        assert env.connects["demo"] == 2
        assert ("demo", "a2ui://demo/status") in updates
    finally:
        remove_listener()
        await executor.aclose()


@pytest.mark.asyncio
async def test_same_loop_shutdown_preserves_independent_executor_watches_and_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing one app/ExternalTasks on a loop must not disable an independent same-loop executor."""

    from clio_agent.tools import mcp_resource_updates

    env = _DirectWatchEnv(monkeypatch)
    updates: list[tuple[str, str]] = []
    remove_listener = mcp_resource_updates.add_listener(lambda ns, uri: updates.append((ns, uri)))

    # Independent SDK/client executor on THIS loop (owns its own direct connection).
    peer_executor = env.make_executor("peer")
    await peer_executor.start()

    # Closing app + ExternalTasks sharing the EXACT same event loop.
    class _ShutdownSpy:
        def __init__(self) -> None:
            self.called = False

        def shutdown(self) -> None:
            self.called = True

    resources_spy, tabs_spy = _ShutdownSpy(), _ShutdownSpy()
    owned_executor = env.make_executor("owned")
    await owned_executor.start()
    closing_app = SimpleNamespace(
        state=SimpleNamespace(
            agent=SimpleNamespace(tool_executor=owned_executor, _workspace_tool_executors={}),
            server_resources=resources_spy,
            plugin_tabs=tabs_spy,
            account_grants_task=None,
            plugin_update_follow_task=None,
            task_history=None,
            task_recovery=None,
        )
    )

    try:
        peer_ready = env.waiter("peer", 2)
        peer_recovered = env.waiter("peer", 2, kind="resource")
        assert (
            await peer_executor.set_resource_subscription(
                "peer", "a2ui://peer/state", subscribed=True
            )
            is True
        )
        await asyncio.wait_for(peer_ready.wait(), timeout=2.0)

        tasks = ExternalTasks(closing_app)
        owned_ready = env.waiter("owned", 2)
        assert (
            await owned_executor.set_resource_subscription(
                "owned", "a2ui://owned/state", subscribed=True
            )
            is True
        )
        await asyncio.wait_for(owned_ready.wait(), timeout=2.0)

        # Shut down closing_app and its ExternalTasks on this same event loop.
        await host_semantics_boot.stop(closing_app)
        await external_task_connections.close_connections(tasks)
        await asyncio.sleep(0.05)

        assert resources_spy.called is True
        assert tabs_spy.called is True
        assert env.connects["owned"] == 1
        assert owned_executor._watches_stopped("owned") is True
        assert not owned_executor._resource_watches
        assert not owned_executor.__dict__.get("_clio_tools_watches")

        # Independent same-loop executor keeps active watches AND live reconnect recovery.
        assert peer_executor._watches_stopped("peer") is False
        assert peer_executor._resource_watches
        assert all(not task.done() for task in peer_executor._resource_watches.values())

        await env.clients[("peer", 1)].close()
        await asyncio.wait_for(peer_recovered.wait(), timeout=2.0)
        assert env.connects["peer"] == 2
        assert ("peer", "a2ui://peer/state") in updates
    finally:
        remove_listener()
        await owned_executor.aclose()
        await peer_executor.aclose()
