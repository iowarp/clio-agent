"""Full injection bodies that the transcript list names by reference.

The list page (``GET /v1/sessions/{sid}/messages``) carries an injection's
preview and names a larger text or metadata payload by reference
(``protocol/v3/injection_reference.py``).  This module reads the holding
message from disk (or the active live turn) and returns the full unclipped
injection block(s) on demand via ``GET /v1/sessions/{sid}/injections``.
"""

from __future__ import annotations

from typing import Any, Optional

from clio_agent.gact.protocol.v3.message import part_to_v3_block
from clio_agent.gact.types import Message

#: Injection parts one body request may name.
MAX_INJECTION_BODIES = 100


def _candidate_messages(
    app: Any,
    session_id: str,
    message_id: str,
    live: Optional[Message],
) -> list[Message]:
    rows: list[Message] = []
    seen: set[str] = set()
    if live is not None and (not message_id or live.id == message_id):
        rows.append(live)
        seen.add(live.id)
    stored = list(app.state.messages.get(session_id, []))
    if message_id:
        for msg in stored:
            if msg.id == message_id and msg.id not in seen:
                rows.append(msg)
                seen.add(msg.id)
                return rows
    for msg in stored:
        if msg.id not in seen:
            rows.append(msg)
            seen.add(msg.id)
    return rows


def injection_bodies(
    app: Any,
    session_id: str,
    part_ids: list[str],
    *,
    message_id: str = "",
    live: Optional[Message] = None,
) -> dict[str, Any]:
    """Return full v3 injection blocks for ``part_ids``; ``missing`` lists unknown ids."""

    remaining = set(part_ids)
    found: dict[str, dict[str, Any]] = {}
    for msg in _candidate_messages(app, session_id, message_id, live):
        if not remaining:
            break
        for part in msg.parts:
            if part.type != "injection" or part.id not in remaining:
                continue
            block = part_to_v3_block(part.to_wire())
            if block is not None:
                block["message_id"] = msg.id
                found[part.id] = block
                remaining.discard(part.id)
    ordered = [found[pid] for pid in part_ids if pid in found]
    missing = [pid for pid in part_ids if pid not in found]
    return {"injections": ordered, "missing": missing}


__all__ = ["MAX_INJECTION_BODIES", "injection_bodies"]
