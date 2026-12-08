"""Destinations a plugin's button declares it connects to, approved by the person's click.

A plugin page may put a literal ``reaches`` list in a button's event context: the hosts and
ports the action will connect to, worked out by the plugin when it drew the button (for an SSH
computer, its address and any jump host as ``ssh -G`` resolves them). When the person clicks
that button, the click is the approval for exactly those destinations, so the network gate does
not ask again (:func:`egress_holds.picked_by_person`). Any other destination still asks.

Only what the server drew counts: the list is read from the surface's stored components, never
from the action the browser sent, and a value bound to the data model (which the browser can
change) is ignored. Each approval is recorded as a ``permission.resolved`` event.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime import egress_holds

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.a2ui import A2UISurfaceRecord

logger = logging.getLogger(__name__)
#: The event-context key a button names its destinations under.
REACHES_KEY = "reaches"
#: The most destinations one click may approve.
MAX_REACHES = 8


def _component(surface: "A2UISurfaceRecord", component_id: str) -> Mapping[str, Any] | None:
    """The latest drawn component with ``component_id`` on ``surface``."""
    found: Mapping[str, Any] | None = None
    for message in surface.messages:
        payload = message.get("updateComponents") if isinstance(message, Mapping) else None
        components = payload.get("components") if isinstance(payload, Mapping) else None
        for component in components or []:
            if isinstance(component, Mapping) and component.get("id") == component_id:
                found = component
    return found


def _events(value: Any, name: str) -> Iterator[Mapping[str, Any]]:
    """Every event context named ``name`` inside ``value``."""
    if isinstance(value, Mapping):
        event = value.get("event")
        if isinstance(event, Mapping) and event.get("name") == name:
            context = event.get("context")
            yield context if isinstance(context, Mapping) else {}
        for item in value.values():
            yield from _events(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _events(item, name)


def _destinations(raw: Any) -> list[tuple[str, int]] | None:
    """``raw`` as checked ``(host, port)`` pairs, or ``None`` when it is not a literal list."""
    if not isinstance(raw, list) or len(raw) > MAX_REACHES:
        return None
    found: list[tuple[str, int]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            return None
        host, port = item.get("host"), item.get("port")
        if not isinstance(host, str) or not host.strip() or isinstance(port, bool):
            return None
        if not isinstance(port, int) or not 1 <= port <= 65535:
            return None
        pair = (host.strip().lower(), port)
        if pair not in found:
            found.append(pair)
    return found


def declared_reach(
    surface: "A2UISurfaceRecord", component_id: str, action_name: str
) -> list[tuple[str, int]]:
    """The destinations the drawn button ``component_id`` declares for ``action_name``."""
    component = _component(surface, component_id)
    if component is None:
        return []
    lists = [
        _destinations(context.get(REACHES_KEY))
        for context in _events(component, action_name)
        if REACHES_KEY in context
    ]
    if not lists or any(item is None for item in lists):
        return []
    first = lists[0] or []
    return first if all(item == first for item in lists) else []


def approve_click(
    app: "FastAPI",
    session_id: str,
    surface: "A2UISurfaceRecord",
    action: Mapping[str, Any],
) -> list[tuple[str, int]]:
    """Hold the person's click as approval for what its button declares; return those pairs."""
    component_id = str(action.get("sourceComponentId") or "")
    name = str(action.get("name") or "")
    if not component_id or not name:
        return []
    destinations = declared_reach(surface, component_id, name)
    if not destinations:
        return []
    held_for = egress_holds.hold_picked(app, session_id, destinations)
    _record(app, held_for, surface, component_id, name, destinations)
    return destinations


def _record(
    app: "FastAPI",
    session_id: str,
    surface: "A2UISurfaceRecord",
    component_id: str,
    name: str,
    destinations: list[tuple[str, int]],
) -> None:
    """Record the click's approval as ``permission.resolved``, off the server loop."""
    from clio_agent.arc.loop_guard import on_server_loop  # noqa: PLC0415
    from clio_agent.gact.off_loop import schedule_off_loop  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    where = ", ".join(f"{host}:{port}" for host, port in destinations)
    payload = {
        "kind": "network_egress",
        "action": "allow",
        "decision_status": "approved",
        "grantor": "person",
        "reason": "person_picked",
        "surface_id": surface.id,
        "component_id": component_id,
        "event": name,
        "destinations": [{"host": host, "port": port} for host, port in destinations],
        "hold_s": egress_holds.PICKED_HOLD_S,
    }
    logger.info("egress approved by click session=%s destinations=%s", session_id, where)

    def record() -> None:
        try:
            _emit_semantic_event(
                app,
                session_id,
                "permission.resolved",
                summary=f"network egress to {where} approved by the person's click",
                actor={"role": "person"},
                subject={"kind": "network_egress", "destinations": where},
                payload=payload,
            )
        except Exception:  # noqa: BLE001 - recording cannot alter the decision
            logger.exception("egress click receipt unrecorded session=%s", session_id)

    if on_server_loop():
        schedule_off_loop(record, label="permission.resolved")
    else:
        record()


__all__ = ["MAX_REACHES", "REACHES_KEY", "approve_click", "declared_reach"]
