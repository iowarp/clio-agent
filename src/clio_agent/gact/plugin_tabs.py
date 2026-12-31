"""Plugin tabs: a server's A2UI resource shown as a tab (host semantics HS3).

A plugin declares ``tabs`` in its ``ai.iowarp.clio`` extension, each naming one of its
servers and an ``a2ui://`` resource. A session lists the tabs of the plugin servers its
agent mounts. Its ``navigation`` page is a tab too, opened only in the page's
host-owned context (:mod:`~clio_agent.gact.plugin_pages`). A tab with a page of its own has
no server: it is listed here, from :mod:`~clio_agent.gact.views.catalog`, and opened as a view
(:mod:`~clio_agent.gact.views.openings`). Opening a tab reads the
resource; its A2UI contents are the tab's whole
state. CLIO then watches the URI (a ``subscriptions/listen`` stream, or the server's
unsolicited pushes), and each ``notifications/resources/updated`` for it re-reads it.
Actions on a tab's surfaces go to its server (HS2) and their results apply to the tab.

Tab state is in memory, per session, outside the transcript, and never seen by the
model. Nothing here names a particular plugin or server.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from clio_agent.errors import CancellationError
from clio_agent.gact.a2ui import (
    A2UISurfaceRecord,
    A2UIValidationError,
    apply_batch,
    validate_client_action,
)
from clio_agent.gact.events import Event
from clio_agent.gact.plugin_tab_revisions import carry_revisions, new_lifecycle
from clio_agent.gact.runtime import egress_declared
from clio_agent.gact.server_actions import (
    ServerActionError,
    deliver_server_action,
    login_context,
    login_provider,
)
from clio_agent.gact.server_instructions_refresh import refresh_server, refresh_soon
from clio_agent.gact.server_surfaces import (
    PayloadOutcome,
    ServerScope,
    ServerSurfaceRefusal,
    a2ui_resources,
    is_a2ui_contents,
    payload_messages,
    publish_refusal,
    refusal_of,
    result_blocks,
)
from clio_agent.tools import fleet_close_listeners, request_locale
from clio_agent.tools.shared_direct_connections import ConnectionClosing

logger = logging.getLogger(__name__)

SURFACE_UPSERTED = "plugin_tab.surface.upserted"
SURFACE_DELETED = "plugin_tab.surface.deleted"
REFRESHED = "plugin_tab.refreshed"
UNAVAILABLE = "plugin_tab.unavailable"

SERVER_UNAVAILABLE = "plugin_tab_server_unavailable"
RESOURCE_FAILED = "plugin_tab_resource_failed"

#: Why a fleet dropped a server, when the server is mounted again at once. ``grant_restart``
#: is a deferred restart (a changed configuration or plugin snapshot) the reaper drained.
REMOUNT_REASONS = frozenset(
    {"configuration_switched", "namespace_rebound", "restart", "grant_restart"}
)

#: ``(session id, plugin id, tab id)``
TabKey = tuple[str, str, str]
Surfaces = dict[tuple[str, str], A2UISurfaceRecord]


class PluginTabError(RuntimeError):
    """A typed refusal of a tab request (HTTP ``status`` with ``reason``)."""

    def __init__(self, status: int, reason: str, message: str) -> None:
        self.status = status
        self.reason = reason
        super().__init__(message)


class PluginTabCancelled(PluginTabError):
    """An interrupted read says nothing about the availability of the tab."""


def _prepare_server(
    executor: Any, namespace: str, *, cancellation_checker: Callable[[], bool] | None = None
) -> None:
    """Start the tab's server the way a tool call does before the tab reads it.

    A page runs no turn, and its context starts a warm-up only when it is created, so a
    read could otherwise reach a server nothing prepared. On Windows that launches the
    ``uv`` / ``uvx`` build inside the fence, where it cannot run. Waiting for real
    preparation (not merely adopting cached tool definitions from ``tools.json``) also
    makes a read during a slow first start wait for provisioning and connection, not fail.
    """

    from clio_agent.gact.mcp_background_prepare import (  # noqa: PLC0415
        ensure_namespace_ready_for_call,
        failure_reason,
    )

    prepared = getattr(executor, "is_namespace_prepared", None)
    if callable(prepared) and prepared(namespace):
        return
    spec = (getattr(executor, "_clio_namespace_specs", None) or {}).get(namespace)
    if spec is None:
        return
    try:
        ensure_namespace_ready_for_call(
            executor, namespace, spec, cancellation_checker=cancellation_checker
        )
    except Exception as exc:  # noqa: BLE001 - surface typed tab failure
        if (
            isinstance(exc, (CancellationError, ConnectionClosing))
            and cancellation_checker
            and cancellation_checker()
        ):
            raise
        raise PluginTabError(
            503,
            SERVER_UNAVAILABLE,
            f"server {namespace!r} did not start: {failure_reason(namespace, exc)}",
        ) from exc


@dataclass
class _Refresh:
    """Coalesce updates within one open lifetime, never across a close."""

    running: bool = False
    again: bool = False


@dataclass
class _PendingAction:
    """One delivery shared by the requests still waiting for this click."""

    task: asyncio.Task[dict[str, Any]] = field(init=False)
    waiters: int = 0


@dataclass(frozen=True, eq=False)
class _Watch:
    """One claim on a listen stream, including while subscribe is in flight."""

    executor: Any
    key: tuple[str, str]
    proxy: Any

    @property
    def fleet(self) -> Any:
        return getattr(self.executor, "_async_executor", self.executor)

    def shares(self, other: _Watch) -> bool:
        return self.fleet is other.fleet and self.proxy is other.proxy and self.key == other.key


@dataclass
class TabState:
    """One open tab in one session."""

    session_id: str
    plugin: str
    tab: str
    declared: dict[str, Any]
    scope: ServerScope
    surfaces: Surfaces = field(default_factory=dict)
    revision: int = 0
    reason: str = ""
    detail: str = ""
    subscribed: bool = False
    #: Background subscription task scheduled on open so first paint does not wait on it.
    subscribe_task: asyncio.Task[Any] | None = None
    watch: _Watch | None = None
    #: Empty while provisional or after this source was withdrawn.
    opening_id: str = ""
    actions: dict[str, dict[str, Any] | _PendingAction] = field(default_factory=dict)
    #: The person's language when the tab was opened, so a pushed re-read keeps it.
    locale: str | None = None
    refresh: _Refresh = field(default_factory=_Refresh)

    @property
    def tab_id(self) -> str:
        return f"{self.plugin}/{self.tab}"

    @property
    def watch_key(self) -> tuple[str, str]:
        return (self.scope.namespace, str(self.declared["resource"]))

    def matches(self, declared: Mapping[str, Any]) -> bool:
        """Compare sources within a tab key, not display metadata or proxy identity."""
        return self.watch_key == (declared["server"], declared["resource"]) and (
            self.declared["placement"] == declared["placement"]
        )

    def live(self) -> list[A2UISurfaceRecord]:
        return [record for record in self.surfaces.values() if record.state != "deleted"]


def declared_tabs(app: Any, session_id: str) -> list[dict[str, Any]]:
    """The tabs of every plugin server the session's agent mounts, in mount order."""

    return [row for row, _ in _mounted_tabs(app, session_id)]


