"""Native append-only JSONL provenance provider."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterator

from clio_agent.gact.provenance.normalization import normalize_semantic_events
from clio_agent.gact.provenance.protocol import ProviderReceipt
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend


class JsonlProvenanceProvider:
    """Preserve the existing trace JSONL bytes behind the provider contract."""

    name = "jsonl"
    durable = True
    queryable = True
    # Explicit (not just the Protocol default): flush() genuinely proxies
    # through to FileSemanticTraceBackend's real drain below, so a
    # returning flush() IS a synchronous-persistence barrier.
    flush_durable = True
    flush_note = ""

    def __init__(self, path: Path) -> None:
        self.path = path
        # Artifact-registry boot replay consumes the same durable journal.  Keep
        # this provider-owned instead of teaching the registry about dispatcher
        # internals; a dispatcher can aggregate these roots across providers.
        self.replay_paths = (path,)
        self._backend = FileSemanticTraceBackend(path)

    def emit(self, event: SemanticEvent) -> ProviderReceipt:
        """Append the event using the established off-loop writer."""
        self._backend.emit(event)
        return ProviderReceipt.ACCEPTED

    def flush(self) -> None:
        """Block until every enqueued write has actually reached disk.

        :meth:`emit` only hands the event to the shared off-loop
        ``FileSemanticTraceBackend`` writer queue (near-zero work on the
        caller); the write itself happens later, on the process-global
        writer thread. Proxy through so a caller that awaits THIS
        provider's flush (e.g. :meth:`ProvenanceDispatcher.flush`) gets a
        real persistence guarantee, not just "handed off to the next
        queue" (see :class:`FileSemanticTraceBackend`).
        """
        self._backend.flush()

    def close(self) -> None:
        """Drain pending JSONL writes."""
        self._backend.close()

    def session_events(self, session_id: str) -> Iterator[dict[str, Any]]:
        """Read complete session records for context recovery, without projection."""
        return self._backend.session_events(session_id)

    def forget_session(self, session_id: str) -> bool:
        """Delete a deleted conversation's journal."""
        return self._backend.forget_session(session_id)

    def query_execution(
        self,
        *,
        session_id: str,
        child_session_ids: list[str],
        limit: int,
    ) -> dict[str, Any]:
        """Read the newest ``limit`` released records from the append-only journal."""
        self._backend.flush()
        session_ids = {session_id, *child_session_ids}
        events: list[dict[str, Any]] = []
        if self.path.suffix.lower() in FileSemanticTraceBackend._FILE_SUFFIXES:
            paths = [self.path]
        else:
            paths = [self.path / f"{sid}.semantic.jsonl" for sid in sorted(session_ids)]
        # One past the page tells normalization the history goes further back.
        wanted = limit + 1 + _ORDER_SLACK
        for path in paths:
            events.extend(_journal_tail(path, session_ids, wanted))
        return normalize_semantic_events(
            events,
            provider="native",
            session_id=session_id,
            limit=limit,
        )


#: Bytes read per step while walking a journal back from its end.
_TAIL_BLOCK = 1024 * 1024

#: Records read past the page, so one written slightly out of time order near the
#: page's edge still sorts into place.
_ORDER_SLACK = 64


def _journal_tail(path: Path, session_ids: set[str], count: int) -> list[dict[str, Any]]:
    """The newest ``count`` complete records of ``session_ids`` in ``path``, oldest first.

    The journal is append-only, so a page of the newest records is read back from the
    file's end: a query costs its page, not the session's whole history, and nothing
    stays in memory between queries. A line still being written (no newline yet) is
    read by a later query.
    """
    found: list[dict[str, Any]] = []
    try:
        stream = path.open("rb")
    except OSError:
        return found
    with stream:
        position = stream.seek(0, os.SEEK_END)
        carry = b""
        at_end = True
        while position > 0 and len(found) < count:
            step = min(_TAIL_BLOCK, position)
            position -= step
            stream.seek(position)
            pieces = (stream.read(step) + carry).split(b"\n")
            # The last piece follows the final newline: empty, or a line still being written.
            if at_end:
                pieces.pop()
                at_end = False
            # The first piece may begin before this block; it is completed by the next one.
            carry = pieces.pop(0) if position > 0 else b""
            for line in reversed(pieces):
                event = _record(line, session_ids)
                if event is not None:
                    found.append(event)
                    if len(found) >= count:
                        break
    found.reverse()
    return found


def _record(line: bytes, session_ids: set[str]) -> dict[str, Any] | None:
    """The journal record on ``line`` when it belongs to ``session_ids``, else ``None``."""
    if not line.strip():
        return None
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict) or str(event.get("session_id") or "") not in session_ids:
        return None
    return event
