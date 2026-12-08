"""A view whose server stopped is not live: its card offers Reopen (MA19).

A view is drawn by the MCP server whose tool opened it, and a view with a live service
(MA23) talks to a port that server opened. That server lives in its conversation's
workspace fleet. A conversation someone views keeps its fleet (``view_fleet``); once
nobody has viewed it for ``tools.mcp.workspace_ttl_s`` the reaper
(:mod:`clio_agent.tools.reaper`) closes the fleet, and a configuration change, a
write-root grant or the LRU cap can close it too. A pinned view then pointed at a
stopped server, and showing it mounted a dead service (seen live:
``service_unreachable`` and the proxy's error under a "Ready" header).

* :func:`admitted` stamps a new record with the fleet whose server opened it (a weak
  reference to the executor).
* :func:`server_stopped` tells the registry that fleet was closed: the registry drops
  the record with the typed reason :data:`MCP_APP_SERVER_STOPPED` and tells the
  session's UI (``mcp_app_closed``), so the card and the tab show the app ended and
  offer Reopen, which replays the opening call and starts the server again.
* :func:`watch_views` has the registry sweep where a server stops (a connector rebind,
  a heal, a fleet close), so the view's tools leave the agent's list and a call waiting
  on the view is answered not-open at once. A rebind does not move an open view to the
  new server: its service, if any, belongs to the old process, and replaying the
  opening call is the person's Reopen, not the host's.

An open view with a live service holds its fleet, on screen or not
(:func:`watch_views` registers it with
:func:`~clio_agent.tools.fleet_close_listeners.hold_views`): the reaper's idle TTL and LRU
cap leave the fleet resident, and a restart (a write-root grant, a plugin update) waits
until the view closes. Closing the server would end the service and the picture the
person watches, and Reopen cannot bring back what the service had attached to (seen live:
a turn's end reaped an idle fleet and its ParaView front lost the solver's pvserver). The
hold ends when the view closes, expires (MA6) or its server stops. A view without a
service replays on Reopen with nothing lost, so it does not hold the fleet.
"""

from __future__ import annotations

import logging
import weakref
from typing import Any

logger = logging.getLogger(__name__)

MCP_APP_SERVER_STOPPED = "mcp_app_server_stopped"
#: How long the reaper's view probe waits for the registry before it keeps the fleet.
_PROBE_LOCK_TIMEOUT_S = 0.5

__all__ = [
    "MCP_APP_SERVER_STOPPED",
    "admitted",
    "drawing_fleet",
    "server_stopped",
    "views_left",
    "watch_views",
]


def _canonical_root(app: Any, sid: str) -> str:
    """The key of the fleet serving ``sid``: its workspace root and, when the
    conversation has a fleet of its own, its variant (CV-D3). "" is the default executor."""
    from clio_agent.gact.connector_values import session_fleet_variant  # noqa: PLC0415
    from clio_agent.gact.view_fleet import _fleet_root  # noqa: PLC0415
    from clio_agent.tools.fleet_key import fleet_key  # noqa: PLC0415
    from clio_agent.tools.workspace_root import canonical_workspace_root  # noqa: PLC0415

    root = canonical_workspace_root(_fleet_root(app, sid))
    return fleet_key(root, session_fleet_variant(app, sid, root))


def _current_fleet(app: Any, sid: str) -> Any:
    """The resident executor serving ``sid`` now, without building one."""
    from clio_agent.gact.tool_host import fleet_host  # noqa: PLC0415

    agent = fleet_host(app)
    if agent is None:
        return None
    root = _canonical_root(app, sid)
    state = getattr(agent, "_workspace_state", None)
    if root and callable(state):
        lock, executors, _leases = state()
        with lock:
            return executors.get(root)
    return getattr(agent, "tool_executor", None)


def _inner(fleet: Any) -> Any:
    return getattr(fleet, "_async_executor", fleet)


def admitted(app: Any, record: Any) -> None:
    """Stamp ``record`` with the fleet whose server opened it, and that server's start."""
    from clio_agent.tools.namespace_instances import generation  # noqa: PLC0415

    try:
        fleet = _current_fleet(app, record.session_id)
        record.fleet = weakref.ref(fleet) if fleet is not None else None
    except TypeError:  # an executor that cannot be weakly referenced: liveness unknown
        record.fleet = None
        return
    if fleet is not None:
        record.instance_generation = generation(
            fleet, getattr(record, "source_namespace", None) or ""
        )


