"""Tell the application which namespace proxies a workspace fleet stopped routing to.

A call through a fleet's namespace proxy is made on a connection the application keeps
beyond the turn (``gact.external_task_connections``, keyed by the proxy). That retained
connection holds the proxy's server process open, so a fleet the reaper closed, or a
namespace a connector change rebound to a new proxy, would leave its server running
with nothing able to reach it (CV-N2: an idle ParaView front outliving its fleet). The
places that drop proxies call :func:`proxies_dropped`; the application listens with
:func:`listen` and retires the connections to them (typed
``external_mcp_connection_fleet_closed``).

The other way round, a retained connection can still carry work the server accepted
(an MCP task it is running, or a call waiting on its reply) after every turn ended. The
fleet is then in use even though no call runs through it, and closing it would kill the
process doing that work. The application says so with :func:`hold`, and the reaper asks
:func:`fleet_held` before it treats a fleet as idle.

An open view whose live service a fleet's server runs (MA23: a ParaView front feeding
the picture the person watches) holds the fleet too, on screen or not. Closing the
server ends the service, and the picture with it. Reopen replays the opening call but
cannot bring back what the service had attached to. The application registers the
views it holds with :func:`hold_views`.

A restart is different: it replaces the fleet's servers rather than freeing them, and an
accepted task carries across it (the stopped connection's tasks are reattached on the new
server through its ``tasks/get``; nothing is resubmitted). So :func:`fleet_hold` says what
holds a fleet: :data:`HOLD_TASKS` (accepted tasks only) lets a pending restart go at the
next idle point, while :data:`HOLD_CALLS` (a call waiting on its reply) still defers it. A
relay job or a live view's forward runs for hours; it must not keep a pinned update from
reaching the conversation for that long. :data:`HOLD_VIEWS` defers a restart as well: a
live service does not carry across one, so the update waits until the view closes.

This module only carries the notice; it owns no connection.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from typing import Any

from clio_agent.errors import ClioError
from clio_agent.runtime import trace

#: ``listener(root, proxies, reason)``; called on the thread that dropped them.
Listener = Callable[[str, tuple[Any, ...], str], None]

#: Accepted tasks hold the fleet; they carry across a restart.
HOLD_TASKS = "tasks"
#: A call waits on its reply on a kept connection (or a holder cannot say): a restart waits.
HOLD_CALLS = "calls"
#: An open view's live service runs on the fleet's server: a restart waits too.
HOLD_VIEWS = "views"

#: ``holder(proxies)``: what accepted work still runs on a connection to one of them:
#: ``""`` none, :data:`HOLD_TASKS` or :data:`HOLD_CALLS` (``True`` counts as calls).
Holder = Callable[[tuple[Any, ...]], bool | str]
#: ``probe(executor)``: labels of the open views whose live service the fleet runs.
ViewProbe = Callable[[Any], list[str]]

#: What a failing holder or view probe raises; the fleet then counts as held (typed).
_PROBE_FAILURES = (
    AttributeError,
    ClioError,
    LookupError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
)

_LOCK = threading.Lock()
_LISTENERS: list[Listener] = []
_HOLDERS: list[Holder] = []
_VIEW_PROBES: list[ViewProbe] = []


def hold(holder: Holder) -> Callable[[], None]:
    """Register ``holder``; return the function that removes it."""

    with _LOCK:
        _HOLDERS.append(holder)

    def remove() -> None:
        with _LOCK:
            if holder in _HOLDERS:
                _HOLDERS.remove(holder)

    return remove


def hold_views(probe: ViewProbe) -> Callable[[], None]:
    """Register a view ``probe``; return the function that removes it."""

    with _LOCK:
        _VIEW_PROBES.append(probe)

    def remove() -> None:
        with _LOCK:
            if probe in _VIEW_PROBES:
                _VIEW_PROBES.remove(probe)

    return remove


def fleet_held(executor: Any) -> bool:
    """Whether accepted work or an open live view still holds a fleet."""

    return bool(fleet_hold(executor))


def held_views(executor: Any) -> list[str]:
    """Labels of the open views whose live service ``executor``'s servers run.

    A probe that fails cannot prove no view is open; it raises to the caller, which
    counts the fleet as held.
    """

    with _LOCK:
        probes = tuple(_VIEW_PROBES)
    labels: list[str] = []
    for probe in probes:
        labels.extend(probe(executor))
    return labels


def fleet_hold(executor: Any) -> str:
    """What holds a fleet: ``""``, :data:`HOLD_TASKS`, :data:`HOLD_VIEWS` or :data:`HOLD_CALLS`.

    Called on the reaper's thread. A holder or view probe that fails cannot prove the
    fleet idle, so the fleet counts as held by calls (typed).
    """

    proxies = fleet_proxies(executor)
    with _LOCK:
        holders = tuple(_HOLDERS) if proxies else ()
    hold = ""
    for holder in holders:
        try:
            found = holder(proxies)
        except _PROBE_FAILURES as exc:  # can't prove idle: keep the fleet
            trace.event("TOOLS", "fleet_hold_probe_failed error=%s", type(exc).__name__)
            return HOLD_CALLS
        if found is True or found == HOLD_CALLS:
            return HOLD_CALLS
        if found:
            hold = HOLD_TASKS
    try:
        views = held_views(executor)
    except _PROBE_FAILURES as exc:  # can't prove no view is open: keep the fleet
        trace.event("TOOLS", "fleet_view_probe_failed error=%s", type(exc).__name__)
        return HOLD_CALLS
    return HOLD_VIEWS if views else hold


def listen(listener: Listener) -> Callable[[], None]:
    """Register ``listener``; return the function that removes it."""

    with _LOCK:
        _LISTENERS.append(listener)

    def remove() -> None:
        with _LOCK:
            if listener in _LISTENERS:
                _LISTENERS.remove(listener)

    return remove


def fleet_proxies(executor: Any) -> tuple[Any, ...]:
    """The namespace proxies a fleet executor routes to."""

    inner = getattr(executor, "_async_executor", executor)
    servers = getattr(inner, "_namespace_servers", None)
    return tuple(servers.values()) if isinstance(servers, dict) else ()


def proxies_dropped(root: str, proxies: Iterable[Any], reason: str, *, by: Any = None) -> None:
    """Notify every listener that ``proxies`` of fleet ``root`` are no longer routed to.

    With ``by`` (the executor that dropped them), a proxy another open fleet still
    routes to is left out: that fleet shares its server (MI1) and keeps it.
    """

    dropped = tuple(proxy for proxy in proxies if proxy is not None)
    if by is not None:
        from clio_agent.tools import namespace_instances  # noqa: PLC0415

        dropped = namespace_instances.unshared(dropped, by)
    if not dropped:
        return
    with _LOCK:
        listeners = tuple(_LISTENERS)
    for listener in listeners:
        try:
            listener(root, dropped, reason)
        except RuntimeError as exc:  # its loop closed while scheduling: never breaks a close
            trace.event(
                "TOOLS",
                "fleet_close_listener_failed root=%s reason=%s error=%s",
                root,
                reason,
                type(exc).__name__,
            )


def fleet_closed(root: str, executor: Any, reason: str) -> None:
    """:func:`proxies_dropped` for every proxy of a fleet that was just closed."""

    proxies_dropped(root, fleet_proxies(executor), reason, by=executor)