def _mounted_tabs(
    app: Any, session_id: str, *, pinned: bool = False
) -> Iterator[tuple[dict[str, Any], ServerScope]]:
    """Read the declaration and its server from the same resolution snapshot."""

    from clio_agent.gact.agents.prompt_basis import mounted_servers  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_RESOLUTION_KEY,
        SessionAgentUnavailable,
        pinned_resolution,
        session_resolution,
    )

    try:
        if pinned:
            # A late worker checks ownership without itself following plugin updates.
            session = app.state.sessions.get(session_id)
            digest = (session.metadata or {}).get(AGENT_RESOLUTION_KEY) if session else None
            if not digest:
                return
            resolution = pinned_resolution(app, digest)
        else:
            resolution = session_resolution(app, session_id)
        rows = mounted_servers(app, session_id, resolution)
    except SessionAgentUnavailable:
        return
    yield from server_tabs(rows)


def server_tabs(
    rows: Mapping[str, Any],
) -> Iterator[tuple[dict[str, Any], ServerScope]]:
    """The tabs the plugin servers ``rows`` declare, each with its server."""

    for namespace, row in rows.items():
        if not isinstance(row, Mapping) or not row.get("plugin"):
            continue
        scope = ServerScope.from_mount(str(namespace), row)
        plugin, host = scope.plugin, scope.host
        # A plugin's navigation page is a tab the host shows in its primary navigation.
        entries = [(tab, "tab") for tab in host.get("tabs") or ()]
        if host.get("navigation"):
            entries.append((host["navigation"], "primary"))
        for tab, placement in entries:
            declared = {
                "id": f"{plugin}/{tab['id']}",
                "plugin": plugin,
                "tab": str(tab["id"]),
                "title": str(tab.get("title") or tab["id"]),
                "titles": dict(tab.get("titles") or {}),
                "icon": str(tab.get("icon") or ""),
                "server": str(namespace),
                "resource": str(tab["resource"]),
                "placement": placement,
            }
            if host.get("title"):
                declared["plugin_title"] = str(host["title"])
            yield declared, scope


def tab_wire(declared: Mapping[str, Any], reason: str = "", detail: str = "") -> dict[str, Any]:
    keys = ("id", "plugin", "icon", "server", "resource")
    row = {key: declared[key] for key in keys}
    row["title"] = request_locale.localized(declared.get("titles"), str(declared["title"]))
    row["placement"] = declared.get("placement", "tab")
    if declared.get("plugin_title"):
        row["plugin_title"] = declared["plugin_title"]
    row["available"] = reason not in (SERVER_UNAVAILABLE, RESOURCE_FAILED)
    row["reason"] = reason
    if detail:
        row["detail"] = detail
    return row


def _contents(result: Any) -> list[Any]:
    from clio_agent.gact.mcp_apps import read_resource_result_to_wire  # noqa: PLC0415

    contents = read_resource_result_to_wire(result).get("contents")
    return list(contents) if isinstance(contents, list) else []


