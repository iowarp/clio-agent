"""Read stored conversations: for a coroutine, and for search.

A coroutine reads a conversation through :func:`session_messages`. Another writer may
hold the conversation: after a restart, recovery does while the conversation is still
cold. On the event loop that read cannot wait, so it is refused
(``transcript_lane_busy``); off the loop it waits for the writer.

Search, recall and the Evidence board look across every conversation of a workspace.
Reading them through ``app.state.messages[...]`` would make each one resident (its
ledger and its ARC scopes) and push the conversations people are actually viewing out
of the cache. These helpers read the stored records instead:

* :func:`transcript_may_contain` asks the session's stored message records (raw, not
  decoded, not cached) whether any search term occurs at all, so a session that cannot
  match is never assembled;
* :func:`read_transcript` assembles a session's messages through
  :meth:`~clio_agent.gact.resident_ledgers.ResidentLedgerSet.peek`: a resident ledger
  as is, otherwise read from clio-core and dropped after use.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from clio_agent.arc.lane_chunking import chunk_scope
from clio_agent.arc.lane_generations import current_base
from clio_agent.arc.segment_cache import transient_reads
from clio_agent.gact.off_loop import run_off_loop

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import Message

__all__ = [
    "live_assistant_message",
    "read_transcript",
    "session_messages",
    "transcript_may_contain",
]


async def session_messages(app: "FastAPI", session_id: str) -> list["Message"]:
    """A session's messages for a coroutine: a snapshot, read off the loop when cold.

    A route that changes the conversation from what it read calls this inside
    :func:`~clio_agent.gact.routes.transcript_change.transcript_change`, which keeps
    turns, accepted input and restart recovery out until the change is written.
    """
    messages = app.state.messages
    if (resident := getattr(messages, "get_if_resident", None)) is not None:
        rows = resident(session_id)
        if rows is not None:
            return list(rows)
    return await run_off_loop(lambda: list(messages.get(session_id, [])))


def live_assistant_message(app: "FastAPI", sid: str) -> "Message | None":
    """The reply being written now, as the transcript would show it; ``None`` when none is."""
    from clio_agent.gact.types import Message  # noqa: PLC0415

    live_ids = getattr(app.state, "live_assistant_message_ids", {}) or {}
    msg_id = str(live_ids.get(sid) or "")
    if not msg_id:
        return None
    live_parts = list((getattr(app.state, "live_assistant_parts", {}) or {}).get(sid, []))
    if not live_parts:
        return None
    # #737 S7: overlay the coalesced live-edge text onto the still-open part so a
    # mid-stream reload reflects the growing edge (else its text is empty until the
    # part closes). A no-op unless the live edge is engaged (flag + atoms regime).
    from clio_agent.gact.live_edge import overlay_in_flight_part  # noqa: PLC0415

    live_parts = overlay_in_flight_part(app, sid, live_parts)
    now = datetime.now(timezone.utc).isoformat()
    registry = getattr(app.state, "turn_transcripts", None)
    transcript = registry.get(sid) if registry is not None else None
    live = transcript if transcript is not None and transcript.message_id == msg_id else None
    return Message(
        id=msg_id,
        turn_id=(
            live.turn_id if live is not None else str(getattr(live_parts[0], "turn_id", "") or "")
        ),
        session_id=sid,
        role="assistant",
        # The reply's start, not this reload's instant (stable across reloads).
        created_at=live.created_at_iso if live is not None else now,
        updated_at=now,
        parts=live_parts,
        metadata={"live": True, "status": "running"},
    )


def read_transcript(app: "FastAPI", session_id: str) -> list["Message"]:
    """A session's messages, read without making the session resident."""
    messages = app.state.messages
    peek = getattr(messages, "peek", None)
    rows = peek(session_id) if callable(peek) else messages.get(session_id)
    return list(rows or [])


def transcript_may_contain(app: "FastAPI", session_id: str, terms: Sequence[str]) -> bool:
    """Whether any of ``terms`` (lowercase) occurs in the session's stored messages.

    Reads the message-atom chunks' committed record bytes from clio-core (one read per
    chunk, never decoded into messages, never cached: raw msgpack records up to the
    chunk's end marker, so a stale tail past it never matches) and looks for each term
    in their lowercased text. Message text is stored verbatim, so a part whose lowercased
    text contains a term makes its chunk contain it too: ``False`` means no part can
    match. ``True`` when there is no clio-core store to ask.
    """
    from clio_agent.gact.part_atoms import MESSAGE_PART_SCOPE  # noqa: PLC0415
    from clio_agent.gact.transcript_projection import canonical_log_arc  # noqa: PLC0415

    arc = canonical_log_arc(app)
    if arc is None or not terms:
        return True
    store = arc._segments
    with transient_reads():
        base = current_base(store, session_id, MESSAGE_PART_SCOPE)
    index = 1
    while True:
        raw = store.raw_scope_record(session_id, chunk_scope(base, index))
        if not raw:
            return False
        text = raw.decode("utf-8", "ignore").lower()
        if any(term in text for term in terms):
            return True
        index += 1
