"""Session metadata records in clio-core: one record per session, a recent-first index.

:class:`~clio_agent.gact.sessions.SessionStore` used to keep every session's
metadata resident and rewrite the whole ``sessions.json`` on every change, so a
store after months of flow-heavy use paid O(sessions) per write and held every
row in memory from boot. This module owns the replacement, in the clio-core store
every other record lives in (ARC kind ``session_records``; no other store):

* **one record per session** (``row/<id>``: the session's metadata) -- a change to
  one session writes that one record;
* **an index of small columns** (workspace, parent, kind, archive bucket, status,
  title, created and interaction times) kept in :data:`INDEX_BUCKETS` bucket
  records (``index/<nn>``, a session's bucket fixed by a hash of its id). A change
  that moves an indexed column also rewrites its one bucket, about 1/64th of the
  index. The columns added since live beside each bucket in ``columns/<nn>``,
  which an older CLIO does not read (:mod:`~clio_agent.gact.session_index_columns`).
  The process holds the index in memory (a few hundred bytes per session,
  loaded with :data:`INDEX_BUCKETS` reads when the store is bound), ordered by
  recency, so every view is a query on it: a rail page after a keyset cursor
  (:meth:`SessionRecords.page`), a conversation's tree (:meth:`SessionRecords.family`),
  the sessions waiting on a person and their ancestors, named rows, a title search.
  Session records are read only for the rows a view returns.
* **writes in order, off the server loop.** Writes to each record go through one
  ordered writer (the newest body wins). A move, startup receipt or deletion need not
  block unrelated records. A caller off the server loop
  waits for its write to land; a caller on the server loop does not (a clio-core
  RPC must never block the loop, ``arc.loop_guard``): its write lands with the
  writer's next batch, readers in this process see it at once, and a failed batch
  is retried with a typed audit (:data:`WRITE_FAILED_REASON`).
* **before clio-core is bound** (unit tests, the seconds before a
  server's clio-core attach) the records live in memory. A server announces that
  a store is coming (:meth:`SessionRecords.expect_store`): until it is bound, a
  read off the loop waits for it and a read on the loop is a typed retryable
  :class:`SessionRecordsNotReadyError`.

The legacy ``sessions.json`` is imported once by the ``session_records_import``
store migration (:mod:`clio_agent.gact.store_migrations`), never by opening.

The rail order is the recency the wire shows (``last_interaction_at``, else
``created_at`` -- :func:`clio_agent.gact.protocol.v3.session.session_to_v3`),
newest first, ties broken by id. Page cursors are opaque and keyset-based.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from sortedcontainers import SortedList

from clio_agent import conf
from clio_agent.arc.batch_put import PutRecord
from clio_agent.arc.native_threads import run_on_native_thread
from clio_agent.errors import ClioError
from clio_agent.gact.session_index_columns import (
    EXTENSION_STALE_REASON,
    RecordColumns,
    base_values,
    decode_bucket,
    encode_bucket,
    extension_name,
    record_columns,
)
from clio_agent.gact.transcript_file import TranscriptNotReadyError
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:
    from clio_agent.gact.session_boot_cache import BootCacheWriter

logger = logging.getLogger(__name__)

#: The ARC record kind (``clio_agent.arc.storage.ARC_KINDS``).
KIND = "session_records"
#: How many index bucket records the index is split into.
INDEX_BUCKETS = 64
_ROW = "row/"
_BUCKET = "index/"

#: Typed reasons this module reports (no silent fallback).
LEGACY_IMPORTED_REASON = "session_records_legacy_imported"
LEGACY_UNREADABLE_REASON = "session_records_legacy_unreadable"
ROW_UNREADABLE_REASON = "session_record_unreadable"
WRITE_FAILED_REASON = "session_record_write_failed"
NOT_BOUND_REASON = "session_records_not_bound"
#: Seconds an off-loop read waits for the announced clio-core store to be bound.
_BIND_WAIT_SECONDS = 300.0
#: Point reads of a view's records issued together.
_READ_FANOUT = 16
#: Seconds the writer thread stays alive with nothing to write.
_IDLE_SECONDS = 5.0
#: Seconds an off-loop write waits for its batch to land before it is a typed error.
_WRITE_WAIT_SECONDS = 120.0

#: Stored statuses of a session that waits on a person (a permission or an answer).
WAITING_ON_PERSON: frozenset[str] = frozenset({"waiting_permission", "waiting_user"})


class InvalidCursorError(ValueError):
    """A page cursor that this server did not issue (or that was altered)."""

    reason = "invalid_cursor"


class SessionRecordsNotReadyError(TranscriptNotReadyError):
    """The session records' clio-core store is still attaching (a retryable 503), or
    was refused at boot with a typed ``reason`` the message explains."""

    def __init__(self, detail: str, reason: str = NOT_BOUND_REASON) -> None:
        super().__init__("", reason, detail)


class SessionDeleteWriteError(TimeoutError):
    """The delete receipt timed out; compensation concerns only the row and index."""

    def __init__(self, failure: TimeoutError, restore_error: TimeoutError | None = None) -> None:
        super().__init__(str(failure))
        self.failure = failure
        self.restore_error = restore_error


class SessionMoveWriteError(Exception):
    """The store refused a move; an unconfirmed restore needs both file locations."""

    def __init__(self, *, restore_unconfirmed: bool = False) -> None:
        super().__init__("Could not confirm session workspace ownership")
        self.restore_unconfirmed = restore_unconfirmed


@dataclass(frozen=True)
class PageQuery:
    """Which sessions a list or page reads; ``None`` filters are not applied."""

    workspace_id: Optional[str] = None
    archived: Optional[bool] = False
    kinds: Optional[frozenset[str]] = None
    parent_session_id: Optional[str] = None
    #: Only these session ids.
    ids: Optional[frozenset[str]] = None
    #: Only sessions in these stored statuses (``waiting_user``, ...).
    statuses: Optional[frozenset[str]] = None
    #: Case-insensitive substring of the title.
    search: Optional[str] = None
    #: Only sessions with an active goal or loop / an open execution gate.
    autonomous: Optional[bool] = None
    gated: Optional[bool] = None
    model_selected: Optional[bool] = None
    memory_runs: Optional[bool] = None
    limit: int = 50
    cursor: Optional[str] = None

    def matches(self, row: RecordColumns) -> bool:
        """Whether ``row`` passes every filter of this query."""
        return (
            (not self.workspace_id or row.workspace_id == self.workspace_id)
            and (self.archived is None or row.archived == self.archived)
            and (self.kinds is None or row.kind in self.kinds)
            and (self.statuses is None or row.status in self.statuses)
            and (self.ids is None or row.id in self.ids)
            and (not self.parent_session_id or row.parent_session_id == self.parent_session_id)
            and (not self.search or self.search.casefold() in row.title.casefold())
            and (self.autonomous is None or row.autonomous == self.autonomous)
            and (self.gated is None or row.gated == self.gated)
            and (self.model_selected is None or row.model_selected == self.model_selected)
            and (self.memory_runs is None or row.memory_runs == self.memory_runs)
        )


def encode_cursor(recent_at: str, session_id: str) -> str:
    """The opaque keyset cursor naming the last row of a page."""

    raw = json.dumps([recent_at, session_id], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """Decode a cursor from :func:`encode_cursor`; anything else is refused."""

    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, TypeError) as exc:
        raise InvalidCursorError(f"invalid session page cursor: {cursor!r}") from exc
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(part, str) for part in value)
    ):
        raise InvalidCursorError(f"invalid session page cursor: {cursor!r}")
    return value[0], value[1]


def bucket_of(session_id: str) -> str:
    """The index bucket record a session's columns live in."""
    return f"{_BUCKET}{zlib.crc32(session_id.encode()) % INDEX_BUCKETS:02d}"


