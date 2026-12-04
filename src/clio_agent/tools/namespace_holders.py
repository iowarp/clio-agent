"""Work the application keeps on an MCP server that :mod:`namespace_instances` must not cut.

An accepted MCP task (a long serve or job the server drives) runs on the application's
kept-alive connection, not on a counted call, so the namespace registry cannot see it. Its
owner registers a holder here, and a superseded server it holds is retained, like one with
an open view or a call in flight, until the task ends.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from clio_agent.runtime import trace

#: ``holder(proxy)``: why work kept on ``proxy``'s server holds it ("" when none does).
Holder = Callable[[Any], str]

_LOCK = threading.Lock()
_HOLDERS: list[Holder] = []


def add_holder(holder: Holder) -> Callable[[], None]:
    """Register ``holder``; the returned callable unregisters it."""

    with _LOCK:
        _HOLDERS.append(holder)

    def remove() -> None:
        with _LOCK:
            if holder in _HOLDERS:
                _HOLDERS.remove(holder)

    return remove


def held(proxy: Any) -> str:
    """Why work kept on ``proxy``'s server by a registered holder holds it ("" if none)."""

    with _LOCK:
        holders = tuple(_HOLDERS)
    for holder in holders:
        try:
            reason = holder(proxy)
        except Exception as exc:  # noqa: BLE001 - an unreadable holder keeps nothing
            trace.event("TOOLS", "mcp_namespace_holder_failed error=%r", exc)
            continue
        if reason:
            return reason
    return ""


__all__ = ["Holder", "add_holder", "held"]
