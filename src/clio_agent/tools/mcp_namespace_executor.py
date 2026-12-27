"""Namespace preparation behavior shared by async and synchronous MCP executors."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Any

from clio_agent.plugins.server_limits import narrow, narrow_prefixed
from clio_agent.runtime import trace
from clio_agent.tools.mcp_task_routing import (
    MCP_PLAIN_SERVER_ON_PROXY,
    record_route_healed,
    resolve_namespace_route,
)
from clio_agent.tools.server_exit import MCP_STDIO_SERVER_EXITED, server_exited

#: The longest a configuration change waits for a replaced server to stop. It runs
#: under the fleet's build lock, so an unbounded wait would hold every later turn in
#: that workspace until a restart; past it the stop goes on in the background.
NAMESPACE_RETIRE_WAIT_SECONDS = 20.0

MCP_NAMESPACE_RETIRE_TIMED_OUT = "mcp_namespace_retire_timed_out"
MCP_NAMESPACE_CLIENT_DISCONNECTED = "mcp_namespace_client_disconnected"


def _client_disconnected(client: Any) -> bool:
    """Whether a cached namespace client has already been closed/disconnected."""
    is_connected = getattr(client, "is_connected", None)
    return callable(is_connected) and not is_connected()


def _retire_timed_out(namespace: str, step: str, reason: str) -> None:
    trace.event(
        "TOOLS",
        "%s namespace=%s step=%s reason=%s waited_s=%.0f",
        MCP_NAMESPACE_RETIRE_TIMED_OUT,
        namespace,
        step,
        reason or "-",
        NAMESPACE_RETIRE_WAIT_SECONDS,
    )


def _report_connect_stall(namespace: str, waited_s: float, roots: tuple[int, ...]) -> None:
    """Show a silent start on the namespace's preparation row; the wait goes on."""
    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    row = mcp_prepare.preparation_state(namespace)
    if row is None or row.get("state") != mcp_prepare.PREPARING:
        return
    pids = ", ".join(str(pid) for pid in roots)
    mcp_prepare.record(
        namespace,
        mcp_prepare.PREPARING,
        str(row.get("phase", "")),
        detail=(
            f"No answer and no measured work for {waited_s:.0f}s. Still waiting on the "
            f"same server process (pid {pids}); stop the turn to give up."
        ),
    )
    trace.event("TOOLS", "mcp_server_stalled namespace=%s waited_s=%.0f", namespace, waited_s)