class _MemoryRecords:
    """The records before a clio-core store is bound (and in unit tests)."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put_many(self, kind: str, records: Sequence[PutRecord]) -> None:
        for record in records:
            self.data[record.name] = record.data

    def get(self, kind: str, name: str) -> Optional[bytes]:
        return self.data.get(name)

    def delete(self, kind: str, name: str) -> None:
        self.data.pop(name, None)


class _Writer:
    """One ordered writer of record changes (the newest body per record wins)."""

    def __init__(self, store: Any, *, inline: bool = False) -> None:
        self.store = store
        self._inline = inline  # an in-process store: apply at once, no thread
        self._cond = threading.Condition()
        self._pending: dict[str, Optional[bytes]] = {}
        self._inflight: dict[str, Optional[bytes]] = {}  # taken, not yet confirmed
        self._submitted = 0
        self._landed = 0
        self._thread: Optional[threading.Thread] = None

    def peek(self, name: str) -> tuple[bool, Optional[bytes]]:
        """A pending (not yet landed) body: ``(True, body)``; a ``None`` body is a delete."""
        # Lock-free when nothing is queued: list pages peek every row from many reader
        # threads, and taking ``_cond`` for each made writers queue behind them. A
        # batch is published to ``_inflight`` before ``_pending`` is cleared, so
        # checking ``_pending`` first never misses a body between the two.
        if not self._pending and not self._inflight:
            return False, None
        with self._cond:
            for held in (self._pending, self._inflight):
                if name in held:
                    return True, held[name]
        return False, None

    def submit(self, changes: dict[str, Optional[bytes]]) -> int:
        with self._cond:
            self._submitted += 1
            ticket = self._submitted
            if self._inline:
                for name, data in changes.items():
                    if data is None:
                        self.store.delete(KIND, name)
                    else:
                        self.store.put_many(KIND, [PutRecord(name, data)])
                self._landed = ticket
                return ticket
            self._pending.update(changes)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="clio-session-records", daemon=True
                )
                self._thread.start()
            self._cond.notify_all()
        return ticket

    def wait(self, ticket: int, timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._landed >= ticket, timeout)

    def flush(self, timeout: float) -> bool:
        with self._cond:
            ticket = self._submitted
        return self.wait(ticket, timeout)

    def _apply(self, batch: dict[str, Optional[bytes]]) -> None:
        if puts := [PutRecord(name, data) for name, data in batch.items() if data is not None]:
            self.store.put_many(KIND, puts)
        for name in (name for name, data in batch.items() if data is None):
            self.store.delete(KIND, name)

    def _run(self) -> None:
        backoff = 0.5
        while True:
            with self._cond:
                if not self._cond.wait_for(lambda: bool(self._pending), _IDLE_SECONDS):
                    self._thread = None  # idle: the next submit starts a fresh writer
                    return
                batch = dict(self._pending)
                self._inflight = batch
                self._pending.clear()
                ticket = self._submitted
            try:
                # Idle writers retire: a persistent native thread keeps their clio-core fds.
                run_on_native_thread(partial(self._apply, batch))
            except (ClioError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
                # A store write failure: retried, and reported typed each time.
                stream_audit(
                    WRITE_FAILED_REASON,
                    reason=WRITE_FAILED_REASON,
                    records=len(batch),
                    error=repr(exc)[:300],
                )
                logger.warning(
                    "session records write failed reason=%s records=%d error=%r; retrying",
                    WRITE_FAILED_REASON,
                    len(batch),
                    exc,
                )
                with self._cond:
                    for name, data in batch.items():
                        self._pending.setdefault(name, data)  # a newer body wins
                    self._inflight = {}
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
                continue
            backoff = 0.5
            # Evidence of what each change wrote (the stream audit log, when enabled).
            stream_audit("session_records.write", records=sorted(batch))
            with self._cond:
                self._inflight = {}
                self._landed = max(self._landed, ticket)
                self._cond.notify_all()


WriteTickets = list[tuple[_Writer, int]]


def _on_server_loop() -> bool:
    from clio_agent.arc.loop_guard import on_server_loop  # noqa: PLC0415

    return on_server_loop()


class SessionRecords:
    """Session records plus their in-memory index. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._memory = _MemoryRecords()
        self._writer = _Writer(self._memory, inline=True)
        self._lifecycle_writer: _Writer | None = None
        self._bound_to: Any = None  # the store bind() was given (unprefixed)
        self._bound = threading.Event()
        self._expected = False
        #: ``(reason, message)`` once boot refused the store (it will never bind).
        self._refused: Optional[tuple[str, str]] = None
        self._columns: dict[str, RecordColumns] = {}
        self._recent: SortedList = SortedList()  # (recent_at, id)
        self._created: SortedList = SortedList()  # (created_at, id)
        self._children: dict[str, set[str]] = {}
        self._buckets: dict[str, set[str]] = {}
        # One counter per bucket, including body-only updates to a moving row.
        self._revisions: dict[str, int] = {}
        #: Rows whose extension columns were not loaded (indexed before they existed,
        #: or their bucket rewritten by an older CLIO): the column migration fills them.
        self._unfilled: set[str] = set()
        self._boot_cache: Optional[BootCacheWriter] = None
        self._boot_cache_loaded = False
        self._boot_bodies: dict[str, str] = {}

    # ---- binding ------------------------------------------------------------

    def set_boot_cache(self, path: Optional[Path]) -> None:
        """Load the read-through boot cache from ``path`` so warm reads succeed before bind."""
        from clio_agent.gact.session_boot_cache import (  # noqa: PLC0415
            BootCacheWriter,
            is_fresh_home,
            load_boot_cache,
        )

        self._boot_cache = None if path is None else BootCacheWriter(path, self._boot_snapshot)
        if path is None or self._bound.is_set():
            return
        loaded = load_boot_cache(path)
        if loaded is None:
            if not is_fresh_home(path):
                return
            with self._lock:
                if self._bound.is_set():
                    return
                self._boot_cache_loaded = True
            return
        rows, bodies = loaded
        with self._lock:
            if self._bound.is_set():
                return
            for row in rows:
                self._index(row)
            self._boot_bodies = dict(bodies)
            self._boot_cache_loaded = True

    def _fill_boot_cache(self, cache: BootCacheWriter) -> None:
        """Read the bodies the mirror does not hold yet, then write it (once, after bind)."""
        with self._lock:
            missing = [sid for sid in self._columns if sid not in self._boot_bodies]
        fetched = self.bodies_for(missing)
        with self._lock:
            for sid, body in fetched.items():
                if sid in self._columns:
                    self._boot_bodies.setdefault(sid, body)
        cache.mark()

    def _boot_snapshot(self) -> tuple[list[RecordColumns], dict[str, str]]:
        with self._lock:
            return list(self._columns.values()), dict(self._boot_bodies)

    def _mirror_changed(self) -> None:
        if self._boot_cache is not None and self._bound.is_set():
            self._boot_cache.mark()

    @property
    def bound(self) -> bool:
        """Whether the records live in a clio-core store (not only in memory)."""
        return self._bound.is_set()

    @property
    def readable(self) -> bool:
        """Whether a read returns now instead of waiting for the store to attach."""
        return (
            not self._expected
            or self._bound.is_set()
            or self._boot_cache_loaded
            or self._refused is not None
        )

    @property
    def mirrored(self) -> bool:
        """Whether a read answers from the boot mirror: clio-core has not attached yet."""
        return self._boot_cache_loaded and not self._bound.is_set()

    def wait_writable(self) -> None:
        """Wait for the announced store, as a write does, before reading a row to change."""
        self._ready()

    def expect_store(self) -> None:
        """Announce that a clio-core store will be bound: reads wait for it."""
        self._expected = True

    def refuse_store(self, reason: str, message: str) -> None:
        """Boot refused the store (typed ``reason``): reads fail at once with ``message``."""
        self._refused = (reason, message)

    def bind(
        self, store: Any, owns_legacy: Optional[Callable[[RecordColumns], bool]] = None
    ) -> None:
        """Move the records into ``store`` and load its index (off the server loop).

        On another CLIO home's clio-core daemon the records live under this home's
        name prefix (:func:`~clio_agent.arc.home_namespace.session_record_prefix`), and
        the bare rows ``owns_legacy`` recognises (written before the prefix existed) are
        adopted into it. A home on bare names stops listing rows another home adopted.
        """
        from clio_agent.arc import home_namespace  # noqa: PLC0415
        from clio_agent.gact import session_record_homes as homes  # noqa: PLC0415

        with self._lock:
            if self._bound.is_set() and self._bound_to is store:
                return
            carried = dict(self._memory.data)
            if self._boot_cache_loaded:
                self._columns.clear()
                self._recent.clear()
                self._created.clear()
                self._children.clear()
                self._buckets.clear()
                self._unfilled.clear()
                self._boot_bodies.clear()
                self._boot_cache_loaded = False
            prefix = home_namespace.session_record_prefix()
            scoped = homes.PrefixedStore(store, prefix) if prefix else store
            self._writer = _Writer(scoped)
            self._lifecycle_writer = _Writer(scoped)
            self._bound_to = store
            for number in range(INDEX_BUCKETS):
                bucket = f"{_BUCKET}{number:02d}"
                self._load(scoped.get(KIND, bucket), scoped.get(KIND, extension_name(bucket)))
            if prefix:
                homes.adopt_legacy(self, store, prefix.rstrip("/"), owns_legacy)
            else:
                homes.drop_claimed(self, store)
            if self._unfilled:
                # Read as defaults until the session_record_columns migration fills them.
                stream_audit(
                    EXTENSION_STALE_REASON, reason=EXTENSION_STALE_REASON, rows=len(self._unfilled)
                )
                logger.warning(
                    "session index rows without their extension columns reason=%s rows=%d",
                    EXTENSION_STALE_REASON,
                    len(self._unfilled),
                )
            if carried:
                # Records written before the store was bound (normally none).
                buckets = {name for name in carried if name.startswith(_BUCKET)}
                for bucket in buckets:
                    self._load(carried[bucket], carried.get(extension_name(bucket)))
                changes: dict[str, Optional[bytes]] = {
                    name: raw for name, raw in carried.items() if name.startswith(_ROW)
                }
                for bucket in buckets:
                    changes.update(self._bucket_bodies(bucket))
                self._writer.submit(changes)
                self._memory.data.clear()
            self._bound.set()
        if self._boot_cache is not None:
            threading.Thread(
                target=self._fill_boot_cache,
                args=(self._boot_cache,),
                name="clio-session-boot-cache-fill",
                daemon=True,
            ).start()

    def _load(self, base: Optional[bytes], extension: Optional[bytes]) -> None:
        rows, unfilled = decode_bucket(base, extension)
        for row in rows:
            self._index(row)
        self._unfilled |= unfilled

    def _ready_for_read(self) -> None:
        if self._refused is not None:
            raise SessionRecordsNotReadyError(self._refused[1], self._refused[0])
        if self.mirrored:
            return
        self._ready()

    def _ready(self) -> None:
        if not self._expected or self._bound.is_set():
            return
        if self._refused is not None:
            raise SessionRecordsNotReadyError(self._refused[1], self._refused[0])
        if _on_server_loop():
            raise SessionRecordsNotReadyError(
                "Conversations are stored in clio-core, which is still attaching. Retry shortly."
            )
        if not self._bound.wait(_BIND_WAIT_SECONDS):
            raise SessionRecordsNotReadyError(
                "Conversations are stored in clio-core, which did not attach in time."
            )

    def flush(self, timeout: float = _WRITE_WAIT_SECONDS) -> bool:
        """Wait until every submitted write has landed (shutdown, tests)."""
        deadline = time.monotonic() + timeout
        landed = self._writer.flush(timeout) and (
            self._lifecycle_writer is None
            or self._lifecycle_writer.flush(max(0, deadline - time.monotonic()))
        )
        if self._boot_cache is not None and self._bound.is_set():
            self._boot_cache.flush()
        return landed

    # ---- the index ------------------------------------------------------------

    def _index(self, row: RecordColumns) -> None:
        self._unindex(row.id)
        self._columns[row.id] = row
        self._recent.add((row.recent_at, row.id))
        self._created.add((row.created_at, row.id))
        if row.parent_session_id:
            self._children.setdefault(row.parent_session_id, set()).add(row.id)
        self._buckets.setdefault(bucket_of(row.id), set()).add(row.id)

    def _unindex(self, session_id: str) -> None:
        bucket = bucket_of(session_id)
        self._revisions[bucket] = self._revisions.get(bucket, 0) + 1
        self._unfilled.discard(session_id)
        old = self._columns.pop(session_id, None)
        if old is None:
            return
        self._recent.discard((old.recent_at, old.id))
        self._created.discard((old.created_at, old.id))
        self._buckets.get(bucket, set()).discard(old.id)
        siblings = self._children.get(old.parent_session_id)
        if siblings is not None:
            siblings.discard(old.id)
            if not siblings:
                self._children.pop(old.parent_session_id, None)

    def _bucket_bodies(self, bucket: str) -> dict[str, Optional[bytes]]:
        """Both records of ``bucket``: ``index/<nn>`` and its ``columns/<nn>``."""
        rows = (self._columns[sid] for sid in self._buckets.get(bucket, ()))
        return dict(encode_bucket(bucket, rows, self._unfilled))

    # ---- records ------------------------------------------------------------

    def _submit(self, changes: dict[str, bytes | None], *, lifecycle: bool = False) -> WriteTickets:
        """Under the index lock, keep each name on its writer until it lands.

        A slow lifecycle write must not delay Stop's own persistence. Never pass a
        pending body, including a shared index bucket or a timed-out restore.
        Both writers coalesce and retry in exactly the same way.
        """
        lane = self._lifecycle_writer
        if lane is None or (not lifecycle and lane.flush(0)):
            return [(self._writer, self._writer.submit(changes))]
        normal: dict[str, bytes | None] = {}
        isolated: dict[str, bytes | None] = {}
        for name, data in changes.items():
            if lane.peek(name)[0] or (lifecycle and not self._writer.peek(name)[0]):
                isolated[name] = data
            else:
                normal[name] = data
        return [
            (writer, writer.submit(batch))
            for writer, batch in ((self._writer, normal), (lane, isolated))
            if batch
        ]

    def _pending(self, name: str) -> tuple[bool, bytes | None]:
        pending = self._writer.peek(name)
        if pending[0] or self._lifecycle_writer is None:
            return pending
        return self._lifecycle_writer.peek(name)

    def row_pending(self, session_id: str) -> bool:
        """Whether a reader can still be seeing an unconfirmed session body."""
        with self._lock:
            return self._pending(_ROW + session_id)[0]

    def put(self, columns: RecordColumns, body: str) -> None:
        """Write one session's record (and its index bucket when a column moved)."""
        self.settle_write(self.submit_put(columns, body))

    def submit_put(
        self, columns: RecordColumns, body: str, *, lifecycle: bool = False
    ) -> WriteTickets:
        """Queue the indexed mutation under the session lock; wait only after releasing it."""
        self._ready()
        with self._lock:
            old = self._columns.get(columns.id)
            was_unfilled = columns.id in self._unfilled
            self._index(columns)
            changes: dict[str, Optional[bytes]] = {_ROW + columns.id: body.encode()}
            if old != columns or was_unfilled:
                bucket = bucket_of(columns.id)
                bodies = self._bucket_bodies(bucket)
                if old is not None and base_values(old) == base_values(columns):
                    bodies.pop(bucket)  # only extension columns moved: index/<nn> stands
                changes.update(bodies)
            ticket = self._submit(changes, lifecycle=lifecycle)
            if self._boot_cache is not None and self._bound.is_set():
                self._boot_bodies[columns.id] = body
        return ticket

    def settle_write(self, ticket: WriteTickets) -> None:
        """Confirm a queued update before returning to an off-loop caller."""
        self._settle(ticket)
        self._mirror_changed()

    def workspace_confirmed(self, sid: str, target: str) -> bool:
        """A same-target retry must not trust a stale bucket or an unlanded restore."""
        with self._lock:
            row = self._columns.get(sid)
            return (
                row is not None
                and row.workspace_id == target
                and not self._pending(_ROW + sid)[0]
                and not self._pending(bucket_of(sid))[0]
            )

    def submit_move(
        self, columns: dict[str, RecordColumns], bodies: dict[str, str]
    ) -> tuple[WriteTickets, dict[str, int]]:
        """Queue one family, remembering which complete bucket images it was based on."""
        if _on_server_loop():
            raise SessionMoveWriteError
        self._ready()
        changes: dict[str, bytes | None] = {
            _ROW + sid: body.encode() for sid, body in bodies.items()
        }
        with self._lock:
            unfilled = self._unfilled.difference(columns)
            if not columns.keys() <= self._columns.keys():
                raise SessionMoveWriteError
            buckets = {bucket_of(sid) for sid in columns}
            revisions = {bucket: self._revisions[bucket] for bucket in buckets}
            for bucket in revisions:
                rows = (columns.get(sid, self._columns[sid]) for sid in self._buckets[bucket])
                changes.update(encode_bucket(bucket, rows, unfilled))
            return self._submit(changes, lifecycle=True), revisions

    def settle_move(self, ticket: WriteTickets) -> None:
        """Wait outside both the session and the index lock."""
        if _on_server_loop():
            raise SessionMoveWriteError
        self._settle(ticket)

    def submit_restore(self, originals: dict[str, str]) -> WriteTickets:
        """Supersede even a late ticket with current source rows and current buckets."""
        with self._lock:
            restore: dict[str, bytes | None] = {
                _ROW + sid: body.encode() if sid in self._columns else None
                for sid, body in originals.items()
            }
            for bucket in {bucket_of(sid) for sid in originals}:
                restore.update(self._bucket_bodies(bucket))
            return self._submit(restore, lifecycle=True)

    def publish_move(
        self, columns: dict[str, RecordColumns], bodies: dict[str, str], revisions: dict[str, int]
    ) -> bool:
        """Reject a stale acknowledgement: a later write can replace a whole bucket."""
        with self._lock:
            if any(self._revisions[bucket] != rev for bucket, rev in revisions.items()):
                return False
            for row in columns.values():
                self._index(row)
            if self._boot_cache is not None and self._bound.is_set():
                self._boot_bodies.update(bodies)
        self._mirror_changed()
        return True

    def reindex(self, rows: Iterable[RecordColumns], attempted: Iterable[str] = ()) -> int:
        """Rewrite the index columns of stored sessions (records untouched); returns
        how many changed. Each touched bucket is written once. Every ``attempted`` id
        is filled afterwards: one whose record could not be read (reported by its
        reader) keeps the columns it has instead of staying owed."""

        self._ready()
        changed = 0
        with self._lock:
            buckets: set[str] = set()
            for columns in rows:
                if columns.id not in self._columns:
                    continue
                if self._columns[columns.id] != columns:
                    self._index(columns)
                    changed += 1
                elif columns.id not in self._unfilled:
                    continue
                self._unfilled.discard(columns.id)
                buckets.add(bucket_of(columns.id))
            for sid in attempted:
                if sid in self._unfilled:
                    self._unfilled.discard(sid)
                    buckets.add(bucket_of(sid))
            if not buckets:
                return 0
            changes: dict[str, Optional[bytes]] = {}
            for bucket in sorted(buckets):
                self._revisions[bucket] += 1
                changes.update(self._bucket_bodies(bucket))
            ticket = self._submit(changes)
        self._settle(ticket)
        return changed

    def unfilled_ids(self) -> list[str]:
        """The rows whose extension columns are not loaded (no record is read)."""
        with self._lock:
            return sorted(self._unfilled)

    def columns(self, query: PageQuery) -> list[RecordColumns]:
        """The index columns of every session matching ``query`` (no record is read)."""

        with self._lock:
            return [self._columns[sid] for sid in self.select(query)]

    def totals(self) -> dict[str, Any]:
        """Session counts by status and the summed counters, from the index alone."""

        self._ready_for_read()
        with self._lock:
            rows = list(self._columns.values())
        by_status: dict[str, int] = {}
        for row in rows:
            by_status[row.status] = by_status.get(row.status, 0) + 1
        return {
            "total": len(rows),
            "by_status": by_status,
            "messages": sum(row.message_count for row in rows),
            "tokens_input": sum(row.tokens_input for row in rows),
            "tokens_output": sum(row.tokens_output for row in rows),
            "cost_usd": sum(row.cost_usd for row in rows),
        }

    def delete(self, session_id: str) -> None:
        """Remove one session's record and its index entry."""
        self.settle_write(self.submit_delete(session_id))

    def submit_delete(self, session_id: str) -> WriteTickets:
        """Queue the row and index removal together; settle outside the session lock."""

        self._ready()
        with self._lock:
            self._unindex(session_id)
            self._boot_bodies.pop(session_id, None)
            bucket = bucket_of(session_id)
            return self._submit(
                {_ROW + session_id: None, **self._bucket_bodies(bucket)}, lifecycle=True
            )

    def _settle(self, tickets: WriteTickets) -> None:
        # In memory the write is done at once. Off the server loop the write is
        # committed before the caller goes on; on the loop it lands with the writer's
        # next batch (a clio-core RPC never blocks the loop).
        if self._writer.store is self._memory or _on_server_loop():
            return
        deadline = time.monotonic() + _WRITE_WAIT_SECONDS
        if not all(
            writer.wait(ticket, max(0, deadline - time.monotonic())) for writer, ticket in tickets
        ):
            raise TimeoutError(
                f"{WRITE_FAILED_REASON}: a session record did not land in clio-core within "
                f"{_WRITE_WAIT_SECONDS:.0f}s; the write keeps retrying"
            )

    def body(self, session_id: str) -> Optional[str]:
        """One session's stored record, or ``None``."""

        self._ready_for_read()
        if self.mirrored:
            return self._boot_bodies.get(session_id)
        if session_id not in self._columns:
            return None
        name = _ROW + session_id
        pending, data = self._pending(name)
        if not pending:
            data = self._writer.store.get(KIND, name)
        return None if data is None else data.decode()

    def bodies_for(self, ids: Iterable[str]) -> dict[str, str]:
        """The records of the named sessions (unknown ids are absent).

        Each record is one point read of clio-core; a page's reads are issued
        together (:data:`_READ_FANOUT` at a time) instead of one after another.
        """

        wanted = list(dict.fromkeys(ids))
        if self.mirrored:
            self._ready_for_read()
            return {sid: self._boot_bodies[sid] for sid in wanted if sid in self._boot_bodies}
        if len(wanted) <= 1 or self._writer.store is self._memory:
            pairs = [(sid, self.body(sid)) for sid in wanted]
        else:
            with ThreadPoolExecutor(min(_READ_FANOUT, len(wanted))) as pool:
                pairs = list(zip(wanted, pool.map(self.body, wanted), strict=True))
        return {sid: body for sid, body in pairs if body is not None}

    def ids(self) -> list[str]:
        """Every session id (no record is read)."""
        self._ready_for_read()
        with self._lock:
            return list(self._columns)

    def count(self) -> int:
        """How many sessions exist."""
        self._ready_for_read()
        return len(self._columns)

    def child_ids_by_parent(self) -> dict[str, list[str]]:
        """``{parent_session_id: [child ids]}`` (newest created first) from the index."""
        self._ready_for_read()
        with self._lock:
            return {
                parent: [
                    sid
                    for _created, sid in sorted(
                        ((self._columns[c].created_at, c) for c in children), reverse=True
                    )
                ]
                for parent, children in self._children.items()
            }

    def most_recent_id(self) -> Optional[str]:
        """The newest created session's id."""
        self._ready_for_read()
        with self._lock:
            return self._created[-1][1] if self._created else None

    def without_interaction_time(self) -> list[str]:
        """Ids of sessions written before ``last_interaction_at`` existed, still lacking it."""
        self._ready_for_read()
        with self._lock:
            return sorted(sid for sid, row in self._columns.items() if not row.interaction_known)

    # ---- queries ------------------------------------------------------------

    def select(self, query: PageQuery) -> list[str]:
        """Every session id matching ``query``, newest created first (no paging)."""

        self._ready_for_read()
        with self._lock:
            if query.ids is not None:
                rows = [self._columns[sid] for sid in query.ids if sid in self._columns]
                ordered = sorted(((r.created_at, r.id) for r in rows), reverse=True)
            else:
                ordered = list(reversed(self._created))
            return [sid for _created, sid in ordered if query.matches(self._columns[sid])]

    def page(self, query: PageQuery) -> tuple[list[str], Optional[str], int]:
        """One page of ids newest-interaction first, the next cursor, and the total."""

        self._ready_for_read()
        start = decode_cursor(query.cursor) if query.cursor else None
        limit = max(1, int(query.limit))
        with self._lock:
            ordered: Iterator[tuple[str, str]] = (
                self._recent.irange(maximum=start, inclusive=(True, False), reverse=True)
                if start is not None
                else reversed(self._recent)
            )
            found: list[RecordColumns] = []
            for _recent, sid in ordered:
                row = self._columns[sid]
                if query.matches(row):
                    found.append(row)
                    if len(found) > limit:
                        break
            total = sum(1 for row in self._columns.values() if query.matches(row))
        more = len(found) > limit
        found = found[:limit]
        last = found[-1] if found else None
        next_cursor = encode_cursor(last.recent_at, last.id) if more and last else None
        return [row.id for row in found], next_cursor, total

    def ancestors(self, ids: Iterable[str]) -> list[str]:
        """``ids`` and every ancestor of them (unknown ids dropped)."""

        self._ready_for_read()
        seen: dict[str, None] = {}
        with self._lock:
            for start in ids:
                sid = start
                while sid and sid in self._columns and sid not in seen:
                    seen[sid] = None
                    sid = self._columns[sid].parent_session_id
        return list(seen)

    def family(self, session_id: str) -> list[str]:
        """The tree ``session_id`` belongs to: its root first, then every descendant
        of the root (level by level, oldest first), then any ancestor not reached."""

        chain = self.ancestors([session_id])
        if not chain:
            return []
        with self._lock:
            tree: dict[str, None] = {chain[-1]: None}
            frontier = [chain[-1]]
            while frontier:
                level = sorted(
                    (self._columns[child].created_at, child)
                    for parent in frontier
                    for child in self._children.get(parent, ())
                    if child not in tree and child in self._columns
                )
                frontier = [child for _created, child in level]
                tree.update(dict.fromkeys(frontier))
        return [*tree, *(sid for sid in chain if sid not in tree)]

    def related_ids(self, family_of: str = "", waiting: Iterable[str] = ()) -> list[str]:
        """``family_of``'s tree (:meth:`family`); without it, the sessions waiting on a
        person (:data:`WAITING_ON_PERSON`, plus ``waiting``: sessions with an open request
        that parks no turn, such as a sandbox folder card) and every ancestor of them."""

        if family_of:
            return self.family(family_of)
        by_status = self.select(PageQuery(archived=None, statuses=WAITING_ON_PERSON))
        return self.ancestors(dict.fromkeys([*by_status, *waiting]))

    # ---- legacy import (the session_records_import store migration) -------

    def import_legacy(self, legacy_json: Optional[Path]) -> dict[str, Any]:
        """Import ``sessions.json``: every session not already present, in one batch.

        Idempotent, so an interrupted run can simply run again (present sessions are
        kept). An unreadable file is reported typed and raises, so the migration
        stays owed and a repaired file is imported by the next run. The file itself
        is never changed.
        """

        self._ready()
        if legacy_json is None or not legacy_json.is_file():
            return {"sessions": 0}
        try:
            raw = json.loads(legacy_json.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            stream_audit(
                LEGACY_UNREADABLE_REASON,
                reason=LEGACY_UNREADABLE_REASON,
                path=str(legacy_json),
                error=type(exc).__name__,
            )
            raise ValueError(f"{LEGACY_UNREADABLE_REASON}: {legacy_json}: {exc}") from exc
        from clio_agent.gact.sessions import Session  # noqa: PLC0415 - import cycle

        changes: dict[str, Optional[bytes]] = {}
        buckets: set[str] = set()
        with self._lock:
            for payload in raw.values() if isinstance(raw, dict) else ():
                if not isinstance(payload, dict):
                    continue
                try:
                    session = Session(**payload)
                except TypeError:
                    continue  # schema drift: the same per-row skip the JSON loader made
                if session.id in self._columns:
                    continue
                self._index(record_columns(session))
                changes[_ROW + session.id] = json.dumps(payload, sort_keys=True).encode()
                buckets.add(bucket_of(session.id))
            for bucket in buckets:
                changes.update(self._bucket_bodies(bucket))
            ticket = self._writer.submit(changes) if changes else 0
        if ticket and not self._writer.wait(ticket, _WRITE_WAIT_SECONDS):
            raise TimeoutError(f"{WRITE_FAILED_REASON}: the legacy import did not land")
        imported = sum(1 for name in changes if name.startswith(_ROW))
        stream_audit(
            LEGACY_IMPORTED_REASON,
            reason=LEGACY_IMPORTED_REASON,
            path=str(legacy_json),
            sessions=imported,
        )
        return {"sessions": imported}


def cache_capacity() -> int:
    """How many session rows stay resident (file -> env -> default)."""

    return max(
        1,
        conf.resolve(
            "sessions.cache_records",
            env="CLIO_SESSIONS_CACHE_RECORDS",
            default=1024,
            cast=conf.as_int,
        ),
    )


__all__ = [
    "INDEX_BUCKETS",
    "KIND",
    "InvalidCursorError",
    "PageQuery",
    "RecordColumns",
    "SessionDeleteWriteError",
    "SessionMoveWriteError",
    "SessionRecords",
    "SessionRecordsNotReadyError",
    "WAITING_ON_PERSON",
    "WriteTickets",
    "bucket_of",
    "cache_capacity",
    "decode_cursor",
    "encode_cursor",
    "record_columns",
]
