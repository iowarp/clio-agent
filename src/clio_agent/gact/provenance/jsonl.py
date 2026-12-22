"""Native append-only JSONL provenance provider."""

from __future__ import annotations

import heapq
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from clio_agent.gact.provenance.normalization import normalize_semantic_events
from clio_agent.gact.provenance.protocol import ProviderReceipt
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.semantic_trace_file import (
    JOURNAL_SEQ,
    FileSemanticTraceBackend,
    reversed_lines,
)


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

    def journal_paths(self, session_id: str, child_session_ids: list[str]) -> list[Path]:
        """Return the ordered journal files covering ``session_id`` and its children."""
        session_ids = {session_id, *child_session_ids}
        if self.path.suffix.lower() in FileSemanticTraceBackend._FILE_SUFFIXES:
            return [self.path]
        return [self.path / f"{sid}.semantic.jsonl" for sid in sorted(session_ids)]

    def stat_signature(
        self, session_id: str, child_session_ids: list[str]
    ) -> list[tuple[str, int, int]]:
        """Cheap append-only file stat fingerprint after flushing pending writes."""
        self._backend.flush()
        sig: list[tuple[str, int, int]] = []
        for path in self.journal_paths(session_id, child_session_ids):
            try:
                st = path.stat()
                sig.append((path.name, st.st_size, st.st_mtime_ns))
            except OSError:
                sig.append((path.name, -1, 0))
        return sig

    def query_execution(
        self,
        *,
        session_id: str,
        child_session_ids: list[str],
        limit: int,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        """Read the newest ``limit`` records from the append-only journals.

        A page is exact by construction: the journal's one writer stamps each record
        with its write order (``journal_seq``). Each journal's newest ``limit + 1``
        records are its last lines; merged by write order, the newest ``limit`` of them
        are the page, and one more than that says the history goes further back.
        When ``after_seq`` is given, reading stops as soon as ``journal_seq <= after_seq``.
        """
        self._backend.flush()
        session_ids = {session_id, *child_session_ids}
        paths = self.journal_paths(session_id, child_session_ids)
        tails = [_journal_tail(path, session_ids, limit + 1, after_seq=after_seq) for path in paths]
        merged = list(heapq.merge(*tails, key=_write_order))
        max_seq = max(
            (e[JOURNAL_SEQ] for e in merged if isinstance(e.get(JOURNAL_SEQ), int)),
            default=after_seq,
        )
        normalized = normalize_semantic_events(
            merged[-limit:],
            provider="native",
            session_id=session_id,
            limit=limit,
            truncated=len(merged) > limit,
        )
        normalized["cursor"] = str(max_seq) if max_seq is not None else None
        if after_seq is not None:
            normalized["delta"] = True
        return normalized


def _journal_tail(
    path: Path,
    session_ids: set[str],
    count: int,
    *,
    after_seq: int | None = None,
) -> list[dict[str, Any]]:
    """The newest ``count`` records of ``session_ids`` in ``path``, in write order."""
    found: list[dict[str, Any]] = []
    for line in reversed_lines(path):
        event = _record(line, session_ids)
        if event is not None:
            if after_seq is not None:
                stamp = event.get(JOURNAL_SEQ)
                if isinstance(stamp, int) and stamp <= after_seq:
                    break
            found.append(event)
            if len(found) >= count:
                break
    found.reverse()
    return found


def _write_order(event: dict[str, Any]) -> tuple[int, float]:
    """Where ``event`` falls in the writer's order across journals.

    Records written before the writer stamped ``journal_seq`` all precede stamped ones;
    between journals they can only be placed by their time. Within one journal the
    merge keeps file order either way.
    """
    stamp = event.get(JOURNAL_SEQ)
    if isinstance(stamp, int):
        return (1, float(stamp))
    return (0, _occurred(event))


def _occurred(event: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(event.get("occurred_at") or "")).timestamp()
    except ValueError:
        return 0.0


def _record(line: bytes, session_ids: set[str]) -> dict[str, Any] | None:
    """The journal record on ``line`` when it belongs to ``session_ids``, else ``None``."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict) or str(event.get("session_id") or "") not in session_ids:
        return None
    return event
