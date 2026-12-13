"""Borrow a live conversation fleet for global plugin navigation pages.

Global plugin pages (such as ``clio-relay/compute``) keep their own hidden context
session in ``PAGE_WORKSPACE`` (``ws_default``) so page events, permission prompts and
transcripts never mix with any conversation.  Without sharing, however, opening a page
or prestarting it at boot spawns a separate MCP server subprocess (and for
``clio-relay``, a separate frp tunnel and watcher set) in ``ws_default`` beside every
open conversation's own workspace fleet.

This module lets a page context borrow an existing plain non-page workspace fleet that
already mounts the page's server:

- Conversations never borrow another workspace's fleet, preserving per-workspace OS
  sandbox isolation.
- When no non-page fleet mounts the server (0 conversations open), the page falls back
  to its own ``ws_default`` fleet, so the page still opens fast and works standalone.
- When a conversation later starts the page's server while ``ws_default`` holds an idle
  page-only copy (e.g. from ``plugin_prebuild.prestart``), the page is rebound to the
  conversation's fleet and the idle ``ws_default`` server is retired.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

from clio_agent.gact import tool_host
from clio_agent.tools.fleet_key import fleet_root, fleet_variant
from clio_agent.tools.workspace_root import canonical_workspace_root

logger = logging.getLogger(__name__)

_WARMED_ATTR = "_clio_warmed_namespaces"


def _page_records(app: Any) -> list[tuple[str, str, str]]:
    """Return ``(plugin_id, page_id, server_namespace)`` for installed pages."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    service = plugin_service(app)
    if service is None:
        return []
    out: list[tuple[str, str, str]] = []
    for record in service.store.records():
        host = getattr(record, "host", None)
        if not isinstance(host, Mapping):
            continue
        nav = host.get("navigation")
        if not isinstance(nav, Mapping):
            continue
        page_id = str(nav.get("id") or "")
        server = str(nav.get("server") or "")
        if page_id and server:
            out.append((str(record.id), page_id, server))
    return out


def page_server_namespace(app: Any, plugin: str, page: str) -> str:
    """Declared MCP server namespace for navigation page ``(plugin, page)``, or ``""``."""

    for plugin_id, page_id, server in _page_records(app):
        if plugin_id == plugin and page_id == page:
            return server
    return ""


def pages_for_server(app: Any, server: str) -> list[tuple[str, str]]:
    """Installed navigation pages ``(plugin, page)`` backed by MCP namespace ``server``."""

    return [
        (plugin_id, page_id)
        for plugin_id, page_id, namespace in _page_records(app)
        if namespace == server
    ]


def page_workspace_root(app: Any) -> str:
    """Canonical root path of ``PAGE_WORKSPACE`` (``ws_default``), or ``""``."""

    from clio_agent.gact.plugin_pages import PAGE_WORKSPACE  # noqa: PLC0415

    workspaces = getattr(getattr(app, "state", None), "workspaces", None)
    ws = workspaces.get(PAGE_WORKSPACE) if workspaces is not None else None
    raw = str(getattr(ws, "root_path", "") or "")
    return canonical_workspace_root(raw) if raw else ""


def _inner_executor(executor: Any) -> Any:
    return getattr(executor, "_async_executor", executor)


def _namespace_proxy(executor: Any, namespace: str) -> Any:
    inner = _inner_executor(executor)
    servers = getattr(inner, "_namespace_servers", None)
    if isinstance(servers, Mapping):
        return servers.get(namespace)
    return None


def _proxy_has_live_connection(app: Any, namespace: str, proxy: Any, executor: Any) -> bool:
    """Whether ``proxy`` already has a running or starting connection for ``namespace``."""

    inner = _inner_executor(executor)
    clients = getattr(inner, "_namespace_clients", None)
    if isinstance(clients, Mapping) and namespace in clients:
        return True
    tasks = getattr(getattr(app, "state", None), "external_tasks", None)
    if tasks is None:
        return False
    owner_tag = f"in-process:{id(proxy):x}"
    connections = getattr(tasks, "connections", None)
    if isinstance(connections, Mapping):
        for host in tuple(connections.values()):
            pool = getattr(host, "pool", None)
            if (
                pool is not None
                and pool[0] == namespace
                and pool[2] == owner_tag
                and not getattr(host, "broken", False)
                and not getattr(host, "superseded", False)
            ):
                return True
    pool_opening = getattr(tasks, "_pool_opening", None)
    if isinstance(pool_opening, Mapping):
        for pool in tuple(pool_opening):
            if pool[0] == namespace and pool[2] == owner_tag:
                return True
    return False


def _workspace_fleet_snapshot(agent: Any) -> tuple[list[tuple[str, Any]], dict[str, int]]:
    state_fn: Any = getattr(agent, "_workspace_state", None)
    if state_fn is None:
        return [], {}
    lock, executors, leases = state_fn()
    with lock:
        return list(executors.items()), dict(leases)


