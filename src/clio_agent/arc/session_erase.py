"""Erase a deleted conversation's records from ARC/clio-core.

Releasing a session (:meth:`ARCMemory.release_session`) only drops its in-memory copy:
clio-core keeps every scope record, so a deleted conversation's event log, transcript
atoms, task lanes and search companions stayed readable by name. Deleting the
conversation is the person's decision to discard it, so its records are removed here.
"""

from __future__ import annotations

from typing import Any

from clio_agent.arc.segment_cache import _SCOPE_SEP, _SLASH_SUB

__all__ = ["erase_arc_session"]


def erase_arc_session(arc: Any, session_id: str) -> int:
    """Delete every clio-core record of ``session_id``; how many records it removed.

    Each scope record is deleted under its own scope lock and its in-memory copy
    dropped with it. The scope-write observer (the history-search index) is not told,
    so it does not rebuild the conversation's digest from the erased records.

    Raises:
        Exception: The store refused a delete; records not yet visited remain.
    """
    segments = arc._segments
    store = arc._store
    prefix = f"{session_id}{_SCOPE_SEP}"
    removed = 0
    for name in sorted(store.scan_names("segments", prefix=prefix), reverse=True):
        scope = name[len(prefix) :].replace(_SLASH_SUB, "/")
        with segments._lock_for(session_id, scope):
            store.delete("segments", name)
            segments._discard_scope(session_id, scope)
        removed += 1
    segments.release(session_id)
    if store.get("conversations", session_id) is not None:
        store.delete("conversations", session_id)
        removed += 1
    with arc._lock:
        arc._cache.invalidate(f"conv:{session_id}")
    return removed
