"""Destinations a plugin's button declares it connects to, approved by the person's click.

A plugin page may say in a button's event context where the action will connect, under
``reaches``. It is either a literal list of ``{host, port}``, worked out when the plugin drew
the button, or a string: the name of the plugin's own app-only tool that answers
``{"reaches": [...]}`` when asked at the click, for a button whose destination depends on what
the person just typed (an SSH host typed into a form, resolved with ``ssh -G``). When the person
clicks that button, the click is the approval for exactly those destinations, so the network
gate does not ask again (:func:`egress_holds.picked_by_person`). Any other destination still
asks, and a resolver that fails or is slow approves nothing.

Only what the server drew decides: the click is matched to the drawn event context whose
literal values it carries (each drawn context has its own single-use token), the declaration is
read from that context, never from the action the browser sent, and a ``reaches`` bound to the
data model is ignored. A resolver gets the drawn literal values and, for the values bound to the
page's data, what the person entered. Each approval is recorded as ``permission.resolved``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime import egress_holds

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.a2ui import A2UISurfaceRecord
    from clio_agent.gact.plugin_tabs import TabState

logger = logging.getLogger(__name__)
#: The event-context key a button names its destinations under.
REACHES_KEY = "reaches"
#: The most destinations one click may approve.
MAX_REACHES = 8
#: How long a resolver may take before the click approves nothing, in seconds.
RESOLVE_TIMEOUT_S = 10.0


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


def _bound(value: Any) -> bool:
    """Whether ``value`` is bound to the page's data (the browser fills it in)."""
    return isinstance(value, Mapping) and set(value) == {"path"}


def _clicked(
    surface: "A2UISurfaceRecord", component_id: str, action: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """The drawn event context the click came from, when exactly one matches it.

    A component may draw the same event many times (a table's menu, once per row); the click's
    context carries the drawn literal values, the single-use token among them.
    """
    component = _component(surface, component_id)
    if component is None:
        return None
    sent = action.get("context")
    sent = sent if isinstance(sent, Mapping) else {}
    matches = [
        context
        for context in _events(component, str(action.get("name") or ""))
        if REACHES_KEY in context
        and all(
            key in sent and sent[key] == value
            for key, value in context.items()
            if key != REACHES_KEY and not _bound(value)
        )
    ]
    if len(matches) > 1:
        # Two drawn contexts carry the same literals: the click cannot say which it was, so it
        # approves nothing and the connection asks.
        logger.warning(
            "egress click ambiguous component=%s event=%s matches=%d",
            component_id,
            action.get("name"),
            len(matches),
        )
    return matches[0] if len(matches) == 1 else None


def declared_reach(
    surface: "A2UISurfaceRecord", component_id: str, action: Mapping[str, Any]
) -> list[tuple[str, int]]:
    """The literal destinations the drawn context the click came from declares."""
    context = _clicked(surface, component_id, action)
    return (_destinations(context.get(REACHES_KEY)) or []) if context is not None else []


async def _resolved(
    app: "FastAPI",
    session_id: str,
    state: "TabState",
    tool: str,
    drawn: Mapping[str, Any],
    sent: Mapping[str, Any],
) -> list[tuple[str, int]]:
    """Ask the plugin's ``tool`` where the click connects; ``[]`` when it cannot say."""
    from clio_agent.gact import server_actions  # noqa: PLC0415

    args = {
        key: (sent.get(key) if _bound(value) else value)
        for key, value in drawn.items()
        if key != REACHES_KEY
    }
    try:
        raw = await asyncio.wait_for(
            server_actions.call_server_action(
                app,
                session_id,
                state.scope,
                tool,
                args,
                place="page" if state.declared.get("placement") == "primary" else "tab",
            ),
            RESOLVE_TIMEOUT_S,
        )
    except TimeoutError:
        logger.warning("egress click resolver timed out tool=%s", tool)
        return []
    except server_actions.ServerActionError as exc:
        logger.warning("egress click resolver refused tool=%s reason=%s", tool, exc.reason)
        return []
    except Exception:
        # A resolver that fails approves nothing; the traceback says why.
        logger.exception("egress click resolver failed tool=%s", tool)
        return []
    structured = getattr(raw, "structured_content", None)
    if structured is None and isinstance(raw, Mapping):
        structured = raw.get("structuredContent")
    if server_actions.is_error_result(raw) or not isinstance(structured, Mapping):
        logger.warning("egress click resolver gave no answer tool=%s", tool)
        return []
    found = _destinations(structured.get(REACHES_KEY))
    if found is None:
        logger.warning("egress click resolver answer refused tool=%s", tool)
    return found or []


async def approve_click(
    app: "FastAPI",
    session_id: str,
    state: "TabState",
    surface: "A2UISurfaceRecord",
    action: Mapping[str, Any],
) -> list[tuple[str, int]]:
    """Hold the person's click as approval for what its button declares; return those pairs."""
    component_id = str(action.get("sourceComponentId") or "")
    name = str(action.get("name") or "")
    if not component_id or not name:
        return []
    drawn = _clicked(surface, component_id, action)
    declared = drawn.get(REACHES_KEY) if drawn is not None else None
    if drawn is None or declared is None:
        logger.debug("egress click declares nothing component=%s event=%s", component_id, name)
        return []
    tool = declared if isinstance(declared, str) else None
    if isinstance(tool, str) and tool:
        sent = action.get("context")
        sent = sent if isinstance(sent, Mapping) else {}
        destinations = await _resolved(app, session_id, state, tool, drawn, sent)
    else:
        destinations = _destinations(declared) or []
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


__all__ = [
    "MAX_REACHES",
    "REACHES_KEY",
    "RESOLVE_TIMEOUT_S",
    "approve_click",
    "declared_reach",
]
