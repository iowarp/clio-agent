"""Preserve durable A2UI state across transcript replacement operations."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from clio_agent.gact.types import Message

PRESERVATION_MARKER = "a2ui_preservation"
ROLLBACK_PRESERVATION_OPERATIONS = frozenset({"rewind", "undo", "message_delete"})


def is_rollback_preservation_metadata(metadata: object) -> bool:
    """True when message metadata marks a synthetic rollback preservation carrier."""
    return (
        isinstance(metadata, dict)
        and metadata.get("synthetic") == PRESERVATION_MARKER
        and metadata.get("preserved_by") in ROLLBACK_PRESERVATION_OPERATIONS
    )


def split_preserved_a2ui(messages: list[Message]) -> tuple[list[Message], list[Message]]:
    """Split a ledger into rollback candidates and carried preservation messages.

    A preservation message is this module's own synthetic carrier, so counting
    it as a rollback target makes an undo delete and immediately re-mint it --
    the ledger never shrinks and the rollback can never reach the prose behind
    it. Carrying it aside keeps ``count`` applied to real transcript messages.

    Args:
        messages: The session ledger in transcript order.

    Returns:
        ``(candidates, carried)``: the messages a rollback may remove, and the
        preservation carriers to re-attach after it.
    """

    candidates: list[Message] = []
    carried: list[Message] = []
    for message in messages:
        target = carried if message.metadata.get("synthetic") == PRESERVATION_MARKER else candidates
        target.append(message)
    return candidates, carried


#: Both transcript-owned A2UI part types: surfaces and their action lifecycle
#: records (S5, docs/design/a2ui-compat-campaign-2026-09.md). A record is
#: folded onto its surface by the SAME store (``A2UIStore``), so it must
#: survive compaction/rewind exactly like the surface part it targets --
#: dropping it would silently rewrite the durable action history.
_PRESERVED_A2UI_PART_TYPES = frozenset({"a2ui", "a2ui_action"})


def preserve_a2ui(
    session_id: str,
    retained_messages: list[Message],
    removed_messages: list[Message],
    operation: str,
) -> list[Message]:
    """Keep A2UI parts when transcript prose is compacted or rewound.

    A2UI is transcript-owned. Removing its parts would otherwise delete a ready
    surface (or its action lifecycle records) without an A2UI lifecycle event
    or typed degradation. Preserved parts retain their original ids and order
    in one synthetic assistant message; already-retained parts are never
    duplicated.
    """
    retained_part_ids = {
        part.id for message in retained_messages for part in message.parts if part.id
    }
    preserved_parts = []
    for message in removed_messages:
        for part in message.parts:
            if part.type not in _PRESERVED_A2UI_PART_TYPES or (
                part.id and part.id in retained_part_ids
            ):
                continue
            preserved_parts.append(part.model_copy(deep=True))
            if part.id:
                retained_part_ids.add(part.id)
    if not preserved_parts:
        return list(retained_messages)

    now = datetime.now(timezone.utc).isoformat()
    preservation_message = Message(
        id=f"msg_a2ui_preserved_{uuid.uuid4().hex}",
        session_id=session_id,
        role="assistant",
        created_at=now,
        updated_at=now,
        parts=preserved_parts,
        metadata={
            "synthetic": PRESERVATION_MARKER,
            "preserved_by": operation,
        },
    )
    return [*retained_messages, preservation_message]