def find_live_fleet(
    app: Any,
    agent: Any,
    namespace: str,
    *,
    exclude_root: str = "",
    require_connected: bool = False,
) -> Any:
    """Return the best live plain non-page fleet mounting ``namespace``, or ``None``.

    Prefers a fleet that already has a running or starting connection for ``namespace``
    (zero extra spawns), then any plain non-page fleet that mounts ``namespace``
    (unless ``require_connected`` is true).  Never picks a conversation-specific
    connector-values variant fleet.
    """

    if not namespace or agent is None:
        return None
    executors, leases = _workspace_fleet_snapshot(agent)
    best: tuple[int, int, str, Any] | None = None
    for key, executor in executors:
        if executor is None or getattr(executor, "closed", False):
            continue
        if fleet_variant(key):
            continue
        root = fleet_root(key)
        if not root or (exclude_root and root == exclude_root):
            continue
        proxy = _namespace_proxy(executor, namespace)
        if proxy is None:
            continue
        connected = _proxy_has_live_connection(app, namespace, proxy, executor)
        if require_connected and not connected:
            continue
        rank = (2 if connected else 1, 1 if leases.get(root, 0) > 0 else 0, root)
        if best is None or rank[:2] > best[:2] or (rank[:2] == best[:2] and rank[2] < best[2]):
            best = (rank[0], rank[1], rank[2], executor)
    return best[3] if best is not None else None


def has_live_server_fleet(app: Any, namespace: str, *, require_connected: bool = False) -> bool:
    """Whether any live plain non-page workspace fleet mounts (or runs) ``namespace``."""

    agent = tool_host.fleet_host(app)
    if agent is None:
        return False
    return (
        find_live_fleet(
            app,
            agent,
            namespace,
            exclude_root=page_workspace_root(app),
            require_connected=require_connected,
        )
        is not None
    )


def borrowed_executor(app: Any, sid: str, agent: Any) -> Any:
    """Return a borrowed non-page fleet for page context ``sid``, or ``None``.

    Returns ``None`` for every non-page session (ordinary conversations always use
    their own workspace fleet) and when no non-page fleet mounts the page's server.
    """

    from clio_agent.gact.plugin_pages import page_context  # noqa: PLC0415

    page = page_context(app, sid)
    if page is None:
        return None
    namespace = page_server_namespace(app, page[0], page[1])
    if not namespace:
        return None
    borrowed = find_live_fleet(app, agent, namespace, exclude_root=page_workspace_root(app))
    if borrowed is not None:
        _link_page_to_borrowed_fleet(app, sid, borrowed, namespace)
    return borrowed


def _link_page_to_borrowed_fleet(app: Any, sid: str, executor: Any, namespace: str) -> None:
    """Link page context ``sid`` to the borrowed fleet's workspace trace (best-effort)."""
    root = str(getattr(executor, "workspace_root", "") or "")
    if not root:
        return
    try:
        from clio_agent.gact.runtime.egress_workspace import (  # noqa: PLC0415
            _workspace_id_for_root,
        )
        from clio_agent.gact.trace_attribution import (  # noqa: PLC0415
            link_session_to_workspace_trace,
        )

        borrowed_wid = _workspace_id_for_root(app, root)
        if borrowed_wid:
            link_session_to_workspace_trace(
                app,
                sid,
                borrowed_wid,
                namespace=namespace,
                reason="borrowed_page_fleet",
            )
    except Exception:  # noqa: BLE001 - trace linking must never break page binding
        logger.debug("borrowed fleet trace link skipped sid=%r root=%r", sid, root, exc_info=True)


def should_rebind_on_drop(app: Any, sid: str, plugin: str, page: str) -> bool:
    """Whether an open page tab should rebind when its watched fleet closes.

    Rebinds when another non-page fleet already has the server (free handoff) or when
    someone is actively viewing the page right now (so it falls back to ``ws_default``
    rather than going silent on screen).  Does not wake ``ws_default`` for a background
    page nobody is viewing.
    """

    from clio_agent.gact import view_fleet  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import page_context  # noqa: PLC0415

    if page_context(app, sid) is None:
        return False
    if sid in view_fleet.held_views():
        return True
    namespace = page_server_namespace(app, plugin, page)
    return bool(namespace and has_live_server_fleet(app, namespace))


def _page_workspace_has_conversation(app: Any) -> bool:
    """Whether any non-page session is viewing or holding ``PAGE_WORKSPACE``."""

    from clio_agent.gact import session_warmup, view_fleet  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import PAGE_WORKSPACE, page_context  # noqa: PLC0415

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return False
    candidate_sids = set(view_fleet.held_views()) | set(session_warmup.held_sessions())
    for sid in candidate_sids:
        if page_context(app, sid) is not None:
            continue
        sess = sessions.get(sid)
        if sess is not None and str(getattr(sess, "workspace_id", "") or "") == PAGE_WORKSPACE:
            return True
    return False


def _ws_default_fleet(app: Any, agent: Any) -> tuple[str, Any] | None:
    root = page_workspace_root(app)
    if not root:
        return None
    executors, _ = _workspace_fleet_snapshot(agent)
    for key, executor in executors:
        if (
            executor is not None
            and not getattr(executor, "closed", False)
            and not fleet_variant(key)
            and fleet_root(key) == root
        ):
            return root, executor
    return None


