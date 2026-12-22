"""What a view needs to follow its service's link (relay's viewer contract, D5).

A view on a relay-served service, a ParaView view on a served pvserver for one,
reaches the service through a forward that can drop: relay then writes the
operation's card ``link`` (``up``, ``reconnecting``, ``down``, with ``since``) and
announces ``relay://jobs/{operation}``. The UI follows that resource to mark the
view stale and to connect it again in its own tab when the link is ``up`` with a
newer ``since``. So the descriptor names the operations that serve the app
(:func:`served_operations`): the served addresses of its saved call, of its
opening arguments and of its connector's values (a connector that takes the
address as a need, as ParaView's ``pvserver`` does).

The view's own connection can also close while the link stays ``up``: the site's
hop dropped, or the service restarted. CLIO's service proxy sees that as the
service ending the WebSocket while the app is still open, and publishes
:data:`SERVICE_CLOSED_EVENT` so the UI connects the same view again in place.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.gact import mcp_app_served_address as served_address

logger = logging.getLogger(__name__)

#: The transient session event: ``{session_id, app_instance_id, code, reason}``.
SERVICE_CLOSED_EVENT = "mcp_app_service_closed"


def publish_service_closed(app: Any, record: Any, code: int | None, reason: str) -> None:
    """Tell ``record``'s session that its service ended a live view's connection."""

    from clio_agent.gact.events import Event  # noqa: PLC0415

    bus = getattr(getattr(app, "state", None), "bus", None)
    if bus is None:
        return
    bus.publish(
        Event(
            type=SERVICE_CLOSED_EVENT,
            session_id=record.session_id,
            payload={
                "session_id": record.session_id,
                "app_instance_id": record.app_instance_id,
                "code": code,
                "reason": reason,
            },
            transient=True,
        )
    )


def _connector_values(app: Any, sid: str, namespace: str) -> dict[str, str]:
    """The values of the connector ``namespace`` runs, this conversation's over the default."""

    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact.connector_values import session_overlay  # noqa: PLC0415

    try:
        values = dict(state.choice(namespace).values)
        values.update(session_overlay(app, sid).get(namespace) or {})
    except (OSError, ValueError) as exc:  # an unreadable choice: the view follows no link
        logger.info("mcp_app_link_values_unread namespace=%s error=%s", namespace, exc)
        return {}
    return values


def _entries(saved: Mapping[str, Any] | None) -> Iterable[Mapping[str, Any]]:
    listed = (saved or {}).get("served_addresses")
    return [entry for entry in listed or [] if isinstance(entry, Mapping)]


def served_operations(app: Any, record: Any) -> list[dict[str, str]]:
    """The relay operations whose ports ``record``'s view reaches its service through."""

    from clio_agent.gact.mcp_app_calls import saved_call  # noqa: PLC0415

    sid = str(record.session_id or "")
    namespace = str(record.source_namespace or "")
    found = list(_entries(saved_call(app, sid, record.app_instance_id)))
    found.extend(
        served_address.provenance(
            app,
            {
                "arguments": record.tool_input,
                "needs": _connector_values(app, sid, namespace) if namespace else {},
            },
        )
    )
    operations: dict[tuple[str, str], dict[str, str]] = {}
    for entry in found:
        server, operation = str(entry.get("server") or ""), str(entry.get("operation") or "")
        if server and operation:
            operations.setdefault(
                (server, operation),
                {"server": server, "operation": operation, "site": str(entry.get("site") or "")},
            )
    return list(operations.values())


__all__ = ["SERVICE_CLOSED_EVENT", "publish_service_closed", "served_operations"]