class PluginTabs:
    """Every open tab of one app, with its subscriptions."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._lock = threading.RLock()
        self._open: dict[TabKey, TabState] = {}
        self._failures: dict[TabKey, tuple[str, str]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._remove_listener: Any = None
        self._remove_drop_listener: Any = None

    # -- listing -----------------------------------------------------------------

    def list(self, session_id: str) -> list[dict[str, Any]]:
        """The conversation's tabs: those a server's resource fills, then the pages."""

        from clio_agent.gact.views.catalog import page_tabs  # noqa: PLC0415

        with self._lock:
            failures = dict(self._failures)
        rows = [
            tab_wire(tab, *failures.get((session_id, tab["plugin"], tab["tab"]), ("", "")))
            for tab in declared_tabs(self._app, session_id)
            if tab.get("placement", "tab") == "tab"
        ]
        return rows + [row.encode() for row in page_tabs(self._app, session_id)]

    def failure(self, session_id: str, plugin: str, tab: str) -> str:
        """Why the open tab's last read failed ("" when it did not)."""

        with self._lock:
            return self._failures.get((session_id, plugin, tab), ("", ""))[0]

    def failure_detail(self, session_id: str, plugin: str, tab: str) -> str:
        """The message of the open tab's last failed read ("" when it did not fail)."""

        with self._lock:
            return self._failures.get((session_id, plugin, tab), ("", ""))[1]

    def _binding(
        self, key: TabKey, *, pinned: bool = False
    ) -> tuple[dict[str, Any], ServerScope] | None:
        from clio_agent.gact.plugin_pages import page_context  # noqa: PLC0415

        session_id, plugin, tab = key
        for row, scope in _mounted_tabs(self._app, session_id, pinned=pinned):
            if row["plugin"] != plugin or row["tab"] != tab:
                continue
            # A navigation page opens only in its own host-owned context.
            primary = row.get("placement", "tab") != "tab"
            if not primary or page_context(self._app, session_id) == (plugin, tab):
                return row, scope
        return None

    def _mounted(self, state: TabState) -> bool:
        binding = self._binding((state.session_id, state.plugin, state.tab), pinned=True)
        return binding is not None and state.matches(binding[0])

    # -- events ------------------------------------------------------------------

    def _publish(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        from clio_agent.gact.plugin_pages import page_event  # noqa: PLC0415

        bus = getattr(self._app.state, "bus", None)
        if bus is not None:
            event_type, payload = page_event(self._app, session_id, event_type, payload)
            bus.publish(Event(type=event_type, session_id=session_id, payload=payload))

    def _publish_changes(
        self, state: TabState, before: Surfaces, after: Surfaces, *, refreshed: bool
    ) -> None:
        """Emit one event per surface change, then ``plugin_tab.refreshed`` for a re-read."""

        live_before = {key for key, row in before.items() if row.state != "deleted"}
        for key, record in after.items():
            old = before.get(key)
            if record.state == "deleted":
                if key in live_before:
                    state.revision += 1
                    self._publish(
                        state.session_id,
                        SURFACE_DELETED,
                        {"tab_id": state.tab_id, "revision": state.revision, "surface_id": key[1]},
                    )
                continue
            if old is not None and old.revision == record.revision and not refreshed:
                continue
            state.revision += 1
            self._publish(
                state.session_id,
                SURFACE_UPSERTED,
                {"tab_id": state.tab_id, "revision": state.revision, "surface": record.to_wire()},
            )
        for key in live_before - set(after):
            state.revision += 1
            self._publish(
                state.session_id,
                SURFACE_DELETED,
                {"tab_id": state.tab_id, "revision": state.revision, "surface_id": key[1]},
            )
        if refreshed:
            self._publish(
                state.session_id,
                REFRESHED,
                {
                    "tab_id": state.tab_id,
                    "revision": state.revision,
                    "surface_ids": [record.id for record in state.live()],
                },
            )

    def _unavailable(self, key: TabKey, reason: str, detail: str) -> None:
        with self._lock:
            self._failures[key] = (reason, detail)
        self._publish(
            key[0],
            UNAVAILABLE,
            {"tab_id": f"{key[1]}/{key[2]}", "reason": reason, "detail": detail},
        )

    # -- reading -----------------------------------------------------------------

    def _fold_contents(
        self, state: TabState, contents: builtins.list[Any]
    ) -> tuple[Surfaces, PayloadOutcome | None]:
        """Fold one read without publishing a refusal from an abandoned worker."""

        from clio_agent.gact.a2ui_catalogs import activation  # noqa: PLC0415

        surfaces: Surfaces = {}
        uri = str(state.declared["resource"])
        lifecycle = new_lifecycle()
        first = True
        for item in contents:
            if not is_a2ui_contents(item):
                continue
            outcome = PayloadOutcome(uri=str(item.get("uri") or uri))
            try:
                messages = payload_messages(item)
                if first and "createSurface" not in messages[0]:
                    raise ServerSurfaceRefusal(
                        "a2ui_validation_failed",
                        "a tab's first A2UI batch must start with createSurface",
                    )
                surfaces, _ = apply_batch(
                    surfaces,
                    state.session_id,
                    messages,
                    catalogs=activation.session_catalog_resolver(self._app, state.session_id),
                    producible=state.scope.producible,
                    owner=state.scope.owner,
                    part_id=lifecycle,
                )
            except ServerSurfaceRefusal as exc:
                outcome.reason, outcome.detail = exc.reason, exc.detail
            except A2UIValidationError as exc:
                refusal = refusal_of(exc)
                outcome.reason, outcome.detail = refusal.reason, refusal.detail
            if outcome.reason:
                return {}, outcome
            first = False
        return surfaces, None

    async def _read(
        self, state: TabState, *, on_server_ready: Callable[[], None] | None = None
    ) -> tuple[Surfaces, PayloadOutcome | None]:
        from clio_agent.gact import view_call_cancel  # noqa: PLC0415
        from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
        from clio_agent.gact.runtime.turn_cancellation_info import (  # noqa: PLC0415
            turn_cancelled_by_shutdown,
        )

        namespace, uri = state.watch_key
        locale = request_locale.current() or state.locale
        stopped = object()

        def shutting_down() -> bool:
            return getattr(
                self._app.state, "managed_shutdown_owner", None
            ) is not None or turn_cancelled_by_shutdown(self._app)

        def cancelled() -> bool:
            return view_call_cancel.requested() or shutting_down()

        def read(executor: Any) -> Any:
            # Leave only this waiter, not the shared preparation. Lifespan cleanup
            # runs after the HTTP drain, and readiness can race the last poll.
            if cancelled():
                return stopped
            try:
                _prepare_server(executor, namespace, cancellation_checker=cancelled)
            except (CancellationError, ConnectionClosing):
                return stopped
            if cancelled():
                return stopped
            if not self._mounted(state):
                raise PluginTabCancelled(409, SERVER_UNAVAILABLE, "Tab source changed before read")
            if on_server_ready is not None:
                on_server_ready()
            return executor.read_resource(namespace, uri)

        try:
            with request_locale.scope(locale):
                result = await _run_bound(self._app, state.session_id, read, join_host_start=True)
            if result is stopped:
                cause = "server_shutdown" if shutting_down() else "view_cancelled"
                raise PluginTabCancelled(
                    409, view_call_cancel.VIEW_CALL_CANCELLED, f"Tab read cancelled: {cause}"
                )
        except PluginTabError:
            raise
        except ValueError as exc:
            if "unknown MCP namespace" in str(exc):
                raise PluginTabError(503, SERVER_UNAVAILABLE, str(exc)) from exc
            raise PluginTabError(502, RESOURCE_FAILED, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - forwards: a failed read is the tab's typed state
            raise PluginTabError(502, RESOURCE_FAILED, f"{type(exc).__name__}: {exc}") from exc

        def fold() -> tuple[Surfaces, PayloadOutcome | None]:
            folded = self._fold_contents(state, _contents(result))
            if not self._mounted(state):
                raise PluginTabCancelled(409, SERVER_UNAVAILABLE, "Tab source changed during read")
            return folded

        return await run_off_loop(fold)

    def _publish_read_refusal(
        self, state: TabState, refusal: PayloadOutcome | None
    ) -> tuple[str, str]:
        if refusal is None:
            return "", ""
        publish_refusal(self._app, state.session_id, state.scope, tool="", outcome=refusal)
        return refusal.reason, refusal.detail

    def _holder(self, watch: _Watch) -> tuple[TabKey, TabState] | None:
        with self._lock:
            for key, state in self._open.items():
                if state.watch is not None and watch.shares(state.watch):
                    return key, state
        return None

    def _retire(self, watch: _Watch) -> None:
        """Release on the original fleet, not whichever one the session now borrows."""
        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        if self._holder(watch) is not None:
            return
        servers = getattr(watch.fleet, "_namespace_servers", None)
        if watch.proxy is not None and (
            not isinstance(servers, Mapping) or servers.get(watch.key[0]) is not watch.proxy
        ):
            return
        try:
            watch.executor.set_resource_subscription(*watch.key, subscribed=False)
        except (MCPError, OSError, RuntimeError, ValueError, LookupError):
            logger.warning(
                "resource watch release failed namespace=%s uri=%s", *watch.key, exc_info=True
            )
        # If another opening joined mid-unsubscribe, restore the watch in its own session.
        holder = self._holder(watch)
        loop = self._loop
        if holder is not None and loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._schedule_subscribe, *holder)

    # -- open, close, refresh ----------------------------------------------------

    def _replace_source(
        self, key: TabKey, old: TabState, binding: tuple[dict[str, Any], ServerScope] | None
    ) -> TabState:
        """Retire the opening under the lock. Keep an absent tab for a later re-add."""
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        old.opening_id = ""
        declared, scope = binding or (old.declared, old.scope)
        state = TabState(*key, declared, scope, revision=old.revision, locale=old.locale)
        if binding is not None:
            state.opening_id = new_lifecycle()
        self._open[key] = state
        self._publish_changes(state, old.surfaces, {}, refreshed=False)
        if old.subscribed and old.watch is not None:
            task = asyncio.create_task(run_off_loop(self._retire, old.watch))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return state

    async def open(
        self,
        session_id: str,
        plugin: str,
        tab: str,
        *,
        on_server_ready: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        self._ensure_listener()
        key: TabKey = (session_id, plugin, tab)
        binding = await run_off_loop(self._binding, key)
        if binding is None:
            from clio_agent.gact.views.catalog import page_tabs  # noqa: PLC0415

            pages = await run_off_loop(page_tabs, self._app, session_id)
            if any((row.plugin, row.view) == (plugin, tab) for row in pages):
                raise PluginTabError(
                    409,
                    "plugin_tab_is_page",
                    f"{plugin}/{tab} is a page of the plugin, not a server's resource. Open it "
                    "with POST /v1/workspaces/{workspace}/views/openings",
                )
            raise PluginTabError(
                404, "plugin_tab_not_found", f"no tab {plugin}/{tab} in this session"
            )
        declared, scope = binding
        # An open is provisional until its own read answers. Cancellation must not
        # install an unwatched tab, or change the locale/watch of a live sibling.
        with self._lock:
            previous = self._open.get(key)
            prior_opening = previous.opening_id if previous else ""
            state = TabState(*key, declared, scope, locale=previous.locale if previous else None)
        try:
            surfaces, refusal = await self._read(state, on_server_ready=on_server_ready)
        except PluginTabCancelled:
            raise
        except PluginTabError as exc:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                logger.exception(
                    "plugin_tab_read_failed_after_cancellation plugin=%s tab=%s", plugin, tab
                )
                raise asyncio.CancelledError from exc
            with self._lock:
                if self._open.get(key) is not previous:
                    raise
                self._unavailable(key, exc.reason, str(exc))
                # The records stay, so the tab's next read keeps their revisions rising.
                state = self._open.get(key) or state
                state.locale = request_locale.current() or state.locale
                state.reason, state.detail = exc.reason, str(exc)
            return {
                "tab": tab_wire(declared, reason=exc.reason, detail=str(exc)),
                "surfaces": [],
                "revision": state.revision,
            }
        with self._lock:
            # A live remount that answers after close still wins. If another open
            # already answered, use its current revisions and single subscription.
            current = self._open.get(key)
            if previous and previous.opening_id != prior_opening and previous.matches(declared):
                raise PluginTabCancelled(409, SERVER_UNAVAILABLE, "Tab source changed during open")
            if current is None:
                state.opening_id = new_lifecycle()
                self._open[key] = state
            elif not current.opening_id or not current.matches(declared):
                if current is not previous:
                    raise PluginTabCancelled(
                        409, SERVER_UNAVAILABLE, "Tab source changed during open"
                    )
                state = self._replace_source(key, current, binding)
            else:
                state = current
                state.declared, state.scope = binding
            reason, detail = self._publish_read_refusal(state, refusal)
            state.locale = request_locale.current() or state.locale
            self._failures.pop(key, None)
            surfaces = carry_revisions(state.surfaces, surfaces)
            state.surfaces, state.reason, state.detail = surfaces, reason, detail
            state.revision += 1
            need_subscribe = not state.subscribed and (
                state.subscribe_task is None or state.subscribe_task.done()
            )
        if need_subscribe:
            # Per tab, on the session's own bound executor: subscribe in the background
            # so the initial open response renders immediately without waiting on another
            # round-trip to the plugin server.
            self._schedule_subscribe(key, state)
        return {
            "tab": tab_wire(declared, reason=reason, detail=detail),
            "surfaces": [record.to_wire() for record in state.live()],
            "revision": state.revision,
        }

    async def _watch(self, key: TabKey, state: TabState) -> None:
        from mcp.shared.exceptions import MCPError  # noqa: PLC0415

        from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415

        def subscribe(executor: Any) -> None:
            method = getattr(executor, "set_resource_subscription", None)
            if method is None or not self._mounted(state):
                return
            inner = getattr(executor, "_async_executor", executor)
            servers = getattr(inner, "_namespace_servers", None)
            proxy = servers.get(state.scope.namespace) if isinstance(servers, Mapping) else None
            with self._lock:
                if self._open.get(key) is not state:
                    return
                # A sibling can close while this call is still waiting for the stream.
                previous = state.watch
                claim = state.watch = _Watch(executor, state.watch_key, proxy)
                state.subscribed = False
            held = False
            try:
                held = bool(method(*claim.key, subscribed=True))
            finally:
                # The worker can outlive its cancelled waiter. Only it knows when
                # a late subscription is ready to be released.
                with self._lock:
                    current = state.watch is claim and self._open.get(key) is state
                    if current:
                        state.subscribed = held
                        if not held:
                            state.watch = None
                if previous is not None and not previous.shares(claim):
                    self._retire(previous)
                if not current or not held:
                    self._retire(claim)

        try:
            await _run_bound(self._app, state.session_id, subscribe)
        except (MCPError, OSError, RuntimeError, ValueError, LookupError):
            # Without a subscription the tab still opens; it just isn't pushed changes.
            logger.warning(
                "resource subscribe failed namespace=%s uri=%s", *state.watch_key, exc_info=True
            )
        finally:
            with self._lock:
                if state.subscribe_task is asyncio.current_task():
                    state.subscribe_task = None

    def _schedule_subscribe(self, key: TabKey, state: TabState) -> None:
        with self._lock:
            if self._open.get(key) is not state:
                return
            task = asyncio.create_task(
                self._watch(key, state), name=f"clio-tab-subscribe-{state.tab_id}"
            )
            state.subscribe_task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self, session_id: str, plugin: str, tab: str) -> dict[str, Any]:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        key: TabKey = (session_id, plugin, tab)
        with self._lock:
            state = self._open.pop(key, None)
            self._failures.pop(key, None)
        if state is not None and state.subscribed and state.watch is not None:
            await run_off_loop(self._retire, state.watch)
        return {"closed": True}

    async def refresh(self, key: TabKey, *, expected: _Refresh | None = None) -> None:
        """Re-read one open tab and replace its surfaces; coalesces overlapping updates."""

        with self._lock:
            state = self._open.get(key)
            if (
                state is None
                or not state.opening_id
                or (expected is not None and state.refresh is not expected)
            ):
                return
            refresh = state.refresh
            if refresh.running:
                refresh.again = True
                return
            refresh.running = True
        result: tuple[Surfaces, PayloadOutcome | None] | PluginTabError
        try:
            while True:
                try:
                    result = await self._read(state)
                except PluginTabError as exc:
                    result = exc
                with self._lock:
                    if self._open.get(key) is not state or state.refresh is not refresh:
                        return
                    if isinstance(result, PluginTabCancelled):
                        refresh.running = refresh.again = False
                        return
                    if isinstance(result, PluginTabError):
                        self._unavailable(key, result.reason, str(result))
                    else:
                        surfaces, refusal = result
                        reason, detail = self._publish_read_refusal(state, refusal)
                        self._failures.pop(key, None)
                        before = state.surfaces
                        surfaces = carry_revisions(before, surfaces)
                        state.surfaces, state.reason, state.detail = surfaces, reason, detail
                        self._publish_changes(state, before, surfaces, refreshed=True)
                    if not refresh.again:
                        refresh.running = False
                        return
                    refresh.again = False
        except BaseException:
            with self._lock:
                refresh.running = refresh.again = False
            raise

    def _on_updated(self, namespace: str, uri: str) -> None:
        """A ``notifications/resources/updated`` (on the client's loop): hand off only."""

        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._lock:
            updates = [
                (key, state.refresh)
                for key, state in self._open.items()
                if state.opening_id and state.watch_key == (namespace, uri)
            ]
        if updates:
            loop.call_soon_threadsafe(self._start_refreshes, updates)
            # What the server reaches may have changed with what it shows.
            refresh_soon(self._app, namespace, loop)

    def _start_refreshes(self, updates: builtins.list[tuple[TabKey, _Refresh]]) -> None:
        for key, refresh in updates:
            task = asyncio.ensure_future(self.refresh(key, expected=refresh))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _on_proxies_dropped(self, root: str, proxies: tuple[Any, ...], reason: str) -> None:
        """A fleet stopped routing to ``proxies`` (on the dropping thread): hand off only.

        A tab watching one of them lost its watch with that server. A remount (a changed
        configuration or plugin, a rebound connector, a restart) watches the server
        mounted now; a reap only forgets the watch, and the tab's next ``open`` starts it.
        """

        del root
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._lock:
            keys = [
                key
                for key, state in self._open.items()
                if state.watch is not None and any(state.watch.proxy is proxy for proxy in proxies)
            ]
            for key in keys:
                self._open[key].subscribed = False
                self._open[key].watch = None
        if not keys:
            return
        if reason in REMOUNT_REASONS:
            to_rebind = keys
        else:
            from clio_agent.gact import plugin_page_fleet  # noqa: PLC0415

            to_rebind = [
                key
                for key in keys
                if plugin_page_fleet.should_rebind_on_drop(self._app, key[0], key[1], key[2])
            ]
        if to_rebind:
            loop.call_soon_threadsafe(self._start_rebinds, to_rebind)

    def watching_proxy(self, key: TabKey, proxy: Any) -> bool:
        """Whether open tab ``key`` is currently watching ``proxy``."""

        with self._lock:
            state = self._open.get(key)
            return state is not None and state.watch is not None and state.watch.proxy is proxy

    def session_agent_changed(self, session_id: str) -> None:
        """The session's agent changed: watch each open tab's server as mounted now."""

        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._lock:
            keys = [key for key in self._open if key[0] == session_id]
        if keys:
            loop.call_soon_threadsafe(self._start_rebinds, keys)

    def _start_rebinds(self, keys: builtins.list[TabKey]) -> None:
        for key in keys:
            task = asyncio.ensure_future(self.rebind(key))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def rebind(self, key: TabKey) -> None:
        """Subscribe an open tab on the session's current executor, then re-read it."""

        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        with self._lock:
            state = self._open.get(key)
            if state is None:
                return
            refresh = state.refresh
        # A namespace may now belong to another plugin. Resolve by the declared tab.
        binding = await run_off_loop(self._binding, key)
        with self._lock:
            if self._open.get(key) is not state or state.refresh is not refresh:
                return
            if binding is None:
                if state.opening_id:
                    self._replace_source(key, state, None)
                    self._unavailable(
                        key, SERVER_UNAVAILABLE, f"Tab {state.tab_id} is no longer mounted"
                    )
                return
            if not state.opening_id or not state.matches(binding[0]):
                state = self._replace_source(key, state, binding)
                refresh = state.refresh
            else:
                state.declared, state.scope = binding
        await self._watch(key, state)
        await self.refresh(key, expected=refresh)

    def _ensure_listener(self) -> None:
        from clio_agent.tools.mcp_resource_updates import add_listener  # noqa: PLC0415

        self._loop = asyncio.get_running_loop()
        if self._remove_listener is None:
            ref = weakref.ref(self)
            remove: list[Any] = []

            def listener(namespace: str, uri: str) -> None:
                tabs = ref()
                if tabs is None:
                    if remove:
                        remove.pop()()
                    return
                tabs._on_updated(namespace, uri)

            self._remove_listener = add_listener(listener)
            remove.append(self._remove_listener)
        if self._remove_drop_listener is None:
            ref_drop = weakref.ref(self)
            remove_drop: list[Any] = []

            def dropped(root: str, proxies: tuple[Any, ...], reason: str) -> None:
                tabs = ref_drop()
                if tabs is None:
                    if remove_drop:
                        remove_drop.pop()()
                    return
                tabs._on_proxies_dropped(root, proxies, reason)

            self._remove_drop_listener = fleet_close_listeners.listen(dropped)
            remove_drop.append(self._remove_drop_listener)

    def shutdown(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        if self._remove_drop_listener is not None:
            self._remove_drop_listener()
            self._remove_drop_listener = None
        for task in list(self._tasks):
            task.cancel()
        with self._lock:
            self._open.clear()

    # -- actions -----------------------------------------------------------------

    def _apply_result(
        self,
        key: TabKey,
        opening: str,
        raw_result: Any,
        *,
        still_pending: Callable[[], bool] | None = None,
    ) -> builtins.list[PayloadOutcome] | None:
        """Apply a server result's A2UI to the tab (HS2 for tab surfaces)."""

        from clio_agent.gact.a2ui_catalogs import activation  # noqa: PLC0415

        resources = a2ui_resources(result_blocks(raw_result))
        if not resources:
            return None

        def current() -> TabState | None:
            state = self._open.get(key)
            if state is None or state.opening_id != opening:
                return None
            return state if still_pending is None or still_pending() else None

        with self._lock:
            target = current()
        if target is None or not self._mounted(target):
            return None
        lifecycle = new_lifecycle()
        outcomes: list[PayloadOutcome] = []
        for resource in resources:
            outcome = PayloadOutcome(uri=str(getattr(resource, "uri", "") or ""))
            try:
                messages = payload_messages(resource)
                with self._lock:
                    state = current()
                    if state is None:
                        return outcomes or None
                    before = state.surfaces
                    after, applied = apply_batch(
                        before,
                        state.session_id,
                        messages,
                        catalogs=activation.session_catalog_resolver(self._app, state.session_id),
                        producible=state.scope.producible,
                        owner=state.scope.owner,
                        part_id=lifecycle,
                    )
                    state.surfaces = after
                    touched = {(state.session_id, surface_id) for _, surface_id, _ in applied}
                    self._publish_changes(
                        state,
                        {k: v for k, v in before.items() if k in touched},
                        {k: v for k, v in after.items() if k in touched},
                        refreshed=False,
                    )
                outcome.surface_ids = list(
                    dict.fromkeys(surface_id for _, surface_id, _ in applied)
                )
            except ServerSurfaceRefusal as exc:
                outcome.reason, outcome.detail = exc.reason, exc.detail
            except A2UIValidationError as exc:
                refusal = refusal_of(exc)
                outcome.reason, outcome.detail = refusal.reason, refusal.detail
            if outcome.reason:
                with self._lock:
                    state = current()
                    if state is None:
                        return outcomes or None
                    publish_refusal(
                        self._app, state.session_id, state.scope, tool="", outcome=outcome
                    )
            outcomes.append(outcome)
        return outcomes

    async def action(
        self, session_id: str, plugin: str, tab: str, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Deliver one action on a tab surface to the tab's server."""

        from clio_agent.gact.a2ui_actions.record import (  # noqa: PLC0415
            compute_idempotency_key,
            new_record_id,
        )
        from clio_agent.gact.a2ui_catalogs import activation  # noqa: PLC0415
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
        from clio_agent.gact.view_call_cancel import report_late_failure  # noqa: PLC0415
        from clio_agent.gact.view_call_ledger import tab_action  # noqa: PLC0415

        key: TabKey = (session_id, plugin, tab)
        if set(body) - {"message", "correlation", "metadata"}:
            raise PluginTabError(
                422, "validation_error", "A2UI action body contains unknown fields"
            )
        message = body.get("message")
        if not isinstance(message, Mapping):
            raise PluginTabError(422, "validation_error", "A2UI action message is required")
        raw_action = message.get("action")
        surface_id = str(raw_action.get("surfaceId") or "") if isinstance(raw_action, dict) else ""
        with self._lock:
            known = key in self._open
        if not known:
            # The client acts on a tab it shows, so the host lost the open record (a close
            # that raced the client's reopen, or a restart): read the tab again first.
            await self.open(session_id, plugin, tab)
        with self._lock:
            state = self._open.get(key)
            if state is None or not state.opening_id:
                reason = self.failure(session_id, plugin, tab)
                if reason:
                    raise PluginTabError(409, reason, f"tab {plugin}/{tab} is unavailable")
                raise PluginTabError(404, "plugin_tab_not_open", f"tab {plugin}/{tab} is not open")
            surface = state.surfaces.get((session_id, surface_id))
            opening, actions = state.opening_id, state.actions
        if surface is None or surface.state == "deleted":
            raise PluginTabError(404, "not_found", f"A2UI surface not found: {surface_id}")

        def require_current(mounted: bool) -> None:
            if not mounted or self._open.get(key) is not state:
                raise PluginTabError(409, SERVER_UNAVAILABLE, f"Tab {plugin}/{tab} source changed")

        try:
            action = validate_client_action(
                message,
                surface_id=surface_id,
                catalog_entry=activation.session_catalog_resolver(self._app, session_id).get(
                    surface.catalog_id
                ),
            )
        except A2UIValidationError as exc:
            raise PluginTabError(422, "a2ui_validation_failed", str(exc)) from exc
        name = str(action["name"])
        context = dict(action.get("context") or {})
        idempotency_key = compute_idempotency_key(
            surface_id,
            str(action.get("sourceComponentId") or ""),
            str(action.get("timestamp") or ""),
            context,
        )

        async def deliver(owner: _PendingAction) -> dict[str, Any]:
            def still_pending() -> bool:
                return actions.get(idempotency_key) is owner

            def check_source() -> None:
                # The pin can change before rebind runs, even while tools/list waits.
                mounted = self._mounted(state)
                with self._lock:
                    if not still_pending():
                        raise asyncio.CancelledError
                    require_current(mounted)

            action_id = new_record_id()
            provider = login_provider(name)
            if provider:
                result: dict[str, Any] = {
                    "name": name,
                    "status": "accepted",
                    "action_id": action_id,
                    "state": "consumed",
                    "delivery": "client_ui",
                    "destination": "client",
                    "provider": provider,
                    "context": login_context(self._app, session_id),
                }
            else:
                await egress_declared.approve_click(self._app, session_id, state, surface, action)
                await run_off_loop(check_source)
                with tab_action(opening):
                    outcome = await deliver_server_action(
                        self._app,
                        session_id,
                        state.scope,
                        name,
                        context,
                        before_call=check_source,
                        apply=lambda raw: self._apply_result(
                            key, opening, raw, still_pending=still_pending
                        ),
                        place="page" if state.declared.get("placement") == "primary" else "tab",
                        place_title=request_locale.localized(
                            state.declared.get("titles"),
                            str(state.declared.get("title") or ""),
                            state.locale,
                        ),
                    )
                result = outcome.wire(action_id)
            # A cancellation during the instruction refresh must not replay the click.
            with self._lock:
                if not still_pending():
                    raise asyncio.CancelledError
                if self._open.get(key) is not state:
                    return result
                actions[idempotency_key] = dict(result)
            if not provider and await run_off_loop(self._mounted, state):
                await refresh_server(self._app, state.scope.namespace)
            return result

        mounted = await run_off_loop(self._mounted, state)
        with self._lock:
            require_current(mounted)
            pending = actions.get(idempotency_key)
            if isinstance(pending, dict):
                return dict(pending)
            if pending is None:
                pending = _PendingAction()
                actions[idempotency_key] = pending
                pending.task = asyncio.create_task(deliver(pending))
                self._tasks.add(pending.task)
                pending.task.add_done_callback(self._tasks.discard)
            pending.waiters += 1
        try:
            # A cancelled waiter must neither cancel a sibling's delivery nor
            # leave a shield reporting its eventual exception as unhandled.
            await asyncio.wait({pending.task})
            return dict(pending.task.result())
        except asyncio.CancelledError:
            if pending.waiters == 1:
                pending.task.add_done_callback(report_late_failure)
            raise
        except ServerActionError as exc:
            raise PluginTabError(exc.status, exc.reason, str(exc)) from exc
        finally:
            with self._lock:
                pending.waiters -= 1
                if not pending.waiters and actions.get(idempotency_key) is pending:
                    del actions[idempotency_key]
            if not pending.waiters and pending.task.cancel():
                await asyncio.wait({pending.task})

    def apply_task_result(self, session_id: str, opening: str, result: Any) -> None:
        """Apply a terminal result only to the opening that submitted its task."""

        with self._lock:
            for key, state in self._open.items():
                if key[0] == session_id and opening and state.opening_id == opening:
                    break
            else:
                return
        if self._mounted(state):
            self._apply_result(key, opening, result)
            refresh_soon(self._app, state.scope.namespace, self._loop)


def plugin_tabs(app: Any) -> PluginTabs:
    """The app's tab registry, created on first use."""

    tabs = getattr(app.state, "plugin_tabs", None)
    if not isinstance(tabs, PluginTabs):
        tabs = PluginTabs(app)
        app.state.plugin_tabs = tabs
    return tabs


def apply_task_result(app: Any, session_id: str, opening: str, result: Any) -> None:
    """Route a task's terminal result to the tab whose action started it."""

    tabs = getattr(app.state, "plugin_tabs", None)
    if isinstance(tabs, PluginTabs):
        tabs.apply_task_result(session_id, opening, result)


def session_agent_changed(app: Any, session_id: str) -> None:
    """Re-watch the session's open tabs after its agent (and so its servers) changed."""

    tabs = getattr(app.state, "plugin_tabs", None)
    if isinstance(tabs, PluginTabs):
        tabs.session_agent_changed(session_id)


__all__ = [
    "REFRESHED",
    "RESOURCE_FAILED",
    "SERVER_UNAVAILABLE",
    "SURFACE_DELETED",
    "SURFACE_UPSERTED",
    "UNAVAILABLE",
    "PluginTabCancelled",
    "PluginTabError",
    "PluginTabs",
    "TabState",
    "apply_task_result",
    "session_agent_changed",
    "declared_tabs",
    "plugin_tabs",
]
