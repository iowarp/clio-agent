"""Read one page of a conversation from its message lane by range.

``GET /v1/sessions/{sid}/messages?limit=N`` used to materialize the whole ledger
(every ``message_part`` atom of the conversation, assembled into messages and
installed in the resident set) and then keep the newest ``N``. Opening a long
conversation therefore cost its whole history in time and memory.

:func:`read_message_page` reads the lane from its newest chunk backwards, one
chunk at a time, assembling only what the page needs:

* the lane's chunk count is found by existence probes (``exists`` is one cheap
  size lookup; no chunk body is read to count them);
* chunks the segment store has not loaded are decoded from clio-core directly and
  are NOT cached in it, so reading a page leaves no residency behind (an already
  loaded chunk is read from memory under its scope lock);
* for an older page, chunks newer than the ``before`` message are skipped without
  being assembled, so a deep page costs its own chunks, not the distance to them;
* reading stops as soon as the page is full; the oldest groups of the window are
  set aside because a message can straddle the chunk boundary the window starts
  at (its first atoms are in the older chunk). They are read with the next page.

A conversation already resident (a live turn or stream holds it) is paged from the
resident copy, which also carries in-flight writes. Without a canonical store
(History mode) the caller pages the materialized ledger instead and the audit
records :data:`PAGE_FULL_READ_REASON`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, cast

from clio_agent.arc.chunk_records import read_segments
from clio_agent.arc.lane_chunking import chunk_scope
from clio_agent.arc.lane_generations import current_base
from clio_agent.arc.schema import Segment
from clio_agent.gact.legacy_transcript_bound import compact_legacy_chunk_if_needed
from clio_agent.gact.part_atoms import (
    MESSAGE_PART_SCOPE,
    fully_retracted,
    group_atoms_in_order,
    reproduce_message_wire,
    retracted_part_ids,
)
from clio_agent.gact.transcript_unreadable import typed_transcript_read
from clio_agent.gact.types import Message
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The page was served from the whole materialized ledger (no canonical store).
PAGE_FULL_READ_REASON = "transcript_page_full_read"

#: Groups set aside at the start of a window that does not reach the lane's start:
#: the first may be a message whose earlier atoms are in the older chunk, and an
#: atom of another message persisted mid-turn can split one more.
_BOUNDARY_GROUPS = 2


class PageCursorNotFound(LookupError):
    """``before`` names no message of the conversation."""


@dataclass(frozen=True)
class MessagePage:
    """One page, oldest first, and whether older messages remain."""

    messages: list[Message]
    has_more: bool
    source: str  # "resident" | "lane"


def page_of(
    chronological: list[Message], *, limit: int, before: Optional[str], include_system: bool
) -> MessagePage:
    """Page an already materialized chronological list (the resident copy)."""

    rows = chronological
    if before is not None:
        index = _last_index(rows, before)
        if index < 0:
            raise PageCursorNotFound(before)
        rows = rows[:index]
    if not include_system:
        rows = [m for m in rows if m.role != "system"]
    return MessagePage(rows[-limit:], len(rows) > limit, "resident")


def _last_index(rows: list[Message], message_id: str) -> int:
    for index in range(len(rows) - 1, -1, -1):
        if rows[index].id == message_id:
            return index
    return -1


def _chunk_present(store: Any, session_id: str, scope: str) -> bool:
    key = (session_id, scope)
    if key in store._loaded:
        return bool(store._scopes.get(key))
    return bool(store._store.exists("segments", store._record_name(session_id, scope)))


def _chunk_count(store: Any, session_id: str, base: str) -> int:
    """How many chunks the lane has (dense prefix), by existence probes only."""

    if not _chunk_present(store, session_id, chunk_scope(base, 1)):
        return 0
    low, high = 1, 2
    while _chunk_present(store, session_id, chunk_scope(base, high)):
        low, high = high, high * 2
    while high - low > 1:  # low present, high absent
        mid = (low + high) // 2
        if _chunk_present(store, session_id, chunk_scope(base, mid)):
            low = mid
        else:
            high = mid
    return low


def _read_chunk(store: Any, session_id: str, scope: str) -> list[Segment]:
    """One chunk's segments; never installs a cold chunk in the segment store."""

    key = (session_id, scope)
    with store._lock_for(session_id, scope):
        if key in store._loaded:
            return list(store._scopes.get(key) or [])
        name = store._record_name(session_id, scope)
    # Lock-free: a chunk read mid-append ends at its last whole record (chunk_records).
    return read_segments(store._store, session_id, scope, name)


