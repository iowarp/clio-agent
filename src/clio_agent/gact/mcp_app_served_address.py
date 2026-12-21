"""Served addresses in a view's saved call, taken fresh from their service on reopen.

A relay ``serve`` publishes a running service's ports on the desktop as loopback
addresses (``127.0.0.1:<port>``, and port URLs in its ``_meta``). A view opened
on such a service, a ParaView view on a served pvserver for one, carries the
address in its opening call, and the saved call (:mod:`.mcp_app_calls`) keeps it.
The address belongs to the forward, not the service: when the relay agent
restarts and the forward cannot bind its old port again, relay picks a new one;
and on a fence that publishes the server's loopback ports, the host port CLIO
published it on is kept across CLIO restarts only while it is free
(:mod:`clio_agent.runtime.fence_loopback_ports`), else a new one is published.
A reopen that replays the saved address then dials a dead port.

So CLIO remembers where each served address came from. Every successful tool
result is offered to :func:`note`. A result is a served endpoint when it carries
the operation id in ``_meta["ai.iowarp.relay/operation"]`` and the operation view
as its structured content. Each of its port addresses, and the ``host:port`` of
each port URL in ``_meta["ai.iowarp.relay/service"]``, is kept in a bounded
ledger with the server that served it, the operation and the port's name.

When a view's opening call is saved, :func:`provenance` lists the ledger's
addresses its arguments contain. On reopen, :func:`resolve` asks the same server
for the operation's current state with its ``describe(job=<operation>)`` read
tool, and puts the port's current address in place of the saved one. Nothing
else in the arguments changes, so a ParaView view keeps its scene. The answer is
noted too, so the reopened view's own saved call carries provenance again.

This is the viewer side for any MCP App, and every link relay carries a port on
(ssh, stcp, xtcp): relay's ``describe`` refreshes the forward whichever it is.
A served address that cannot be resolved fails the reopen with the typed reason
``served_address_unavailable`` rather than dialling the saved one. A view saved
before its service was noted (CLIO restarted in between) has no provenance and
replays its call as saved.

The ledger also says what an address stands for, the same whichever port its
forward holds: :func:`stable_arguments` reads each as
``served:<server>/<site>/<operation>/<port>``. A person's allow of a view is kept
by that identity (:mod:`.mcp_app_view_grants`), so a reopen on a moved address is
not asked about again.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)

OPERATION_META = "ai.iowarp.relay/operation"
SERVICE_META = "ai.iowarp.relay/service"
#: The served-endpoint server's read tool that refreshes one operation.
DESCRIBE_TOOL = "describe"
#: Operation states after which a service has no endpoint (relay's final states).
FINAL_STATES = frozenset({"completed", "failed", "cancelled"})
#: Served addresses CLIO remembers at once; the oldest is forgotten first.
MAX_LEDGER = 512

UNAVAILABLE = "served_address_unavailable"


@dataclass(frozen=True)
class Served:
    """Where one served ``host:port`` came from."""

    server: str
    operation: str
    port: str
    #: ``address`` for a port's address, ``url`` for the ``host:port`` of its URL.
    kind: str
    #: The relay site the service runs on, as its operation view names it.
    site: str = ""

    def as_entry(self, token: str) -> dict[str, str]:
        return {
            "token": token,
            "server": self.server,
            "site": self.site,
            "operation": self.operation,
            "port": self.port,
            "kind": self.kind,
        }

    def reference(self) -> str:
        """What the address stands for, whichever port its forward holds now."""

        return f"served:{self.server}/{self.site}/{self.operation}/{self.port}"


class ServedAddressUnavailable(Exception):
    """A saved call's served address has no current address."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


_LOCK = threading.Lock()


def _ledger(app: Any) -> OrderedDict[str, Served]:
    ledger = getattr(app.state, "mcp_app_served_addresses", None)
    if not isinstance(ledger, OrderedDict):
        ledger = OrderedDict()
        app.state.mcp_app_served_addresses = ledger
    return ledger


def _token_pattern(token: str) -> re.Pattern[str]:
    """``token`` as a whole ``host:port``: ``127.0.0.1:6007`` is not in ``127.0.0.1:60076``."""

    return re.compile(rf"(?<![\w.\-\[\]:]){re.escape(token)}(?!\d)")


def _netloc(url: str) -> str:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname or ""
    if not host or port is None:
        return ""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _address(port: Mapping[str, Any]) -> str:
    found = port.get("address")
    if isinstance(found, str) and found:
        return found
    host, number = port.get("host"), port.get("port")
    if not isinstance(host, str) or not host or not isinstance(number, int):
        return ""
    return f"[{host}]:{number}" if ":" in host else f"{host}:{number}"


