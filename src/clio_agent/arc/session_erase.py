"""Erase a deleted conversation's records from ARC/clio-core.

Releasing a session (:meth:`ARCMemory.release_session`) only drops its in-memory copy:
clio-core keeps every scope record, so a deleted conversation's event log, transcript
atoms, task lanes and search companions stayed readable by name. Deleting the
conversation is the person's decision to discard it, so its records are removed here.
"""

from __future__ import annotations

from typing import Any

from clio_agent.arc.segment_cache import _SCOPE_SEP, _SLASH_SUB
from clio_agent.errors import ClioError

__all__ = ["ArcEraseIncomplete", "erase_arc_session", "keep_arc_session"]

#: Scans of the session's records: a write that passed the erased check before it was
#: set can land after a scan, and the next scan removes it.
_ERASE_PASSES = 3


class ArcEraseIncomplete(ClioError):
    """Records of a deleted conversation were still listed after every erase pass."""

    def __init__(self, session_id: str, remaining: list[str]) -> None:
        super().__init__(
            f"{len(remaining)} clio-core record(s) of session {session_id!r} remain after erase",
            error_type="arc_erase_incomplete",
            details={"session_id": session_id, "remaining": remaining[:20]},
        )


def erase_arc_session(arc: Any, session_id: str) -> int:
    """Delete every clio-core record of ``session_id``; how many records it removed.

    The conversation is marked erased first, so an event arriving later (its own
    ``session.deleted``, a stopped turn's last events) is not persisted and cannot
    recreate its event log. Each scope record (event log, working set, task lanes,
    ``_search`` companion chunks with their ``.text`` companions) is deleted under its
    own scope lock and its in-memory copy dropped with it. The scope-write observer
    (the history-search index) is not told, so it does not rebuild the conversation's
    digest from the erased records.

    Raises:
        ArcEraseIncomplete: Records were still listed after the last pass.
        Exception: The store refused a delete; records not yet visited remain.
    """
    segments = arc._segments
    store = arc._store
    arc._erased_sessions.add(session_id)
    prefix = f"{session_id}{_SCOPE_SEP}"
    removed = 0
    for _ in range(_ERASE_PASSES):
        names = sorted(store.scan_names("segments", prefix=prefix), reverse=True)
        if not names:
            break
        for name in names:
            scope = name[len(prefix) :].replace(_SLASH_SUB, "/")
            with segments._lock_for(session_id, scope):
                store.delete("segments", name)
                segments._discard_scope(session_id, scope)
            removed += 1
    else:
        if remaining := store.scan_names("segments", prefix=prefix):
            raise ArcEraseIncomplete(session_id, sorted(remaining))
    segments.release(session_id)
    if store.get("conversations", session_id) is not None:
        store.delete("conversations", session_id)
        removed += 1
    with arc._lock:
        arc._cache.invalidate(f"conv:{session_id}")
    return removed


def keep_arc_session(arc: Any, session_id: str) -> None:
    """Persist the conversation's events again: its delete failed and it was kept."""
    if arc is not None:
        arc._erased_sessions.discard(session_id)