def _chunk_size(store: Any, session_id: str, scope: str) -> int:
    name = store._record_name(session_id, scope)
    sizes = getattr(store._store, "sizes", None)
    if callable(sizes):
        try:
            sizes_map = sizes("segments", [name])
            if isinstance(sizes_map, dict):
                return int(sizes_map.get(name, 0) or 0)
        except Exception:
            return 0
    return 0


def _group_message_id(atoms: list[dict[str, Any]]) -> str:
    for atom in atoms:
        mid = atom.get("message_id")
        if mid:
            return str(mid)
    return ""


def _group_role(atoms: list[dict[str, Any]]) -> str:
    for atom in reversed(atoms):
        msg = atom.get("message")
        if isinstance(msg, dict) and msg.get("role"):
            return str(msg["role"])
    return "assistant"


def _assemble(contents: list[dict[str, Any]], *, drop_leading: int) -> list[Message]:
    retracted = retracted_part_ids(contents)
    groups = group_atoms_in_order(contents)[drop_leading:]
    return [
        Message(**reproduce_message_wire(atoms, retracted))
        for atoms in groups
        if not fully_retracted(atoms, retracted)
    ]


def read_lane_page(
    arc: Any,
    session_id: str,
    *,
    limit: int,
    before: Optional[str],
    include_system: bool,
    max_bytes: Optional[int] = None,
) -> MessagePage:
    """Read the newest ``limit`` messages (older than ``before``) from the lane by range."""

    from clio_agent.gact.workflow_state.state_merge import (  # noqa: PLC0415 - import cycle
        materialize_state_merge_projection,
    )

    store = arc._segments
    lane_lock = store._lock_for(session_id, MESSAGE_PART_SCOPE)
    with lane_lock:  # an in-flight append lands whole before the read
        base = current_base(store, session_id, MESSAGE_PART_SCOPE)
        index = _chunk_count(store, session_id, base)
        chunks: list[list[Segment]] = []
        eligible: list[list[dict[str, Any]]] = []
        retracted: set[str] = set()
        bytes_read = 0
        reached_start = index == 0
        cursor_found = before is None
        cursor_seen = before is None  # the window holds the cursor message's atoms
        while index >= 1 and not (cursor_found and len(eligible) > limit):
            scope = chunk_scope(base, index)
            chunk_bytes = _chunk_size(store, session_id, scope) if max_bytes is not None else 0
            if (
                max_bytes is not None
                and cursor_found
                and eligible
                and bytes_read > 0
                and bytes_read + chunk_bytes > max_bytes
            ):
                break
            chunk = _read_chunk(store, session_id, scope)
            index -= 1
            reached_start = index == 0
            if not cursor_seen:
                # Chunks newer than the cursor cannot hold the page: skip them unassembled.
                if not any(str(seg.content.get("message_id") or "") == before for seg in chunk):
                    continue
                cursor_seen = True
            chunk = compact_legacy_chunk_if_needed(store, session_id, scope, chunk)
            bytes_read += chunk_bytes
            chunks.append(chunk)
            live = sorted(
                (s for ch in reversed(chunks) for s in ch if s.status == "live"),
                key=lambda s: s.logical_time,
            )
            contents = [s.content for s in live]
            retracted = retracted_part_ids(contents)
            drop_leading = 0 if reached_start else _BOUNDARY_GROUPS
            groups = [
                atoms
                for atoms in group_atoms_in_order(contents)[drop_leading:]
                if not fully_retracted(atoms, retracted)
            ]
            if before is not None:
                position = -1
                for pos, atoms in enumerate(groups):
                    if _group_message_id(atoms) == before:
                        position = pos
                if position < 0:
                    continue  # the cursor is older than this window: read further back
                cursor_found = True
                groups = groups[:position]
            eligible = (
                groups if include_system else [g for g in groups if _group_role(g) != "system"]
            )
        if not cursor_found:
            raise PageCursorNotFound(before or "")
        page_groups = eligible[-limit:]
        page = [Message(**reproduce_message_wire(atoms, retracted)) for atoms in page_groups]
    materialize_state_merge_projection(arc, session_id, page)
    return MessagePage(page, len(eligible) > limit or not reached_start, "lane")