def _view(structured: Any) -> Mapping[str, Any] | None:
    """The operation view, also when a client wrapped it as ``{"result": view}``."""

    if not isinstance(structured, Mapping):
        return None
    if "operation_id" in structured:
        return structured
    inner = structured.get("result")
    if isinstance(inner, Mapping) and "operation_id" in inner:
        return inner
    return None


def served_ports(wire: Mapping[str, Any]) -> tuple[str, str, dict[tuple[str, str], str]] | None:
    """``(operation, state, {(port, kind): host:port})`` of a served-endpoint result."""

    meta = wire.get("_meta")
    if not isinstance(meta, Mapping):
        return None
    operation = meta.get(OPERATION_META)
    view = _view(wire.get("structuredContent"))
    if not isinstance(operation, str) or not operation or view is None:
        return None
    if view.get("operation_id") != operation:
        return None
    ports: dict[tuple[str, str], str] = {}
    result = view.get("result")
    endpoint = result.get("endpoint") if isinstance(result, Mapping) else None
    listed = endpoint.get("ports") if isinstance(endpoint, Mapping) else None
    for port in listed if isinstance(listed, list) else []:
        if isinstance(port, Mapping) and isinstance(port.get("name"), str):
            if address := _address(port):
                ports[(port["name"], "address")] = address
    # The service meta is read from the forward's current ports, so it wins.
    service = meta.get(SERVICE_META)
    held = service.get("ports") if isinstance(service, Mapping) else None
    for name, port in held.items() if isinstance(held, Mapping) else []:
        if not isinstance(name, str) or not isinstance(port, Mapping):
            continue
        if address := _address(port):
            ports[(name, "address")] = address
        url = port.get("url")
        if isinstance(url, str) and (netloc := _netloc(url)):
            ports[(name, "url")] = netloc
    return operation, str(view.get("state") or ""), ports


def note_address(
    app: Any,
    source_namespace: str | None,
    operation: str,
    port: str,
    address: str,
    *,
    site: str = "",
    kind: str = "address",
) -> None:
    """Record a single served address discovered outside a tool-result reply (e.g. a run card)."""
    if not source_namespace or not operation or not port or not address:
        return
    token = address.strip()
    if not token:
        return
    with _LOCK:
        ledger = _ledger(app)
        ledger.pop(token, None)
        ledger[token] = Served(source_namespace, operation, port, kind, site)
        while len(ledger) > MAX_LEDGER:
            ledger.popitem(last=False)


def note(app: Any, source_namespace: str | None, wire: Mapping[str, Any]) -> None:
    """Remember the served addresses of one successful tool result, if it has any."""

    if not source_namespace or wire.get("isError") is True:
        return
    found = served_ports(wire)
    if found is None:
        return
    operation, state, ports = found
    if state in FINAL_STATES:
        return
    view = _view(wire.get("structuredContent")) or {}
    site = str(view.get("site") or "")
    with _LOCK:
        ledger = _ledger(app)
        for (port, kind), token in ports.items():
            ledger.pop(token, None)
            ledger[token] = Served(source_namespace, operation, port, kind, site)
        while len(ledger) > MAX_LEDGER:
            ledger.popitem(last=False)
    if ports:
        from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
            wake_waiting_for_service,
        )

        wake_waiting_for_service(app, site=site)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def provenance(app: Any, arguments: Any) -> list[dict[str, str]]:
    """The served addresses ``arguments`` contain, each with where it came from."""

    texts = list(_strings(arguments))
    if not texts:
        return []
    with _LOCK:
        known = list(_ledger(app).items())
    found: list[dict[str, str]] = []
    for token, served in known:
        pattern = _token_pattern(token)
        if any(pattern.search(text) for text in texts):
            found.append(served.as_entry(token))
    return found


def stable_arguments(app: Any, arguments: Any) -> tuple[Any, list[dict[str, str]]]:
    """``arguments`` with each served address as what it stands for, and its provenance.

    A served ``host:port`` becomes ``served:<server>/<site>/<operation>/<port>``: the
    same service's port reads the same whichever local port its forward holds (ssh,
    stcp, xtcp or a site's own loopback), and a different site, operation or port
    reads differently. An address the ledger does not know stays as it is.
    """

    entries = provenance(app, arguments)
    swaps = {
        entry["token"]: Served(
            entry["server"], entry["operation"], entry["port"], entry["kind"], entry["site"]
        ).reference()
        for entry in entries
    }
    return (_replace(arguments, swaps) if swaps else arguments), entries