class AsyncNamespacePreparationMixin:
    """Add live namespace merging and persistent connection preparation."""

    _client: Any
    _closed: bool
    _mcp_tools: dict[str, Any]
    _namespace_clients: dict[str, Any]
    _namespace_ctxs: dict[str, Any]
    _namespace_direct_routes: dict[str, bool]
    _namespace_heal_attempted: set[str]
    _namespace_locks: dict[str, Any]
    _namespace_servers: Mapping[str, Any]
    _connected_namespaces: set[str]
    _resource_watches: dict[tuple[str, str], asyncio.Task[None]]

    def _watches_stopped(self, namespace: str | None = None) -> bool:
        """Whether background MCP watches are disabled (closed or quiesced for shutdown)."""
        if self._closed or getattr(self, "_watches_quiesced", False):
            return True
        if namespace is None:
            return False
        quiesced = getattr(self, "_quiesced_watch_namespaces", None)
        return bool(quiesced and namespace in quiesced)

    async def quiesce_watches(self, namespace: str | None = None) -> None:
        """Cancel and disable background watches without closing transports.

        When ``namespace`` is given, only that namespace's watches are stopped and
        quiesced (used when an owning ``ExternalTasks`` retires one held connection).
        When ``namespace`` is ``None``, every watch on this executor is stopped (used
        when the owning app shuts down this executor's fleet).
        """
        wanted = self._resource_watch_wanted()
        watched: set[tuple[str, str]] = self.__dict__.setdefault("_clio_resources_watched", set())
        if namespace is None:
            self._watches_quiesced = True
            wanted.clear()
            watched.clear()
        else:
            quiesced: set[str] = self.__dict__.setdefault("_quiesced_watch_namespaces", set())
            quiesced.add(namespace)
            for key in [k for k in wanted if k[0] == namespace]:
                wanted.discard(key)
            for key in [k for k in watched if k[0] == namespace]:
                watched.discard(key)
        await self._stop_resource_watches(namespace)
        await self._stop_tools_watch(namespace)

    def _namespace_succeeded(self, namespace: str | None) -> None:
        """Learn a launcher only after its first actual routed call succeeds."""
        if namespace is not None and namespace not in self._connected_namespaces:
            from clio_agent.tools import spawn_diet

            self._connected_namespaces.add(namespace)
            spawn_diet.namespace_connected(namespace)
        if namespace is not None:
            self._ensure_tools_watch(namespace)

    def _ensure_tools_watch(self, namespace: str) -> None:
        """Hold one ``tools_list_changed`` listen stream on a connected namespace.

        Started once the namespace's server has answered (its process is up), and
        again for each new connection after an eviction. The stream runs on the
        namespace's own client when it is connected directly, and on a client of the
        proxy's backend otherwise (the front is CLIO's own proxy, which has no listen).
        See :func:`clio_agent.tools.mcp_listen.watch_tools`.
        """

        from fastmcp import Client  # noqa: PLC0415

        watches: dict[str, asyncio.Task[None]] = self.__dict__.setdefault("_clio_tools_watches", {})
        current = watches.get(namespace)
        if self._watches_stopped(namespace) or (current is not None and not current.done()):
            return
        client = self._namespace_clients.get(namespace)
        if not isinstance(client, Client) or namespace not in self._connected_namespaces:
            return
        push_only: dict[str, Any] = self.__dict__.setdefault("_clio_tools_push_only", {})
        if push_only.get(namespace) is client:
            return  # this connection already said it cannot listen; a new one is asked again
        direct = self._namespace_direct_routes.get(namespace, False)
        backend = getattr(self._namespace_servers.get(namespace), "client_factory", None)
        if not direct and not callable(backend):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        watched: set[str] = self.__dict__.setdefault("_clio_tools_watched", set())
        catch_up = namespace in watched
        watched.add(namespace)

        @asynccontextmanager
        async def session() -> AsyncIterator[Any]:
            if self._watches_stopped(namespace):
                yield None
                return
            if direct:
                yield self._namespace_clients.get(namespace)
                return
            assert callable(backend)
            made = backend()
            backend_client = await made if inspect.isawaitable(made) else made
            # Outside a front request the proxy's backend client stays on the legacy era,
            # which has no listen; ask for the newest era as each proxied call does.
            backend_client.mode = "auto"
            async with backend_client:
                yield backend_client

        watches[namespace] = asyncio.create_task(
            self._run_tools_watch(namespace, session, catch_up, client),
            name=f"clio-mcp-tools-watch:{namespace}",
        )

    async def _run_tools_watch(
        self, namespace: str, session: Any, catch_up: bool, client: Any = None
    ) -> None:
        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        from clio_agent.tools.mcp_listen import PUSH_ONLY, watch_tools  # noqa: PLC0415

        try:
            ended = await watch_tools(session, namespace, catch_up=catch_up)
        except (MCPError, OSError, RuntimeError, AttributeError, TypeError) as exc:
            # The watch is an addition: calls and the unsolicited push path still work.
            trace.event("TOOLS", "mcp_listen_tools_failed namespace=%s error=%r", namespace, exc)
            return
        if ended == PUSH_ONLY and client is not None:
            self.__dict__.setdefault("_clio_tools_push_only", {})[namespace] = client

    async def _stop_tools_watch(self, namespace: str | None = None) -> None:
        """Cancel ``namespace``'s tools watch, or every watch when ``namespace`` is None."""

        watches: dict[str, asyncio.Task[None]] = self.__dict__.setdefault("_clio_tools_watches", {})
        names = list(watches) if namespace is None else [namespace]
        stopped = [task for name in names if (task := watches.pop(name, None)) is not None]
        for task in stopped:
            task.cancel()
        if stopped:
            await asyncio.gather(*stopped, return_exceptions=True)

    async def set_resource_subscription(
        self, namespace: str, uri: str, *, subscribed: bool
    ) -> bool:
        """Start or stop watching ``uri`` on exactly ``namespace`` for updates (HS3).

        A watch holds one ``subscriptions/listen`` stream for the URI
        (:func:`clio_agent.tools.mcp_listen.watch_resource`); a server without
        listen pushes ``notifications/resources/updated`` unsolicited instead. Either
        way updates reach :mod:`clio_agent.tools.mcp_resource_updates`. The watch
        belongs to the namespace's connection: an eviction or a remount ends it and the
        next connection starts it again (:meth:`_ensure_resource_watches`). Returns
        whether a watch is now held.
        """

        if self._closed:
            raise RuntimeError("AsyncMCPToolExecutor is closed")
        proxy = self._namespace_servers.get(namespace)
        if proxy is None:
            raise ValueError(f"unknown MCP namespace {namespace!r}")
        key = (namespace, uri)
        wanted = self._resource_watch_wanted()
        if not subscribed:
            wanted.discard(key)
            self.__dict__.setdefault("_clio_resources_watched", set()).discard(key)
            await self._stop_resource_watches(namespace, uri)
            return False
        if self._watches_stopped(namespace):
            return False
        wanted.add(key)
        current = self._resource_watches.get(key)
        if current is not None and not current.done():
            return True
        await self._namespace_client(namespace, proxy)  # connect now; failures surface here
        if self._watches_stopped(namespace):
            wanted.discard(key)
            return False
        self._ensure_resource_watches(namespace)
        return True

    def _resource_watch_wanted(self) -> set[tuple[str, str]]:
        return self.__dict__.setdefault("_clio_resources_wanted", set())

    def _ensure_resource_watches(self, namespace: str) -> None:
        """Start every wanted resource watch on ``namespace`` that is not running.

        Called on each new connection. A watch that replaces an earlier one reports a
        catch-up update, so its reader refetches what changed while nothing listened.
        """

        if self._watches_stopped(namespace):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        watched: set[tuple[str, str]] = self.__dict__.setdefault("_clio_resources_watched", set())
        for key in sorted(self._resource_watch_wanted()):
            current = self._resource_watches.get(key)
            if key[0] != namespace or (current is not None and not current.done()):
                continue
            catch_up = key in watched
            watched.add(key)
            self._resource_watches[key] = asyncio.create_task(
                self._run_resource_watch(key[0], key[1], catch_up),
                name=f"clio-mcp-resource-watch:{namespace}",
            )

    async def _run_resource_watch(self, namespace: str, uri: str, catch_up: bool) -> None:
        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        from clio_agent.tools.mcp_listen import watch_resource  # noqa: PLC0415

        backend_ctx: Any = None

        async def close_backend() -> None:
            nonlocal backend_ctx
            ctx, backend_ctx = backend_ctx, None
            if ctx is not None:
                with suppress(Exception):
                    await ctx.__aexit__(None, None, None)

        async def connect() -> Any:
            nonlocal backend_ctx
            if self._watches_stopped(namespace):
                raise asyncio.CancelledError
            proxy = self._namespace_servers.get(namespace)  # the mounted server, not a stale one
            if proxy is None:
                raise LookupError(f"MCP namespace {namespace!r} is no longer mounted")
            # Shielded: a reconnect that evicts the namespace cancels this watch, and the
            # reconnect (which starts the watch again) must still finish.
            client = await asyncio.shield(self._namespace_client(namespace, proxy))
            if self._watches_stopped(namespace):
                raise asyncio.CancelledError
            backend = getattr(proxy, "client_factory", None)
            if self._namespace_direct_routes.get(namespace, False) or not callable(backend):
                return client
            # The front is CLIO's own proxy, which has no listen: listen on a client of
            # its backend, on the newest era, as the tools watch does.
            await close_backend()
            made = backend()
            backend_client = await made if inspect.isawaitable(made) else made
            backend_client.mode = "auto"
            backend_ctx = backend_client
            return await backend_client.__aenter__()

        try:
            await watch_resource(connect, namespace, uri, catch_up=catch_up)
        except (MCPError, OSError, RuntimeError, LookupError, AttributeError, TypeError) as exc:
            # A dead watch leaves the reader working; it just stops hearing updates.
            trace.event(
                "TOOLS",
                "mcp_listen_resource_failed namespace=%s uri=%s error=%r",
                namespace,
                uri,
                exc,
            )
        finally:
            await asyncio.shield(close_backend())

    async def _stop_resource_watches(
        self, namespace: str | None = None, uri: str | None = None
    ) -> None:
        """Cancel resource watches on ``namespace`` (and ``uri``), or all when None.

        Stopping keeps the watch wanted; only an unsubscribe forgets it.
        """

        keys = [
            key
            for key in self._resource_watches
            if (namespace is None or key[0] == namespace) and (uri is None or key[1] == uri)
        ]
        stopped = [task for key in keys if (task := self._resource_watches.pop(key, None))]
        for task in stopped:
            task.cancel()
        # A watch whose own reconnect evicted the namespace is already being cancelled.
        others = [task for task in stopped if task is not asyncio.current_task()]
        if others:
            await asyncio.gather(*others, return_exceptions=True)

    def _namespace_call_failed(self, namespace: str | None, error: Exception) -> None:
        """A lazy proxy handshake does not prove its subprocess ever connected."""
        from mcp.shared.exceptions import MCPError
        from mcp_types import CONNECTION_CLOSED

        if (
            namespace is not None
            and namespace not in self._connected_namespaces
            and isinstance(error, MCPError)
            and error.code == CONNECTION_CLOSED
        ):
            from clio_agent.tools import spawn_diet

            spawn_diet.spawn_failed(namespace)

    async def _connect_namespace(self, namespace: str, proxy: Any) -> Any:
        """Connect + cache namespace's client; overridden by AsyncMCPToolExecutor.

        Declared to return the connected client (not ``None`` -- the prior
        stub's lie went unnoticed while every caller discarded the result;
        F12's heal path is the first to assign it).
        """
        raise NotImplementedError

    def merge_namespace_tools(self, namespace: str, tools: Mapping[str, Any]) -> None:
        """Replace ``namespace``'s definitions in the live flat tool table.

        New, removed, or schema-changed definitions bump :attr:`tools_revision`, so a
        connected server's live schema or later tool-list changes reach its agent
        (``live_tool_refresh``). Initial definitions are joined before the first model
        request.
        """

        spec = (getattr(self, "_clio_namespace_specs", None) or {}).get(namespace)
        tools = narrow_prefixed(namespace, spec, tools)
        from clio_agent.tools import mcp_tools_changed as changed  # noqa: PLC0415

        prior = self._mcp_tools
        table, added, removed = changed.replace_namespace_entries(prior, namespace, tools)
        schema_changed = any(prior.get(name) != definition for name, definition in tools.items())
        self._mcp_tools = table
        if added or removed or schema_changed:
            self.__dict__["_clio_tools_revision"] = self.tools_revision + 1

    @property
    def tools_revision(self) -> int:
        """Bumped each time a refresh changes this executor's tool table."""

        return self.__dict__.get("_clio_tools_revision", 0)

    def namespaces_pending_refresh(self) -> dict[str, int]:
        """Connected namespaces whose server announced a tool-list change not yet re-listed.

        Only a namespace this executor has talked to qualifies: the notification came
        from a process one of its connections reached. Cheap and lock-free for callers
        (a dictionary read), so an agent loop may ask before every step.
        """

        from clio_agent.tools.mcp_tools_changed import changed_since  # noqa: PLC0415

        seen: dict[str, int] = self.__dict__.setdefault("_clio_tools_seen", {})
        return changed_since(seen, self._namespace_servers)

    async def refresh_changed_namespaces(self) -> dict[str, tuple[list[str], list[str]]]:
        """Re-list each changed namespace over this executor's persistent connection.

        The listing goes over :meth:`_namespace_client` (the proxy front, whose backend
        is the kept-alive process that sent the notification), never a fresh listing
        transport, which would start a new process without the change. The namespace's
        definitions are then replaced, so removed tools disappear too. Returns
        ``{namespace: (added, removed)}`` for each namespace re-listed; every skip and
        failure is a typed trace reason, and a failed re-list keeps the old definitions.
        """

        from anyio import BrokenResourceError, ClosedResourceError  # noqa: PLC0415
        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        from clio_agent.runtime import trace  # noqa: PLC0415
        from clio_agent.tools import mcp_tools_changed as changed  # noqa: PLC0415

        # A server that cannot answer the re-list: protocol error, closed or broken
        # connection, OS-level failure, timeout, or a closed executor/transport.
        unreachable = (
            MCPError,
            OSError,
            TimeoutError,
            RuntimeError,
            BrokenResourceError,
            ClosedResourceError,
        )

        seen: dict[str, int] = self.__dict__.setdefault("_clio_tools_seen", {})
        results: dict[str, tuple[list[str], list[str]]] = {}
        for namespace, generation in self.namespaces_pending_refresh().items():
            seen[namespace] = generation
            if namespace not in self._connected_namespaces:
                trace.event(
                    "TOOLS",
                    "%s namespace=%s generation=%d",
                    changed.MCP_TOOLS_REFRESH_NOT_CONNECTED,
                    namespace,
                    generation,
                )
                continue
            try:
                client = await self._namespace_client(namespace, self._namespace_servers[namespace])
                listed = await client.list_tools()
            except unreachable as exc:  # typed below; the old definitions stay
                trace.event(
                    "TOOLS",
                    "%s namespace=%s generation=%d error=%r",
                    changed.MCP_TOOLS_REFRESH_FAILED,
                    namespace,
                    generation,
                    exc,
                )
                continue
            spec = (getattr(self, "_clio_namespace_specs", None) or {}).get(namespace)
            tools = changed.prefixed_namespace_tools(namespace, narrow(namespace, spec, listed))
            table, added, removed = changed.replace_namespace_entries(
                self._mcp_tools, namespace, tools
            )
            # One assignment: a reader holding the old table keeps a consistent view.
            self._mcp_tools = table
            if added or removed:
                self.__dict__["_clio_tools_revision"] = self.tools_revision + 1
            results[namespace] = (added, removed)
            trace.event(
                "TOOLS",
                "%s namespace=%s generation=%d added=%s removed=%s",
                changed.MCP_TOOLS_REFRESHED,
                namespace,
                generation,
                ",".join(added) or "-",
                ",".join(removed) or "-",
            )
        return results

    async def prepare_namespace(self, namespace: str) -> None:
        """Establish one declared namespace's persistent client connection."""

        if self._closed:
            raise RuntimeError("AsyncMCPToolExecutor is closed")
        if self._client is None:
            raise RuntimeError("AsyncMCPToolExecutor is not started")
        proxy = self._namespace_servers.get(namespace)
        if proxy is None:
            raise ValueError(f"unknown MCP namespace {namespace!r}")
        await self._namespace_client(namespace, proxy)

    def is_namespace_prepared(self, namespace: str) -> bool:
        """Return whether this executor owns a live persistent namespace client."""

        client = self._namespace_clients.get(namespace)
        if client is None:
            return False
        return not _client_disconnected(client) and not server_exited(client)

    async def list_namespace_tools(self, namespace: str) -> list[Any]:
        """List ``namespace``'s bare tools over its persistent connection (connecting it).

        The one start of a cold server serves both the connection and the listing: a
        first start connects directly (``mcp_task_routing.first_start_direct``) and
        records the server's capability from that connection, so no heal restarts it.

        A server that turns out not to support tasks has its tool calls served by the
        proxy's one kept-alive backend, so the direct client is closed and the next
        use connects through the proxy: prompts, resources and tool-list refreshes then
        reach the same process the calls changed (DS34).
        """

        from clio_agent.tools.mcp_task_routing import (  # noqa: PLC0415
            first_start_direct,
            record_definitive_capability,
        )

        if self._closed or self._client is None:
            raise RuntimeError("AsyncMCPToolExecutor is not running")
        proxy = self._namespace_servers.get(namespace)
        if proxy is None:
            raise ValueError(f"unknown MCP namespace {namespace!r}")
        lock = self._namespace_locks.setdefault(namespace, asyncio.Lock())
        async with lock:
            client = self._namespace_clients.get(namespace)
            if client is not None and (_client_disconnected(client) or server_exited(client)):
                reason = (
                    MCP_STDIO_SERVER_EXITED
                    if server_exited(client)
                    else MCP_NAMESPACE_CLIENT_DISCONNECTED
                )
                trace.event("TOOLS", "%s namespace=%s", reason, namespace)
                await self._evict_namespace_client(namespace)
                client = None
            if client is None:
                with first_start_direct(namespace):
                    client = await self._connect_namespace(namespace, proxy)
            listed = list(await client.list_tools())
            if self._namespace_direct_routes.get(namespace, False):
                # A direct connection sees the server itself: its capability is definitive.
                capability = record_definitive_capability(namespace, client, listed)
                if not capability.task_capable:
                    await self._evict_namespace_client(namespace)
                    from clio_agent.tools import namespace_instances  # noqa: PLC0415

                    # The proxy's own backend serves it from now on: the direct server
                    # the listing started must not stay alive beside it (MI1).
                    await namespace_instances.stop_pooled((proxy,), MCP_PLAIN_SERVER_ON_PROXY)
                    trace.event("TOOLS", "%s namespace=%s", MCP_PLAIN_SERVER_ON_PROXY, namespace)
        return listed

    async def list_namespace_prompts(self, namespace: str) -> list[Any]:
        """``namespace``'s prompts over its persistent connection (:mod:`.mcp_prompts`)."""

        from clio_agent.tools.mcp_prompts import list_prompts  # noqa: PLC0415

        client = await self._prompt_client(namespace)
        return await list_prompts(client, namespace, self.__dict__.setdefault("_clio_prompts", {}))

    async def get_namespace_prompt(
        self, namespace: str, name: str, arguments: Mapping[str, str]
    ) -> Any:
        """``prompts/get`` over ``namespace``'s persistent connection."""

        client = await self._prompt_client(namespace)
        return await client.get_prompt(name, dict(arguments))

    async def _prompt_client(self, namespace: str) -> Any:
        if self._closed or self._client is None:
            raise RuntimeError("AsyncMCPToolExecutor is not running")
        proxy = self._namespace_servers.get(namespace)
        if proxy is None:
            raise ValueError(f"unknown MCP namespace {namespace!r}")
        return await self._namespace_client(namespace, proxy)

    async def reset_namespace(self, namespace: str) -> None:
        """Close ``namespace``'s persistent connection so the next use starts it again.

        A namespace with a wanted resource watch reconnects at once, to whatever server
        is mounted now, so a reader watching it keeps hearing updates after a remount.
        """

        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        lock = self._namespace_locks.setdefault(namespace, asyncio.Lock())
        async with lock:
            await self._evict_namespace_client(namespace)
            self._connected_namespaces.discard(namespace)
            self._namespace_heal_attempted.discard(namespace)
        proxy = self._namespace_servers.get(namespace)
        if self._watches_stopped(namespace) or proxy is None:
            return
        if not any(key[0] == namespace for key in self._resource_watch_wanted()):
            return
        try:
            await self._namespace_client(namespace, proxy)
        except (MCPError, OSError, RuntimeError, LookupError, ValueError) as exc:
            # The watch starts again with the namespace's next successful connection.
            trace.event(
                "TOOLS",
                "mcp_listen_resource_reconnect_failed namespace=%s error=%r",
                namespace,
                exc,
            )

    async def _namespace_client(self, namespace: str, proxy: Any) -> Any:
        """Return this namespace's client, connecting / healing it under its own lock.

        Concurrent calls to one namespace share one connect; calls to different
        namespaces never wait on each other, and no lock is held across a call.
        """
        lock = self._namespace_locks.setdefault(namespace, asyncio.Lock())
        async with lock:
            return await self._namespace_client_locked(namespace, proxy)

    async def _namespace_client_locked(self, namespace: str, proxy: Any) -> Any:
        """Return this namespace's persistent client, healing a stale proxy route.

        #1281 F2 (adversarial review): a namespace connected while capability
        was unknown/False caches its client FOREVER without this -- a LATER
        True verdict (from a discovery pass that lands after the connect)
        would change nothing, permanently stranding a live task-capable
        server on the suppressing proxy path. Every reuse re-resolves the
        route; if it flipped unknown/False -> direct, the stale client is
        evicted and reconnected direct, typed ``MCP_TASK_ROUTE_HEALED``.
        Bound STRICTLY to that one direction (checked via
        ``_namespace_direct_routes``, stamped by ``_connect_namespace``) --
        a namespace that connected DIRECT is never evicted/thrashed back to
        proxy by a later degrade, which cannot happen under the F7 demotion
        guard anyway but is enforced here independently.

        #1281 F12 (adversarial review): ``resolve_namespace_route`` sees only
        the capability-derived INTENT, not whether a direct factory actually
        exists/constructs for THIS executor -- when it does not (a missing
        factory, or one that raises, F4/F9), every reuse re-resolved intent
        as "should heal", so EVERY call evicted, reconnected (still landing
        proxy), and reported a heal that never actually happened (measured:
        3 calls -> 3 connects -> 2 false heal events). ``_namespace_heal_
        attempted`` bounds a namespace to AT MOST ONE heal attempt: marked
        BEFORE evicting (so a second reuse never retries), cleared ONLY on a
        confirmed successful direct landing (so a genuine future capability
        fix -- a factory later threaded on, say -- can still heal again).
        ``record_route_healed`` fires ONLY on that confirmed success.
        """

        client = self._namespace_clients.get(namespace)
        if client is None:
            return await self._connect_namespace(namespace, proxy)
        if _client_disconnected(client):
            # A shared or idle-swept client was closed out from under this executor:
            # evict the stale handle and reconnect through the normal launch path.
            trace.event("TOOLS", "%s namespace=%s", MCP_NAMESPACE_CLIENT_DISCONNECTED, namespace)
            await self._evict_namespace_client(namespace)
            return await self._connect_namespace(namespace, proxy)
        if server_exited(client):
            # Its stdio process exited under a live-looking session (a crash, a kill, or
            # a snapshot update that stopped it): start it again through the normal
            # launch path, with its watches, instead of failing "Connection closed".
            trace.event("TOOLS", "%s namespace=%s", MCP_STDIO_SERVER_EXITED, namespace)
            await self._evict_namespace_client(namespace)
            return await self._connect_namespace(namespace, proxy)
        if self._namespace_direct_routes.get(namespace, False):
            return client
        if namespace in self._namespace_heal_attempted:
            return client
        if not resolve_namespace_route(namespace).use_direct:
            return client
        from clio_agent.tools import namespace_instances  # noqa: PLC0415

        if not await namespace_instances.may_go_direct(self, namespace, proxy):
            return client  # its server still draws views or serves calls: healed later
        self._namespace_heal_attempted.add(namespace)
        await self._evict_namespace_client(namespace)
        reconnected = await self._connect_namespace(namespace, proxy)
        if self._namespace_direct_routes.get(namespace, False):
            self._namespace_heal_attempted.discard(namespace)
            record_route_healed(namespace)
        return reconnected

    async def _evict_namespace_client(self, namespace: str) -> None:
        """Close + drop a namespace's stale cached client ahead of a heal reconnect."""

        await self._stop_tools_watch(namespace)
        await self._stop_resource_watches(namespace)
        ctx = self._namespace_ctxs.pop(namespace, None)
        self._namespace_clients.pop(namespace, None)
        self._namespace_direct_routes.pop(namespace, None)
        if ctx is not None:
            with suppress(Exception):
                await ctx.__aexit__(None, None, None)