def read_message_page(
    app: "FastAPI",
    session_id: str,
    *,
    limit: int,
    before: Optional[str],
    include_system: bool,
    max_bytes: Optional[int] = None,
) -> Optional[MessagePage]:
    """The page from the resident copy or the lane; ``None`` means page the full ledger.

    Runs off the event loop (it may wait for the lane lock and read clio-core).
    Raises :class:`PageCursorNotFound` for an unknown ``before``, and
    :class:`~clio_agent.gact.messages.LedgerReadError` for an unreadable lane.
    """

    from clio_agent.gact.transcript_file import _canonical_log_arc  # noqa: PLC0415
    from clio_agent.gact.transcript_projection import canonical_log_arc  # noqa: PLC0415

    get_if_resident = getattr(app.state.messages, "get_if_resident", None)
    resident = get_if_resident(session_id) if callable(get_if_resident) else None
    if resident is not None:
        return page_of(list(resident), limit=limit, before=before, include_system=include_system)
    if canonical_log_arc(app) is None and getattr(app.state, "arc", None) is None:
        stream_audit(
            PAGE_FULL_READ_REASON,
            reason=PAGE_FULL_READ_REASON,
            session_id=session_id,
            detail="no canonical transcript store is bound; the whole ledger is paged",
        )
        return None
    arc = _canonical_log_arc(app, session_id)  # typed not-ready errors while attaching
    with typed_transcript_read(session_id):  # #1172: an unreadable lane is a typed 503
        page = read_lane_page(
            arc,
            session_id,
            limit=limit,
            before=before,
            include_system=include_system,
            max_bytes=max_bytes,
        )
    history = getattr(app.state, "task_history", None)
    if history is not None:
        from clio_agent.gact.session_store import project_committed_feedback  # noqa: PLC0415

        project_committed_feedback(history, session_id, page.messages)
    return page


def _holds(content: dict[str, Any], call_id: str, message_id: str) -> bool:
    if message_id:
        return str(content.get("message_id") or "") == message_id
    part = content.get("part")
    return isinstance(part, dict) and part.get("call_id") == call_id


def _message_holding(rows: list[Message], call_id: str, message_id: str) -> Optional[Message]:
    for message in reversed(rows):
        if message_id and message.id != message_id:
            continue
        if any(part.call_id == call_id for part in message.parts):
            return message
        if message_id:
            return None
    return None


def read_lane_message(
    arc: Any, session_id: str, call_id: str, message_id: str = ""
) -> Optional[Message]:
    """The newest message holding tool call ``call_id`` (in ``message_id`` when named),
    read from the lane newest-first: only the chunks up to and around it."""

    store = arc._segments
    found: list[Segment] = []
    newer: list[Segment] = []
    target = ""
    with store._lock_for(session_id, MESSAGE_PART_SCOPE):
        base = current_base(store, session_id, MESSAGE_PART_SCOPE)
        index = _chunk_count(store, session_id, base)
        while index >= 1:
            chunk = _read_chunk(store, session_id, chunk_scope(base, index))
            index -= 1
            if not target:
                hit = next(
                    (s for s in reversed(chunk) if _holds(s.content, call_id, message_id)), None
                )
                if hit is None:
                    newer = chunk + newer
                    continue
                target = str(hit.content.get("message_id") or "")
                found = chunk
                continue
            if not any(str(s.content.get("message_id") or "") == target for s in chunk):
                break
            found = chunk + found
    if not target:
        return None
    # A message's trailing atoms (its envelope) can sit in a newer chunk.
    live = sorted((s for s in [*found, *newer] if s.status == "live"), key=lambda s: s.logical_time)
    contents = [s.content for s in live]
    retracted = retracted_part_ids(contents)
    groups = [
        atoms
        for atoms in group_atoms_in_order(
            [c for c in contents if str(c.get("message_id") or "") == target]
        )
        if not fully_retracted(atoms, retracted)
    ]
    holding = [g for g in groups if any(_holds(atom, call_id, "") for atom in g)]
    if not holding:
        return None
    return Message(**reproduce_message_wire(holding[-1], retracted))


def read_tool_message(
    app: "FastAPI", session_id: str, call_id: str, message_id: str = ""
) -> Optional[Message]:
    """The stored message holding tool call ``call_id``: from the resident copy, else
    the lane (never materializing the conversation). Runs off the event loop."""

    from clio_agent.gact.transcript_file import _canonical_log_arc  # noqa: PLC0415
    from clio_agent.gact.transcript_projection import canonical_log_arc  # noqa: PLC0415

    get_if_resident = getattr(app.state.messages, "get_if_resident", None)
    resident = get_if_resident(session_id) if callable(get_if_resident) else None
    if resident is not None:
        return _message_holding(list(cast("Iterable[Message]", resident)), call_id, message_id)
    if isinstance(app.state.messages, dict) or (
        canonical_log_arc(app) is None and getattr(app.state, "arc", None) is None
    ):
        return _message_holding(list(app.state.messages.get(session_id, [])), call_id, message_id)
    arc = _canonical_log_arc(app, session_id)
    with typed_transcript_read(session_id):
        return read_lane_message(arc, session_id, call_id, message_id)


__all__ = [
    "PAGE_FULL_READ_REASON",
    "MessagePage",
    "PageCursorNotFound",
    "page_of",
    "read_lane_message",
    "read_lane_page",
    "read_message_page",
    "read_tool_message",
]