def _replace(value: Any, swaps: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        for old, new in swaps.items():
            value = _token_pattern(old).sub(new, value)
        return value
    if isinstance(value, Mapping):
        return {key: _replace(item, swaps) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace(item, swaps) for item in value]
    return value


def _text(wire: Mapping[str, Any]) -> str:
    texts = [
        str(block.get("text") or "")
        for block in wire.get("content") or []
        if isinstance(block, Mapping) and block.get("type") == "text"
    ]
    return " ".join(text.strip() for text in texts if text).strip()[:600]


def resolve(
    app: Any,
    executor: Any,
    entries: Any,
    arguments: dict[str, Any],
    *,
    to_wire: Callable[[Any], Mapping[str, Any]],
    audit: Mapping[str, Any],
) -> dict[str, Any]:
    """``arguments`` with each saved served address replaced by its current one.

    ``entries`` is the saved call's provenance. Each server's operation is asked
    once. Raises :class:`ServedAddressUnavailable` when a service cannot say
    where its port is now.
    """

    if not isinstance(entries, list) or not entries:
        return arguments
    definitions = executor.get_all_tool_definitions()
    current: dict[tuple[str, str], dict[tuple[str, str], str]] = {}
    swaps: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        token, server = str(entry.get("token") or ""), str(entry.get("server") or "")
        operation, port = str(entry.get("operation") or ""), str(entry.get("port") or "")
        kind = str(entry.get("kind") or "address")
        if not token or not server or not operation or not port:
            continue
        key = (server, operation)
        if key not in current:
            current[key] = _describe(app, executor, definitions, server, operation, to_wire)
        fresh = current[key].get((port, kind))
        if not fresh:
            raise ServedAddressUnavailable(
                f"The service {operation} on {server} no longer lists its {port} port, "
                f"so the view cannot be reached at {token} or anywhere new."
            )
        if fresh != token:
            swaps[token] = fresh
    if not swaps:
        return arguments
    stream_audit("mcp_app_served_address_resolved", swaps=dict(swaps), **dict(audit))
    logger.info("reopen: served addresses moved %s", swaps)
    return _replace(arguments, swaps)


def _describe(
    app: Any,
    executor: Any,
    definitions: Mapping[str, Any],
    server: str,
    operation: str,
    to_wire: Callable[[Any], Mapping[str, Any]],
) -> dict[tuple[str, str], str]:
    name = f"{server}_{DESCRIBE_TOOL}"
    if definitions.get(name) is None:
        raise ServedAddressUnavailable(
            f"The {server} service that serves this view's address is not connected, "
            "so its current address cannot be asked for."
        )
    from clio_agent.tools.tool_observation import quiet_harness_call  # noqa: PLC0415

    with quiet_harness_call():
        wire = to_wire(executor.call_tool_result(name, {"job": operation}))
    found = served_ports(wire)
    if wire.get("isError") is True or found is None:
        said = _text(wire)
        raise ServedAddressUnavailable(
            f"{server} could not say where the service {operation} is now"
            + (f": {said}" if said else ".")
        )
    _operation, state, ports = found
    if state in FINAL_STATES:
        raise ServedAddressUnavailable(
            f"The service {operation} on {server} has ended ({state}); start it again "
            "and open the view on its new address."
        )
    note(app, server, wire)
    return ports


def refresh_for_call(
    app: Any,
    executor: Any,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    to_wire: Callable[[Any], Mapping[str, Any]],
) -> dict[str, Any]:
    """Refresh any relay-served loopback address in ``arguments`` before a live tool call.

    Relay releases idle local forwards (for example after 15 minutes) and may bind a new
    port on reconnect while the remote service (such as ``pvserver``) is still running.
    When an agent calls a view tool like ``paraview_open_view`` with a previously noted
    loopback address, asking the owning relay server for ``describe(job=<operation>)``
    re-establishes the forward and substitutes the current port so the first call succeeds
    instead of failing on a stale port.
    """

    entries = provenance(app, arguments)
    if not entries:
        return arguments
    target_ns = tool_name.partition("_")[0]
    external = [
        entry
        for entry in entries
        if str(entry.get("server") or "") and str(entry.get("server")) != target_ns
    ]
    if not external:
        return arguments
    try:
        return resolve(
            app,
            executor,
            external,
            arguments,
            to_wire=to_wire,
            audit={"tool": tool_name, "source": "live_call"},
        )
    except ServedAddressUnavailable as exc:
        stream_audit(
            "mcp_app_served_address_refresh_skipped",
            tool=tool_name,
            detail=exc.detail,
        )
        logger.debug("live call served-address refresh skipped tool=%s: %s", tool_name, exc.detail)
        return arguments