class SyncNamespacePreparationMixin:
    """Expose namespace preparation through the synchronous executor boundary."""

    _async_executor: Any
    _closed: bool
    _loop: asyncio.AbstractEventLoop
    _timeout: float
    _run_coroutine: Any  # the executor's bounded run on its loop

    def _run_while_server_works(
        self,
        coro: Any,
        *,
        action: str,
        on_stall: Callable[[float, tuple[int, ...]], None] | None = None,
    ) -> Any:
        """Run ``coro`` on the executor loop while the MCP server(s) it starts are alive.

        No fixed deadline and no ceiling: a server still starting on a slow machine is
        waited for while its own process tree works, and a silent one that is still
        alive is reported (``on_stall``) and waited on, never restarted. A whole
        ``tools.mcp.no_progress_s`` window with no answer and no server process alive
        raises the typed :class:`~clio_agent.tools.mcp_server_progress.NoProgressTimeout`.
        A stopped turn ends the wait (``CancellationError``); the start goes on.
        """
        from clio_agent.tools.loop_wait import loop_result  # noqa: PLC0415
        from clio_agent.tools.mcp_server_progress import wait_while_server_works  # noqa: PLC0415

        waiting = wait_while_server_works(coro, op_name=action, on_stall=on_stall)
        return loop_result(
            asyncio.run_coroutine_threadsafe(waiting, self._loop), stopped_by_turn=action
        )

    def merge_namespace_tools(self, namespace: str, tools: Mapping[str, Any]) -> None:
        """Merge freshly mounted definitions into the live async executor."""

        self._async_executor.merge_namespace_tools(namespace, tools)

    @property
    def tools_revision(self) -> int:
        """Bumped each time a refresh changes the tool table (see the async executor)."""

        return self._async_executor.tools_revision

    def refresh_changed_namespaces(self) -> dict[str, tuple[list[str], list[str]]]:
        """Re-list namespaces whose server announced a tool-list change (no-op when none).

        The pending check is a plain read, so the executor loop is only used when a
        connected namespace actually changed.
        """

        if self._closed or not self._async_executor.namespaces_pending_refresh():
            return {}
        return self._run_while_server_works(
            self._async_executor.refresh_changed_namespaces(),
            action="MCP tool list refresh",
        )

    def prepare_namespace(self, namespace: str) -> None:
        """Establish and cache a declared namespace's persistent connection.

        Progress-based (:meth:`_run_while_server_works`): a connect whose server is
        still visibly starting is never cut off and restarted.
        """

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        self._run_while_server_works(
            self._async_executor.prepare_namespace(namespace),
            action=f"namespace {namespace!r} connect",
            on_stall=partial(_report_connect_stall, namespace),
        )

    def is_namespace_prepared(self, namespace: str) -> bool:
        """Return whether this workspace owns a live namespace client."""

        return self._async_executor.is_namespace_prepared(namespace)

    def list_namespace_tools(self, namespace: str) -> list[Any]:
        """Connect ``namespace`` and list its bare tools over that one connection."""

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        return self._run_while_server_works(
            self._async_executor.list_namespace_tools(namespace),
            action=f"namespace {namespace!r} connect and list",
        )

    def list_namespace_prompts(self, namespace: str) -> list[Any]:
        """``namespace``'s prompts over its persistent connection."""

        return self._run_while_server_works(
            self._async_executor.list_namespace_prompts(namespace),
            action=f"namespace {namespace!r} prompt list",
        )

    def get_namespace_prompt(self, namespace: str, name: str, arguments: Mapping[str, str]) -> Any:
        """``prompts/get`` over ``namespace``'s persistent connection."""

        return self._run_while_server_works(
            self._async_executor.get_namespace_prompt(namespace, name, arguments),
            action=f"prompt {namespace}/{name}",
        )

    def stop_namespace_instance(self, namespace: str, reason: str) -> int:
        """Stop the server ``namespace`` runs now, before its proxy is replaced (MI1)."""

        from clio_agent.tools import namespace_instances  # noqa: PLC0415
        from clio_agent.tools.loop_wait import loop_result  # noqa: PLC0415

        proxy = self._async_executor._namespace_servers.get(namespace)
        if self._closed or proxy is None:
            return 0
        future = asyncio.run_coroutine_threadsafe(
            namespace_instances.stop_instance(proxy, reason), self._loop
        )
        try:
            return loop_result(future, timeout=NAMESPACE_RETIRE_WAIT_SECONDS)
        except TimeoutError:
            future.cancel()
            _retire_timed_out(namespace, "stop", reason)
            return 0

    def reset_namespace(self, namespace: str) -> None:
        """Close ``namespace``'s persistent connection (its server process stops)."""

        from clio_agent.tools.loop_wait import loop_result  # noqa: PLC0415

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        future = asyncio.run_coroutine_threadsafe(
            self._async_executor.reset_namespace(namespace), self._loop
        )
        try:
            loop_result(future, timeout=NAMESPACE_RETIRE_WAIT_SECONDS)
        except TimeoutError:
            future.cancel()
            _retire_timed_out(namespace, "reset", "")

    def set_resource_subscription(self, namespace: str, uri: str, *, subscribed: bool) -> bool:
        """Start or stop watching one resource on exactly ``namespace`` for updates (HS3)."""

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        return bool(
            self._run_coroutine(
                self._async_executor.set_resource_subscription(
                    namespace, uri, subscribed=subscribed
                ),
                timeout=self._timeout,
                action=f"MCP resource subscription {uri!r}",
            )
        )