def server_stopped(record: Any) -> bool:
    """Whether the server that opened ``record`` stopped: its fleet closed, or the fleet
    stopped that namespace's server since. MI1 keeps one server per connector per folder,
    except that a superseded one stays alive while views it drew are open."""
    from clio_agent.tools.namespace_instances import generation  # noqa: PLC0415

    ref = getattr(record, "fleet", None)
    if ref is None:
        return False  # not stamped: nothing known, never dropped on a guess
    fleet = ref()
    if fleet is None or bool(getattr(fleet, "closed", False)):
        return True
    stamped = getattr(record, "instance_generation", 0)
    return generation(fleet, getattr(record, "source_namespace", None) or "") != stamped


def watch_views(registry: Any) -> None:
    """Tell the tools layer which namespaces' servers draw open views (MI1), and sweep
    the registry where one stops.

    A route heal does not replace a server whose views are open; it is retried once
    they close. Registered once per registry, for its lifetime.
    """
    from clio_agent.tools import fleet_close_listeners, namespace_instances  # noqa: PLC0415

    ref = weakref.ref(registry)
    remove: list[Any] = []

    def drawn(executor: Any, namespace: str) -> list[Any] | None:
        current = ref()
        if current is None:
            for undo in remove:
                undo()
            return None
        with current._lock:
            records = (
                *current._records.values(),
                *current._cleanup_records.values(),
                *current._closing_records.values(),  # its cleanup call still needs the server
            )
        found = []
        for record in records:
            fleet = record.fleet() if record.fleet is not None else None
            if (
                fleet is not None
                and record.source_namespace == namespace
                and _inner(fleet) is executor
                and not server_stopped(record)
            ):
                found.append(record)
        return found

    def open_views(executor: Any, namespace: str) -> str:
        return "open_views" if drawn(executor, namespace) else ""

    def view_labels(executor: Any, namespace: str) -> list[str]:
        return [
            f"{record.tool_name} view {record.app_instance_id} (conversation {record.session_id})"
            for record in drawn(executor, namespace) or ()
        ]

    remove.append(namespace_instances.add_in_use_probe(open_views))
    remove.append(namespace_instances.add_view_namer(view_labels))

    def live_views(executor: Any) -> list[str]:
        # The reaper asks under the workspace lock; a close path holding the registry
        # lock may want that lock, so this one never waits long (it raises instead,
        # and the reaper keeps the fleet).
        current = ref()
        if current is None:
            return []
        if not current._lock.acquire(timeout=_PROBE_LOCK_TIMEOUT_S):
            raise TimeoutError("mcp_app_registry_busy")
        try:
            records = tuple(current._records.values())
        finally:
            current._lock.release()
        inner = _inner(executor)
        return [
            f"{record.tool_name} view {record.app_instance_id} (conversation {record.session_id})"
            for record in records
            if record.service is not None
            and record.fleet is not None
            and (fleet := record.fleet()) is not None
            and _inner(fleet) is inner
            and not server_stopped(record)
        ]

    remove.append(fleet_close_listeners.hold_views(live_views))

    def stopped(*_args: Any) -> None:
        # Where a server stops (a rebind, a heal, a fleet close), the views it drew close
        # at once: their tools leave the agent's list and waiting calls are answered.
        current = ref()
        if current is not None:
            current.sweep()

    remove.append(namespace_instances.add_stop_listener(stopped))
    remove.append(fleet_close_listeners.listen(stopped))


def views_left() -> None:
    """A view left the registry: stop superseded servers that no longer draw one."""
    from clio_agent.tools import namespace_instances  # noqa: PLC0415

    try:
        namespace_instances.retire_superseded()
    except Exception:  # noqa: BLE001 - typed; a retirement never blocks a close
        logger.exception("mcp_namespace_retire_failed")


def drawing_fleet(record: Any) -> Any:
    """The live fleet whose server drew ``record`` (``None`` when it is gone).

    A view's own calls go there, so a view drawn before its conversation moved to
    another fleet (a connector value change) keeps talking to the server that drew it.
    """

    ref = getattr(record, "fleet", None)
    fleet = ref() if ref is not None else None
    if fleet is None or server_stopped(record):
        return None
    return fleet
