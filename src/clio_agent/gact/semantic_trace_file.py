"""The durable semantic trace written as JSONL files, off the calling thread.

Split out of :mod:`clio_agent.gact.semantic_events` (its owner of the event model and
the sink): this module owns only the file backend and its one shared writer thread.
"""

from __future__ import annotations

import json
import os
import queue
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from clio_agent.errors import ClioError
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime.append_handles import AppendHandles

if TYPE_CHECKING:
    from clio_agent.gact.semantic_events import SemanticEvent

__all__ = ["FileSemanticTraceBackend", "TraceWriteError"]


# ONE process-global writer thread drains ALL FileSemanticTraceBackend instances.
# Why global + started at backend CONSTRUCTION (not per-emit): starting a thread
# from the event-loop thread DURING a turn cancels the turn task under the
# anyio/TestClient portal; constructing the backend happens at build_app (off the
# turn loop), so the thread is created safely once. A single shared thread also
# avoids one-thread-per-app (the trace is on by default) blowing up under tests.
_TRACE_WRITE_QUEUE: "queue.Queue[tuple[Path, SemanticEvent] | None]" = queue.Queue()
_TRACE_WRITER_THREAD: threading.Thread | None = None
_TRACE_WRITER_LOCK = threading.Lock()
# A write the shared writer could not make, kept per trace file until reported: the next
# ``emit`` to that file or ``flush`` of its backend raises it (never a silent drop).
_TRACE_WRITE_FAILURES: dict[Path, str] = {}
# The trace files of deleted conversations: an event for one is not written, so a write
# still queued (or a late event) cannot recreate the file the delete removed.
_TRACE_ERASED: set[Path] = set()


class TraceWriteError(ClioError):
    """The durable semantic trace could not write an event; it was not recorded."""

    reason = "trace_write_failed"

    def __init__(self, path: Path, cause: str) -> None:
        super().__init__(
            f"the semantic trace could not write to {path}: {cause}",
            error_type=self.reason,
            details={"path": str(path), "cause": cause},
        )