async def _evict_namespace_locked(inner: Any, namespace: str) -> None:
    evict: Any = getattr(inner, "_evict_namespace_client", None)
    if evict is None:
        return
    locks = getattr(inner, "_namespace_locks", None)
    if isinstance(locks, dict):
        lock = locks.setdefault(namespace, asyncio.Lock())
        async with lock:
            await evict(namespace)
    else:
        await evict(namespace)


async def _evict_from_executor(executor: Any, namespace: str) -> None:
    inner = _inner_executor(executor)
    loop = getattr(executor, "_loop", None)
    if isinstance(loop, asyncio.AbstractEventLoop) and not loop.is_closed():
        current = asyncio.get_running_loop()
        if loop is not current:
            fut = asyncio.run_coroutine_threadsafe(_evict_namespace_locked(inner, namespace), loop)
            await asyncio.wrap_future(fut)
            return
    await _evict_namespace_locked(inner, namespace)


def _clear_warmed_flag(executor: Any, namespace: str) -> None:
    for target in (executor, _inner_executor(executor)):
        warmed = getattr(target, "__dict__", {}).get(_WARMED_ATTR)
        if isinstance(warmed, set):
            warmed.discard(namespace)


async def handover_prestarted_server(app: Any, server: str) -> bool:
    """Move pages using ``server`` off ``ws_default`` onto a live conversation fleet.

    Called after a kept-alive connection for ``server`` opens.  If a live non-page
    fleet now serves ``server`` and ``ws_default`` holds an idle page-only connection
    for ``server``, this releases the page prestart holds, rebinds any open page tab
    watching ``ws_default``, and retires ``ws_default``'s idle connection so no extra
    subprocess stays running.
    """

    from clio_agent.gact import session_warmup  # noqa: PLC0415
    from clio_agent.gact.external_task_connections import _working, retire_owned  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import page_contexts  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import plugin_tabs  # noqa: PLC0415

    pages = pages_for_server(app, server)
    if not pages:
        return False
    agent = tool_host.fleet_host(app)
    if agent is None:
        return False
    ws_entry = _ws_default_fleet(app, agent)
    if ws_entry is None:
        return False
    ws_root, ws_executor = ws_entry
    ws_proxy = _namespace_proxy(ws_executor, server)
    if ws_proxy is None:
        return False
    if find_live_fleet(app, agent, server, exclude_root=ws_root, require_connected=True) is None:
        return False
    if _page_workspace_has_conversation(app):
        logger.info(
            "plugin_page_handover_skipped_ws_default_in_use server=%s root=%s",
            server,
            ws_root,
        )
        return False

    tasks = getattr(getattr(app, "state", None), "external_tasks", None)
    owner_tag = f"in-process:{id(ws_proxy):x}"
    ws_hosts = [
        host
        for host in tuple(getattr(tasks, "connections", {}).values())
        if getattr(host, "pool", None) is not None
        and host.pool[0] == server
        and host.pool[2] == owner_tag
    ]
    if not ws_hosts and server not in getattr(
        _inner_executor(ws_executor), "_namespace_clients", {}
    ):
        return False
    if any(_working(host) for host in ws_hosts):
        logger.info("plugin_page_handover_deferred_busy server=%s root=%s", server, ws_root)
        return False

    contexts = page_contexts(app)
    tabs = plugin_tabs(app)
    for plugin_id, page_id in pages:
        ctx = contexts.get((plugin_id, page_id))
        if not ctx:
            continue
        session_warmup.release_session_fleet(ctx)
        key = (ctx, plugin_id, page_id)
        if tabs.watching_proxy(key, ws_proxy):
            with suppress(Exception):
                await tabs.rebind(key)

    with suppress(Exception):
        await _evict_from_executor(ws_executor, server)
    _clear_warmed_flag(ws_executor, server)
    if tasks is not None:
        await retire_owned(tasks, {owner_tag}, ws_root, "page_server_borrowed")
    logger.info("plugin_page_server_handed_over server=%s from_root=%s", server, ws_root)
    return True


def schedule_handover(app: Any, server: str) -> None:
    """Schedule ``handover_prestarted_server`` on the app's loop (non-blocking)."""

    if app is None or not server:
        return
    loop = getattr(getattr(app, "state", None), "mcp_app_loop", None)
    if not isinstance(loop, asyncio.AbstractEventLoop) or loop.is_closed():
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

    def _start() -> None:
        task = asyncio.create_task(
            handover_prestarted_server(app, server),
            name=f"plugin-page-handover:{server}",
        )
        task.add_done_callback(
            lambda done: (
                logger.debug(
                    "plugin_page_handover_failed server=%s error=%r", server, done.exception()
                )
                if not done.cancelled() and done.exception() is not None
                else None
            )
        )

    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        _start()
    else:
        loop.call_soon_threadsafe(_start)