class _WriteProgress:
    """Sequence watermark over the shared writer queue (FIFO, one consumer).

    ``flush`` waits for the writes enqueued BEFORE it was called, not for the queue to
    be empty: ``Queue.join`` waits for every session's writes, including ones enqueued
    after the call, so a reader starved while any turn kept streaming token deltas.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._enqueued = 0
        self._written = 0

    def put(self, item: "tuple[Path, SemanticEvent]") -> None:
        # Counted under the same lock as the put, so the count order is the queue order.
        with self._cond:
            _TRACE_WRITE_QUEUE.put(item)
            self._enqueued += 1

    def written(self) -> None:
        with self._cond:
            self._written += 1
            self._cond.notify_all()

    def wait_through_enqueued(self) -> None:
        with self._cond:
            target = self._enqueued
            self._cond.wait_for(lambda: self._written >= target)


_TRACE_WRITE_PROGRESS = _WriteProgress()

#: The record field the writer stamps with its write order (:func:`_next_journal_seq`).
JOURNAL_SEQ = "journal_seq"

# The last write order given out. The one writer thread stamps every record it appends,
# so the order is the append order across every journal; it is seeded from the highest
# stamp already on disk (:func:`_seed_journal_seq`), so a restart continues it.
_JOURNAL_SEQ = 0
_JOURNAL_SEQ_LOCK = threading.Lock()


def _next_journal_seq() -> int:
    global _JOURNAL_SEQ  # noqa: PLW0603
    with _JOURNAL_SEQ_LOCK:
        _JOURNAL_SEQ += 1
        return _JOURNAL_SEQ


def _seed_journal_seq(paths: list[Path]) -> None:
    """Continue the write order past the newest stamped record already in ``paths``."""
    global _JOURNAL_SEQ  # noqa: PLW0603
    newest = 0
    for path in paths:
        for line in reversed_lines(path):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                stamp = record.get(JOURNAL_SEQ)
                newest = max(newest, stamp if isinstance(stamp, int) else 0)
                break
    with _JOURNAL_SEQ_LOCK:
        _JOURNAL_SEQ = max(_JOURNAL_SEQ, newest)


#: Bytes read per step while walking a journal back from its end.
_REVERSE_BLOCK = 1024 * 1024


def reversed_lines(path: Path) -> Iterator[bytes]:
    """The complete lines of ``path``, newest first, read back from the file's end.

    A journal is append-only, so its newest records are its last lines: a reader of a
    page costs the page, not the file. A line still being written (no newline yet) is
    left for a later read. A missing or unreadable file yields nothing.
    """
    try:
        stream = Path(win_extended_path(os.path.abspath(path))).open("rb")
    except OSError:
        return
    with stream:
        position = stream.seek(0, os.SEEK_END)
        carry = b""
        at_end = True
        while position > 0:
            step = min(_REVERSE_BLOCK, position)
            position -= step
            stream.seek(position)
            pieces = (stream.read(step) + carry).split(b"\n")
            # The last piece follows the final newline: empty, or a line still being written.
            if at_end:
                pieces.pop()
                at_end = False
            # The first piece may begin before this block; the next block completes it.
            carry = pieces.pop(0) if position > 0 else b""
            for line in reversed(pieces):
                if line.strip():
                    yield line


# Kept open per session trace (reopening per event was a tenth of the writer's time on
# P7, 2026-11-02); a deleted session's trace is reopened, not written unlinked.
_TRACE_HANDLES = AppendHandles()


def _trace_writer_loop() -> None:
    while True:
        item = _TRACE_WRITE_QUEUE.get()
        try:
            if item is None:  # wake/no-op; the shared writer is never stopped
                continue
            path, event = item
            if path in _TRACE_ERASED:
                continue  # its conversation was deleted
            try:
                # Serialize HERE (off the turn loop): json.dumps of a full event
                # (reasoning + tool results) is non-trivial CPU; doing it on the
                # caller's event-loop thread destabilizes turns under the portal.
                record = event.to_dict("full")
                record[JOURNAL_SEQ] = _next_journal_seq()
                _TRACE_HANDLES.write(path, json.dumps(record, sort_keys=True))
                from clio_agent.gact.provenance.jsonl_rotation import (  # noqa: PLC0415
                    rotate_if_needed,
                )

                rotate_if_needed(path, release_handle=_TRACE_HANDLES.release)
            except Exception as exc:  # noqa: BLE001 - kept and raised by the backend (typed)
                from clio_agent.runtime import trace  # noqa: PLC0415

                trace.event("TRACE-WRITE", "durable trace write failed: %r", exc)
                _TRACE_WRITE_FAILURES.setdefault(path, f"{type(exc).__name__}: {exc}")
        finally:
            _TRACE_WRITE_QUEUE.task_done()
            if item is not None:
                _TRACE_WRITE_PROGRESS.written()


def _ensure_trace_writer() -> None:
    """Start the shared writer once, OFF the turn event loop (backend init time)."""
    global _TRACE_WRITER_THREAD  # noqa: PLW0603
    if _TRACE_WRITER_THREAD is not None:
        return
    with _TRACE_WRITER_LOCK:
        if _TRACE_WRITER_THREAD is None:
            thread = threading.Thread(
                target=_trace_writer_loop, name="SemanticTraceWriter", daemon=True
            )
            thread.start()
            _TRACE_WRITER_THREAD = thread


class FileSemanticTraceBackend:
    """Append semantic events as JSONL, written OFF the calling thread.

    If ``path`` is a directory, events are split into
    ``<session_id>.semantic.jsonl`` files. If it is a file path, all
    events append to that file.

    ``emit`` serializes the FULL event on the caller (cheap CPU) then enqueues to
    the shared writer thread, so the turn event loop is never blocked by file I/O
    (the trace is ON by default). ``flush`` blocks until every event enqueued before
    it is written (tests/readers); ``close`` drains the whole queue (the shared daemon
    writer lives for the process). The durable trace always captures the FULL event;
    redaction/capping is a per-consumer projection applied elsewhere, never here.
    """

    name = "file"

    def __init__(self, path: Path) -> None:
        self.path = path
        if path.suffix.lower() in self._FILE_SUFFIXES:
            _seed_journal_seq([path])
        elif path.is_dir():
            _seed_journal_seq(sorted(path.glob("*.semantic.jsonl")))
            from clio_agent.gact.provenance.jsonl_rotation import (  # noqa: PLC0415
                register_retention_root,
            )

            register_retention_root(path)
        _ensure_trace_writer()

    # A configured path is a single JSONL file ONLY when it carries a recognised
    # trace-file extension; otherwise it is a directory of per-session files.
    # Plain ``Path.suffix`` truthiness misfires on directory paths that contain
    # dots -- e.g. a model-named grind dir ".../trace_..._qwopus3.5-9b-v3_sandiego"
    # whose ``.suffix`` is ".5-9b-v3_sandiego" -- which made the writer try to open
    # a directory as a file and silently drop every event (empty trace).
    _FILE_SUFFIXES = frozenset({".jsonl", ".json", ".ndjson", ".log"})

    def _path_for(self, event: SemanticEvent) -> Path:
        if self.path.suffix.lower() in self._FILE_SUFFIXES:
            return self.path
        from clio_agent.gact.trace_attribution import resolve_trace_scope  # noqa: PLC0415

        scope = resolve_trace_scope(event.session_id, event.workspace_id)
        return self.path / f"{scope}.semantic.jsonl"

    def emit(self, event: SemanticEvent) -> None:
        # Near-zero work on the caller (which may be the turn's event-loop thread):
        # just resolve the path + enqueue. Serialization + I/O happen in the writer.
        path = self._path_for(event)
        if path in _TRACE_ERASED:
            return  # its conversation was deleted
        if path in _TRACE_WRITE_FAILURES:
            raise TraceWriteError(path, _TRACE_WRITE_FAILURES[path])
        _TRACE_WRITE_PROGRESS.put((path, event))

    def forget_session(self, session_id: str) -> bool:
        """Delete a deleted conversation's trace file; whether it held one.

        Writes already queued for it are let through first, then the file is removed
        and later events for it are not written. A single shared trace file (a
        configured ``*.jsonl`` path) is not per conversation and is left as it is.

        Raises:
            OSError: The file could not be removed.
        """
        if self.path.suffix.lower() in self._FILE_SUFFIXES:
            return False
        path = self.path / f"{session_id}.semantic.jsonl"
        _TRACE_ERASED.add(path)
        _TRACE_WRITE_PROGRESS.wait_through_enqueued()
        _TRACE_HANDLES.release(path)
        _TRACE_WRITE_FAILURES.pop(path, None)
        target = Path(win_extended_path(os.path.abspath(path)))
        removed_active = False
        try:
            target.unlink()
            removed_active = True
        except FileNotFoundError:
            removed_active = False
        from clio_agent.gact.provenance.jsonl_rotation import (  # noqa: PLC0415
            forget_rotated_segments,
        )

        removed_rotated = forget_rotated_segments(self.path, session_id)
        return removed_active or removed_rotated > 0

    def flush(self) -> None:
        """Block until events enqueued before this call are written; raise a failed write."""
        _TRACE_WRITE_PROGRESS.wait_through_enqueued()
        for path, cause in list(_TRACE_WRITE_FAILURES.items()):
            if path == self.path or self.path in path.parents:
                raise TraceWriteError(path, cause)

    def session_events(self, session_id: str) -> Iterator[dict[str, Any]]:
        """Read this session's complete durable events in append order.

        A truncated or corrupt trace fails explicitly; recovery must never silently
        omit a context operation. Flush before reading so pending writes are visible.
        """
        from clio_agent.gact.semantic_events import SemanticEvent

        self.flush()
        path = self._path_for(
            SemanticEvent(
                event_type="trace.read", session_id=session_id, trace_id=f"session:{session_id}"
            )
        )
        readable = Path(win_extended_path(os.path.abspath(path)))  # a deep home passes MAX_PATH
        if not readable.exists():
            return
        with readable.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or not event.get("event_type"):
                        raise ValueError("Expected a semantic event")
                except (ValueError, TypeError) as exc:
                    raise TraceWriteError(
                        path, f"Unreadable event at line {number}: {exc}"
                    ) from exc
                if event.get("session_id") == session_id:
                    yield event

    def close(self) -> None:
        """Drain pending writes (the shared daemon writer lives for the process)."""
        _TRACE_WRITE_QUEUE.join()
