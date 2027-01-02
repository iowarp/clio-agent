"""Stable GACT session addresses and presentation/configuration metadata.

Tasks, assignment history, mail and input commitments live in the confirmed Core
hierarchy. This thread-safe store supplies session metadata and trusted startup
receipts. Each session is one clio-core record (:mod:`clio_agent.gact.session_records`),
imported once from a legacy ``sessions.json`` (``CLIO_SESSIONS_PATH`` overrides its
path). Records load on first use into a bounded cache. Public wire fields are projected
from the record; private approval and initialization fields never enter public updates.
"""

from __future__ import annotations

import asyncio
import builtins
import copy
import hashlib
import json
import logging
import threading
import uuid
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, get_args

from clio_agent.errors import ClioError
from clio_agent.gact.message_marks import merge_session_metadata
from clio_agent.gact.session_records import (
    PageQuery,
    SessionDeleteWriteError,
    SessionMoveWriteError,
    SessionRecords,
    WriteTickets,
    cache_capacity,
    record_columns,
)
from clio_agent.gact.types import Session as _WireSession
from clio_agent.plugins.modes import (
    CONVERSATION_MODES,
    DEFAULT_CONVERSATION_MODE,
    normalize_conversation_mode,
)

logger = logging.getLogger(__name__)

_MOVE_ERRORS = (ClioError, OSError, RuntimeError, ValueError, SessionMoveWriteError)

# Keep session ids namespaced so log scraping (and humans) can tell
# them apart from e.g. message ids at a glance.
_SESSION_ID_PREFIX = "sess_"
#: Server-owned approval profiles (never accepted from a public request): the SPOTTER
#: watcher's containment profile, the read-only side session, and the ephemeral
#: study-report writer side session (gact/side_sessions.py).
_SERVER_PROFILES = frozenset({"spotter-watcher", "read-only-side", "study-report-side"})
_TIME_LOCK = threading.Lock()
_LAST_TIME: datetime | None = None


def _require_creation_worker() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError("Trusted session initialization must run off the event loop")


def _utcnow_iso() -> str:
    """Return the current UTC time in ISO-8601 (microsecond precision).

    Microsecond precision matters for ordering: if two sessions are
    created within the same second (common in tests + batch imports),
    second-precision strings tie and ``list()`` can't sort them
    deterministically. Microseconds effectively never tie in single-
    process code.
    """

    global _LAST_TIME
    with _TIME_LOCK:
        now = datetime.now(timezone.utc)
        if _LAST_TIME is not None and now <= _LAST_TIME:
            now = _LAST_TIME + timedelta(microseconds=1)
        _LAST_TIME = now
        return now.isoformat()


def _default_store_path() -> Path:
    """Resolve server state, preserving an existing legacy store until migration."""

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    override = conf.resolve(
        "paths.sessions", env="CLIO_SESSIONS_PATH", default="", cast=conf.as_str
    ).strip()
    if override:
        return Path(override).expanduser()
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    if paths.allow_legacy_store_fallback("state"):
        legacy = Path.cwd() / ".clio" / "agent" / "sessions.json"
        if legacy.is_file():
            logger.warning(
                "Using legacy sessions at %s; migrate-paths relocates this store", legacy
            )
            return legacy
    return paths.server_state_dir() / "sessions.json"


#: Modes this record may hold on disk that the wire model no longer accepts,
#: mapped to the mode they are equivalent to.
#:
#: ``chat`` was deleted by P1.1 (#1063). That change is documented as
#: behaviour-preserving — "nothing ever checked mode==\"chat\", so it behaved
#: identically to ``edit``" — so this mapping restates an existing ruling
#: rather than inventing one. Every session written before #1063 carries it.
RETIRED_MODES: dict[str, str] = {"chat": "edit"}

#: Where an unrecognised mode lands. ``plan`` is the read-only mode: an
#: unknown value must never be resolved into MORE authority than it had, and
#: guessing ``edit`` would hand write access to a record we cannot interpret.
UNKNOWN_MODE_FALLBACK = "plan"

#: Modes the wire model accepts (clio_agent.gact.types.Session).
_WIRE_MODES = frozenset({"plan", "edit", "architect"})


def normalize_stored_mode(mode: str) -> str:
    """Map a stored mode onto one the wire model accepts.

    The write side stopped accepting some values without migrating what was
    already on disk (#1171). Reading must therefore tolerate what writing no
    longer produces, or every pre-existing session becomes unreadable.
    """

    if mode in _WIRE_MODES:
        return mode
    return RETIRED_MODES.get(mode, UNKNOWN_MODE_FALLBACK)


#: Statuses the wire model accepts (``clio_agent.gact.types.Session.status``),
#: read off that Literal so the two cannot drift apart.
SESSION_STATUSES: frozenset[str] = frozenset(
    get_args(_WireSession.model_fields["status"].annotation)
)

#: Where an unreadable stored status lands. A status we cannot interpret is not
#: evidence of health, so it resolves to ``error`` rather than to ``idle`` --
#: the same "never resolve into MORE authority" rule ``UNKNOWN_MODE_FALLBACK``
#: applies to modes.
UNKNOWN_STATUS_FALLBACK = "error"


def normalize_stored_status(status: str) -> str:
    """Map a stored status onto one the wire model accepts.

    ``SessionStore`` rows are a plain dataclass with ``status: str``, so nothing
    validated the value on the way in and a store written by an older (or
    buggier) build can hold anything. ``ListSessionsResponse`` DOES validate, so
    one unreadable row would 500 the whole listing for every other session.
    """

    return status if status in SESSION_STATUSES else UNKNOWN_STATUS_FALLBACK


def known_setting(name: str, value: str) -> str:
    """``value`` of the setting ``name``, or its default where a newer CLIO stored a word this one
    does not have. The default of ``approval_mode`` asks, which is what the gate does then."""

    field_info = _WireSession.model_fields[name]
    return value if value in get_args(field_info.annotation) else str(field_info.default)


#: Server-owned session metadata keys persisted for internal restart/history
#: machinery that must never appear in public wire views, exports, or snapshots.
PRIVATE_WIRE_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "pending_detached_offers",
        "resolved_connector_offers",
        "transcript_cleared_at",
    }
)


def strip_private_session_metadata(session_wire: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return a copy of ``session_wire`` with server-private metadata keys removed."""

    raw_meta = session_wire.get("metadata")
    if not isinstance(raw_meta, Mapping) or not any(
        key in raw_meta for key in PRIVATE_WIRE_METADATA_KEYS
    ):
        return dict(session_wire), False
    cleaned_meta = {
        key: value for key, value in raw_meta.items() if key not in PRIVATE_WIRE_METADATA_KEYS
    }
    return {**session_wire, "metadata": cleaned_meta}, True


@dataclass
class Session:
    """A single GACT v0.2 session record.

    Kept as a plain dataclass (not a Pydantic model) because the
    registry needs to serialise to JSON trivially and we control the
    shape explicitly — no validation needed at this layer.
    """

    id: str
    workspace_id: str
    title: str
    status: str = "idle"
    created_at: str = field(default_factory=_utcnow_iso)
    updated_at: str = field(default_factory=_utcnow_iso)
    last_interaction_at: str = ""
    message_count: int = 0
    parent_session_id: str = ""
    model: dict[str, str] = field(default_factory=dict)
    agent: dict[str, str] = field(default_factory=lambda: {"id": "main"})
    # cumulative token + cost rollup. Populated
    # from Prediction.tokens / cost_usd on every turn.
    tokens_input: int = 0
    tokens_output: int = 0
    cost_usd: float = 0.0
    # True once any turn accumulated onto cost_usd with a REAL cost source
    # (provider report or a price-table match). False means no turn has ever
    # produced a known cost for this session -- the wire projection serializes
    # cost_usd as null rather than an indistinguishable $0.00 (#775).
    cost_known: bool = False
    # The same rollup per ``account/model``: ``{ref: {tokens_input, tokens_output,
    # cost_usd, turns}}`` (the fleet's spend; docs/design/sdk/model-fleet.md).
    usage_by_model: dict[str, dict[str, Any]] = field(default_factory=dict)
    # iowarp/clio-agent — capabilities.plan_mode + edit_modes:
    # mode controls what the agent can do; edit_mode controls how
    # it proposes changes when it can. Default {edit, diff}.
    #
    #   plan       — read-only; permission gate denies any destructive op
    #                (built-in plan_acl rules), except the sole <plans>/*.md write
    #   edit       — full read+write authority; agent can modify files
    #   architect  — high-level plan + diff proposals; no direct file writes
    #
    # P1.1 #1063 deleted the ``chat`` mode: nothing ever checked mode=="chat", so
    # it behaved identically to ``edit`` — its removal is behavior-preserving and
    # the default moved to ``edit``.
    mode: str = "edit"
    conversation_mode: str = DEFAULT_CONVERSATION_MODE
    edit_mode: str = "diff"
    # iowarp/clio-agent #1034 — approval axis, ORTHOGONAL to ``mode``. One of
    # {ask, auto-edits, bypass, ai-review, spotter-ai}; default "ask" preserves
    # today's interactive-prompt behaviour. Literal validation lives on the wire model
    # (types.Session); the dataclass stores the raw string so a defaulted field
    # round-trips old persisted rows (asdict/Session(**payload)) with no
    # migration.
    approval_mode: str = "ask"
    # Server-owned approval refinement for internal executors. This field is
    # persisted so a standing child retains its authority after restart, but
    # ``to_wire`` removes it and no public create/update request accepts it.
    # The public approval mode therefore remains truthful while the dedicated
    # SPOTTER watcher can contain an anomaly without acquiring blanket bypass.
    approval_profile: str = ""
    # Trusted child creation identity; immutable through public session updates.
    # It names creation metadata, never an execution/retry policy.
    creation_digest: str = ""
    creation_lifecycle_confirmed: bool = False
    # A missing legacy receipt is unknown, never permission to replay a hook.
    creation_hook_state: str = "unknown"
    # Routing override. "auto" runs the LM-based router; "chat" forces
    # every turn through the chat path; "experts" rejects chat/none
    # routes (raises a routing error) so users can lock the session
    # to data/analysis/visualization work. Default "auto" preserves
    # historical behaviour.
    routing_mode: str = "auto"
    metadata: dict[str, Any] = field(default_factory=dict)
    # iowarp/gact-tui §audit/E-14: archive bucket toggle. Sessions with
    # archived=True drop out of the active list (GET /v1/sessions
    # defaults to archived=False) but stay browsable via
    # GET /v1/sessions?archived=true. Pin / fork-lineage / autorename
    # state lives in `metadata`.
    archived: bool = False

    def to_wire(self) -> dict[str, Any]:
        """JSON-serialisable dict matching SPEC §4.2's optional-
        field-friendly shape (no nulls where the client expects
        empty)."""

        wire = asdict(self)
        wire["mode"] = normalize_stored_mode(self.mode)
        wire["conversation_mode"] = normalize_conversation_mode(self.conversation_mode)
        wire["status"] = normalize_stored_status(self.status)
        for name in ("approval_mode", "edit_mode", "routing_mode"):
            wire[name] = known_setting(name, wire[name])
        wire.pop("approval_profile", None)
        wire.pop("creation_digest", None)
        wire.pop("creation_lifecycle_confirmed", None)
        wire.pop("creation_hook_state", None)
        wire.pop("usage_by_model", None)
        # cost_known is bookkeeping, not part of the wire contract -- it
        # decides whether cost_usd is a real number or null, never rides
        # along itself (#775: no turn ever reporting a cost must read as
        # unknown here too, matching the v3 projection's cost_known check).
        if not wire.pop("cost_known", False):
            wire["cost_usd"] = None
        metadata = wire.get("metadata")
        if isinstance(metadata, dict):
            for key in PRIVATE_WIRE_METADATA_KEYS:
                metadata.pop(key, None)
        return wire


_ROLLBACK_STAMP_CAP = 4096


def session_rollback_stamp(session: Any) -> tuple[int, str, str, int] | None:
    """Return an immutable rollback stamp from ``session.metadata``, or None if unrewound."""
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, Mapping) and isinstance(session, Mapping):
        meta = session.get("metadata")
    if not isinstance(meta, Mapping):
        return None
    rb_history = meta.get("rollback_history")
    last_rb = meta.get("last_rollback")
    if not rb_history and not last_rb:
        return None
    rb_count = len(rb_history) if isinstance(rb_history, list) else (1 if last_rb else 0)
    # Peer recovery explicitly restores None after a first interrupted rewind.
    # Only legacy rows missing the key should reuse the audit tail's discard stamp.
    if "last_rollback" not in meta and isinstance(rb_history, list) and rb_history:
        tail = rb_history[-1]
        if isinstance(tail, Mapping):
            last_rb = tail
    if not isinstance(last_rb, Mapping):
        return (rb_count, "", "", 0)
    occurred_at = str(last_rb.get("occurred_at") or "")
    target_id = str(last_rb.get("target_message_id") or "")
    raw_count = last_rb.get("restored_message_count")
    restored_count = int(raw_count) if isinstance(raw_count, int) else 0
    return (rb_count, occurred_at, target_id, restored_count)


def session_clear_stamp(session: Any) -> str | None:
    """Return the persisted transcript clear timestamp from ``session.metadata``, or None."""
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, Mapping) and isinstance(session, Mapping):
        meta = session.get("metadata")
    if not isinstance(meta, Mapping):
        return None
    raw = meta.get("transcript_cleared_at")
    return raw if isinstance(raw, str) and raw else None


def _session_bodies(rows: Mapping[str, Session]) -> dict[str, str]:
    return {sid: json.dumps(asdict(row), sort_keys=True) for sid, row in rows.items()}


class SessionStore:
    """Thread-safe session registry over one clio-core record per session.

    The records (:mod:`clio_agent.gact.session_records`) live in memory until a
    clio-core store is bound (:meth:`bind_store`; the app binds the process ARC's
    store, ``store=`` binds at once). ``path`` names the legacy ``sessions.json``
    the ``session_records_import`` store migration imports. Every mutation writes
    only the changed session's record.
    """

    def __init__(self, path: Optional[Path] = None, *, store: Any = None) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._move_lock = threading.Lock()
        self._records = SessionRecords()
        if store is not None:
            self._records.bind(store)
        elif path is not None:
            from clio_agent.gact.session_boot_cache import BOOT_CACHE_FILENAME  # noqa: PLC0415

            self._records.set_boot_cache(path.with_name(BOOT_CACHE_FILENAME))
        # Rows load on first use. The LRU bounds what stays resident; the weak map
        # keeps one object per session while any caller still holds it, so an
        # update is never applied to a stale copy of a row someone is reading.
        self._cache: OrderedDict[str, Session] = OrderedDict()
        self._identity: weakref.WeakValueDictionary[str, Session] = weakref.WeakValueDictionary()
        self._cache_cap = cache_capacity()
        self._lifecycle_observer: Callable[[str, Session], None] | None = None
        self._initializing: set[str] = set()
        self._deleting: set[str] = set()
        # Bumped by every row write/forget (under ``self._lock``); ``_written`` keeps
        # each session's latest stamp so an unlocked row read can tell whether a
        # write raced it (:meth:`_load_rows`).
        self._write_stamp = 0
        self._written: dict[str, int] = {}
        # Lightweight rollback and clear stamps per seen session so evicted sessions
        # need no cold re-read to check whether they have rewound or cleared history.
        self._rollback_stamps: OrderedDict[str, tuple[int, str, str, int] | None] = OrderedDict()
        self._clear_stamps: OrderedDict[str, str | None] = OrderedDict()
        self._rollback_guards: weakref.WeakValueDictionary[str, threading.RLock] = (
            weakref.WeakValueDictionary()
        )

    # ---- lifecycle ----------------------------------------------------

    def set_lifecycle_observer(self, observer: Callable[[str, Session], None] | None) -> None:
        """Install the app-owned semantic lifecycle bridge."""
        self._lifecycle_observer = observer

    def _observe_lifecycle(self, event_type: str, session: Session) -> None:
        # The lifecycle record is clio-core's: a failure is the caller's error.
        observer = self._lifecycle_observer
        if observer is not None:
            observer(event_type, session)

    # ---- rows (caller holds ``self._lock``) -----------------------------

    def _decode(self, sid: str, body: str) -> Optional[Session]:
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise TypeError("session record must be a JSON object")
            allowed = {f.name for f in fields(Session)}
            return Session(**{k: v for k, v in payload.items() if k in allowed})
        except (TypeError, ValueError) as exc:
            # Schema drift, or a record clio-core damaged (FN-14): this one row is
            # unreadable and reported; every other session keeps working.
            from clio_agent.gact.session_record_damage import note_unreadable  # noqa: PLC0415

            note_unreadable(sid, exc)
            return None

    def _record_rollback_stamp(self, session: Session) -> tuple[int, str, str, int] | None:
        stamp = session_rollback_stamp(session)
        self._rollback_stamps[session.id] = stamp
        self._rollback_stamps.move_to_end(session.id)
        while len(self._rollback_stamps) > _ROLLBACK_STAMP_CAP:
            self._rollback_stamps.popitem(last=False)
        return stamp

    def _record_clear_stamp(self, session: Session) -> str | None:
        stamp = session_clear_stamp(session)
        self._clear_stamps[session.id] = stamp
        self._clear_stamps.move_to_end(session.id)
        while len(self._clear_stamps) > _ROLLBACK_STAMP_CAP:
            self._clear_stamps.popitem(last=False)
        return stamp

    def _remember(self, session: Session) -> Session:
        self._identity[session.id] = session
        self._cache[session.id] = session
        self._cache.move_to_end(session.id)
        while len(self._cache) > self._cache_cap:
            self._cache.popitem(last=False)
        self._record_rollback_stamp(session)
        self._record_clear_stamp(session)
        return session

    def _sessions(self, ids: "builtins.list[str]") -> "builtins.list[Session]":
        missing = [sid for sid in ids if (self._cache.get(sid) or self._identity.get(sid)) is None]
        mirrored = self._records.mirrored
        bodies = self._records.bodies_for(missing)
        rows: builtins.list[Session] = []
        for sid in ids:
            held = self._cache.get(sid) or self._identity.get(sid)
            if held is None and sid in bodies and (held := self._decode(sid, bodies[sid])):
                if not mirrored:
                    self._identity[sid] = held
                    self._record_rollback_stamp(held)
                    self._record_clear_stamp(held)
            if held is not None:
                rows.append(held)
        return rows

    def _load_rows(self, ids: "builtins.list[str]") -> "builtins.list[Session]":
        """:meth:`_sessions` without holding ``self._lock`` across the store reads.

        The bodies are read (one clio-core read each) and decoded unlocked, so a
        burst of list requests does not queue every other session read and write
        behind its store round trips. Rows are adopted under the lock: a row someone
        holds wins, and a body whose session was written or forgotten after the read
        began is read again under the lock, so a stale body never replaces a write.
        A row read from the boot mirror is shown and not adopted (:meth:`_row`).
        """

        with self._lock:
            stamp = self._write_stamp
            missing = [
                sid for sid in ids if (self._cache.get(sid) or self._identity.get(sid)) is None
            ]
        mirrored = self._records.mirrored
        bodies = self._records.bodies_for(missing) if missing else {}
        decoded = {sid: self._decode(sid, body) for sid, body in bodies.items()}
        with self._lock:
            rows: builtins.list[Session] = []
            for sid in ids:
                held = self._cache.get(sid) or self._identity.get(sid)
                if held is None:
                    if self._written.get(sid, 0) > stamp:
                        held = self._row(sid)
                    elif (held := decoded.get(sid)) is not None and not mirrored:
                        self._identity[sid] = held
                        self._record_rollback_stamp(held)
                        self._record_clear_stamp(held)
                if held is not None:
                    rows.append(held)
            return rows

    def _mark_written(self, sid: str) -> None:
        self._write_stamp += 1
        self._written[sid] = self._write_stamp

    def bind_store(self, store: Any, owns_legacy: Any = None) -> None:
        """Keep the records in clio-core ``store`` (off the server loop): SessionRecords.bind."""
        self._records.bind(store, owns_legacy)

    def expect_store(self) -> None:
        """A clio-core store will be bound: reads wait for it (a server's boot)."""
        self._records.expect_store()

    readable = property(lambda self: self._records.readable)  # a read returns without waiting

    def flush(self, timeout: float = 120.0) -> bool:
        """Wait until every session write has landed in the store."""
        return self._records.flush(timeout)

    def _row(self, sid: str) -> Optional[Session]:
        held = self._cache.get(sid) or self._identity.get(sid)
        if held is not None:
            return self._remember(held)
        # Before clio-core attaches the body is the boot mirror's, which can be older than
        # the record after a crash: it is shown once and never kept, so the next read after
        # the attach is clio-core's. Asked before the read: an attach in between only costs
        # one more read.
        mirrored = self._records.mirrored
        body = self._records.body(sid)
        session = None if body is None else self._decode(sid, body)
        return session if session is None or mirrored else self._remember(session)

    def _queue(self, session: Session, *, lifecycle: bool = False) -> WriteTickets:
        """Update the resident row and order its storage write under the same lock."""
        self._mark_written(session.id)
        try:
            tickets = self._records.submit_put(
                record_columns(session),
                json.dumps(asdict(session), sort_keys=True),
                lifecycle=lifecycle,
            )
        except BaseException:
            self._forget(session.id)
            raise
        self._remember(session)
        return tickets

    def _persist(
        self, session: Session, *, after_unlock: ExitStack, lifecycle: bool = False
    ) -> None:
        """Confirm this write after releasing the registry lock, before the next effect."""
        tickets = self._queue(session, lifecycle=lifecycle)
        after_unlock.callback(self._confirm, session.id, self._write_stamp, tickets)

    def _confirm(self, sid: str, stamp: int, tickets: WriteTickets) -> None:
        try:
            self._records.settle_write(tickets)
        except BaseException:
            with self._lock:
                if self._written.get(sid) == stamp:
                    self._forget(sid)
            raise

    def _forget(self, sid: str) -> None:
        self._mark_written(sid)
        self._cache.pop(sid, None)
        self._identity.pop(sid, None)
        self._rollback_stamps.pop(sid, None)
        self._clear_stamps.pop(sid, None)

    def peek_rollback_stamp(self, sid: str) -> tuple[bool, tuple[int, str, str, int] | None]:
        """Return ``(known, stamp)`` purely from memory without reading clio-core."""
        with self._lock:
            held = self._cache.get(sid) or self._identity.get(sid)
            if held is not None:
                return True, self._record_rollback_stamp(held)
            if sid in self._rollback_stamps:
                self._rollback_stamps.move_to_end(sid)
                return True, self._rollback_stamps[sid]
            return False, None

    def peek_clear_stamp(self, sid: str) -> tuple[bool, str | None]:
        """Return ``(known, transcript_cleared_at)`` purely from memory without clio-core I/O."""
        with self._lock:
            held = self._cache.get(sid) or self._identity.get(sid)
            if held is not None:
                return True, self._record_clear_stamp(held)
            if sid in self._clear_stamps:
                self._clear_stamps.move_to_end(sid)
                return True, self._clear_stamps[sid]
            return False, None

    def peek_parent_chain(self, sid: str, *, max_hops: int = 16) -> tuple[bool, tuple[str, ...]]:
        """Return ``(known, ancestors)`` from resident rows only, without clio-core I/O."""
        with self._lock:
            ancestors: list[str] = []
            seen = {sid}
            cur_sid = sid
            while len(ancestors) < max_hops:
                held = self._cache.get(cur_sid) or self._identity.get(cur_sid)
                if held is None:
                    return False, ()
                parent_sid = held.parent_session_id
                if not parent_sid or parent_sid in seen:
                    break
                seen.add(parent_sid)
                ancestors.append(parent_sid)
                cur_sid = parent_sid
            return True, tuple(ancestors)

    def rollback_guard(self, sid: str) -> threading.RLock:
        """Order final publication against rollback metadata changes for this session only."""
        with self._lock:
            return self._rollback_guards.setdefault(sid, threading.RLock())

    def rollback_stamp(self, sid: str) -> tuple[int, str, str, int] | None:
        """Return ``sid``'s rollback stamp using cached state or one point read."""
        with self._lock:
            held = self._cache.get(sid) or self._identity.get(sid)
            if held is not None:
                return self._record_rollback_stamp(held)
            if sid in self._rollback_stamps:
                self._rollback_stamps.move_to_end(sid)
                return self._rollback_stamps[sid]
            session = self._row(sid)
            return None if session is None else session_rollback_stamp(session)

    def clear_stamp(self, sid: str) -> str | None:
        """Return ``sid``'s transcript clear stamp using cached state or one point read."""
        with self._lock:
            held = self._cache.get(sid) or self._identity.get(sid)
            if held is not None:
                return self._record_clear_stamp(held)
            if sid in self._clear_stamps:
                self._clear_stamps.move_to_end(sid)
                return self._clear_stamps[sid]
            session = self._row(sid)
            return None if session is None else session_clear_stamp(session)

    # ---- CRUD ---------------------------------------------------------

    def create(
        self,
        *,
        workspace_id: str,
        title: str = "",
        metadata: Optional[dict[str, Any]] = None,
        parent_session_id: str = "",
        model: Optional[dict[str, str]] = None,
        agent: Optional[dict[str, str]] = None,
        mode: str = "edit",
        conversation_mode: str = DEFAULT_CONVERSATION_MODE,
        edit_mode: str = "diff",
        routing_mode: str = "auto",
        approval_mode: str = "ask",
        approval_profile: str = "",
        creation_id: str = "",
        creation_digest: str = "",
        defer_initialization: bool = False,
    ) -> Session:
        """Create a new session. Returns the freshly-minted record.

        ``routing_mode`` mirrors the same validation as ``update()`` so a
        client can pre-lock a fresh session to a non-default routing mode
        (e.g. issue #25's ``reasoning_only``) without an extra PATCH.

        Trusted conversation owners may supply a stable creation identity and
        request digest. A matching existing child is returned without replaying
        completed initialization or replacing human-edited settings. Known
        unfinished initialization resumes; an admitted hook without a confirmed
        receipt reports uncertainty. Trusted children defer startup to their
        session-owned worker; preparing a row never starts model execution.
        """

        if bool(creation_id) != bool(creation_digest) or (
            creation_digest
            and (
                len(creation_digest) != 64
                or any(c not in "0123456789abcdef" for c in creation_digest)
            )
        ):
            raise ValueError("Reusable session creation requires its trusted identity and digest")
        if defer_initialization and not creation_id:
            raise ValueError("Deferred initialization requires trusted session creation")
        if creation_id and not defer_initialization:
            _require_creation_worker()
        sid = _SESSION_ID_PREFIX + (
            hashlib.sha256(creation_id.encode()).hexdigest()[:32]
            if creation_id
            else uuid.uuid4().hex[:12]
        )
        now = _utcnow_iso()
        valid_routing_modes = {"auto", "chat", "experts", "reasoning_only"}
        valid_approval_modes = {"ask", "auto-edits", "bypass", "ai-review", "spotter-ai"}
        sess = Session(
            id=sid,
            workspace_id=workspace_id,
            title=title or f"session {sid[-6:]}",
            status="idle",
            created_at=now,
            updated_at=now,
            last_interaction_at=now,
            metadata=dict(metadata or {}),
            parent_session_id=parent_session_id,
            model=dict(model or {}),
            agent=dict(agent or {"id": "main"}),
            mode=mode if mode in {"plan", "edit", "architect"} else "edit",
            conversation_mode=normalize_conversation_mode(conversation_mode),
            edit_mode=edit_mode if edit_mode in {"diff", "whole", "patch"} else "diff",
            routing_mode=routing_mode if routing_mode in valid_routing_modes else "auto",
            approval_mode=approval_mode if approval_mode in valid_approval_modes else "ask",
            approval_profile=(approval_profile if approval_profile in _SERVER_PROFILES else ""),
            creation_digest=creation_digest,
            creation_hook_state="pending" if creation_id else "unknown",
        )
        with ExitStack() as after_unlock, self._lock:
            if sid in self._deleting:
                raise RuntimeError("Session deletion is still running")
            existing = self._row(sid)
            if existing is not None:
                if (
                    not creation_id
                    or existing.creation_digest != creation_digest
                    or existing.workspace_id != workspace_id
                    or existing.parent_session_id != parent_session_id
                    or existing.agent != sess.agent
                    or existing.approval_profile != sess.approval_profile
                ):
                    raise ValueError("Session creation identity was reused with different work")
                # Reconfirm the original address, then resume only initialization
                # that is known unfinished. Completed work is never repeated.
                sess = existing
            self._persist(sess, after_unlock=after_unlock)
        if defer_initialization:
            return sess
        if creation_id:
            return self.initialize(sid)
        return self._finish_creation(sess)

    def initialize(self, sid: str, *, cancel_event: threading.Event | None = None) -> Session:
        """Initialize a prepared child on its exclusive worker, without holding task locks.

        An unconfirmed admitted hook is never replayed. Concurrent initialization
        fails immediately instead of blocking a shared worker or repeating effects.
        """
        _require_creation_worker()
        with ExitStack() as after_unlock, self._lock:
            sess = self._row(sid)
            if sess is None:
                raise ValueError("Prepared session is unavailable")
            if not sess.creation_digest:
                return sess
            # A terminal state can already be queued but not yet confirmed.
            if sid in self._initializing:
                raise RuntimeError("Session initialization is already running")
            if sess.creation_hook_state in {"completed", "interrupted"}:
                if not sess.creation_lifecycle_confirmed:
                    raise ValueError("Session initialization receipts are inconsistent")
                # A timed-out receipt can still be in the retrying writer's read overlay.
                if self._records.row_pending(sid):
                    self._persist(sess, after_unlock=after_unlock, lifecycle=True)
                return sess
            self._initializing.add(sid)
        try:
            return self._finish_creation(sess, cancel_event=cancel_event)
        finally:
            with self._lock:
                self._initializing.discard(sid)

    def _finish_creation(
        self, sess: Session, *, cancel_event: threading.Event | None = None
    ) -> Session:
        sid, trusted = sess.id, bool(sess.creation_digest)
        from clio_agent.hooks import lifecycle  # noqa: PLC0415

        if cancel_event is not None and cancel_event.is_set():
            raise lifecycle.SessionStartStopped
        try:
            if not trusted or not sess.creation_lifecycle_confirmed:
                if trusted and self._lifecycle_observer is None:
                    raise RuntimeError("Trusted session creation requires its lifecycle observer")
                self._observe_lifecycle("session.created", sess)
                if trusted:
                    with ExitStack() as after_unlock, self._lock:
                        sess.creation_lifecycle_confirmed = True
                        self._persist(sess, after_unlock=after_unlock, lifecycle=True)
        except BaseException:
            # Trusted task creation can already have a confirmed Core event
            # whose reply was lost. Retain its stable address for reconciliation.
            if trusted:
                raise
            # No session exists that clio-core has no record of.
            self._remove(sid, rollback_creation=True)
            raise
        # Reuse known-unattempted initialization. An admitted hook with no
        # completion receipt is uncertain and must never be replayed by reuse.
        if cancel_event is not None and cancel_event.is_set():
            raise lifecycle.SessionStartStopped
        # No hook can run: no 'started' receipt, so a crash here leaves 'pending' (re-run).
        receipted = not trusted or lifecycle.may_run_at_start(sid)
        if trusted and sess.creation_hook_state != "pending":
            raise RuntimeError(
                f"SessionStart effects are unconfirmed for {sid}; inspect before retrying"
            )
        if trusted and receipted:
            try:
                with ExitStack() as after_unlock, self._lock:
                    sess.creation_hook_state = "started"
                    self._persist(sess, after_unlock=after_unlock, lifecycle=True)
            except BaseException:
                # No dispatch happened. Order the correction after any late 'started'
                # write; a restart that sees only 'started' still refuses replay.
                with self._lock:
                    current = self._identity.get(sid, sess)
                    current.creation_hook_state = "pending"
                    self._queue(current, lifecycle=True)
                raise
        try:
            context = lifecycle.session_started(sess, cancel_event) if receipted else ""
        except lifecycle.SessionStartStopped as error:
            if trusted and error.cleanup_confirmed:
                with ExitStack() as after_unlock, self._lock:
                    sess.creation_hook_state = (
                        "interrupted" if error.invocation_started else "pending"
                    )
                    self._persist(sess, after_unlock=after_unlock, lifecycle=True)
            raise
        if trusted:
            with ExitStack() as after_unlock, self._lock:
                sess.creation_hook_state = "completed"
                self._persist(sess, after_unlock=after_unlock, lifecycle=True)
        lifecycle.keep_context(self, sid, context)
        return sess

    def get(self, sid: str) -> Optional[Session]:
        with self._lock:
            return self._row(sid)

    def snapshot(self, sid: str) -> Session | None:
        """Return an independent, atomically captured metadata row for preparation."""
        with self._lock:
            session = self._row(sid)
            return copy.deepcopy(session) if session is not None else None

    def startup_retirement_error(self, sid: str) -> str | None:
        """Report missing physical proof; unknown effects alone do not imply a live process."""
        with self._lock:
            session = self._row(sid)
            if session is None:
                return "Session startup evidence is unavailable; settlement remains unconfirmed."
            if session.creation_digest and session.creation_hook_state == "started":
                return "SessionStart process settlement is unconfirmed; no replay or successor was launched."
        return None

    def page(self, query: PageQuery) -> tuple["builtins.list[Session]", Optional[str], int]:
        """One page newest interaction first, the next cursor, the total (bad cursor:
        :class:`~clio_agent.gact.session_records.InvalidCursorError`)."""

        ids, next_cursor, total = self._records.page(query)
        return self._load_rows(ids), next_cursor, total

    def select(self, query: PageQuery) -> "builtins.list[Session]":
        """Every session matching ``query`` (no paging), newest created first."""

        return self._load_rows(self._records.select(query))

    def related(
        self, *, family_of: str = "", waiting: Iterable[str] = ()
    ) -> "builtins.list[Session]":
        """``family_of``'s tree, else who waits on a person (:meth:`SessionRecords.related_ids`)."""
        return self._load_rows(self._records.related_ids(family_of, waiting))

    def import_legacy(self) -> dict[str, Any]:
        """Import the legacy ``sessions.json`` (the store migration's body; idempotent)."""
        return self._records.import_legacy(self._path)

    def ids(self, query: PageQuery | None = None) -> "builtins.list[str]":
        """Every session id (matching ``query``), from the index: no row is read."""
        # The index has its own lock; holding the row lock too would queue this
        # behind every row read and write.
        return self._records.ids() if query is None else self._records.select(query)

    @property
    def index(self) -> SessionRecords:
        """The session index: columns, totals and unfilled rows, without a row read."""
        return self._records

    def reindex(self, ids: "builtins.list[str]") -> int:
        """Recompute (fill) the named sessions' index columns from their rows."""
        with self._lock:
            rows = [record_columns(row) for row in self._sessions(ids)]
            return self._records.reindex(rows, attempted=ids)

    def child_ids_by_parent(self) -> dict[str, "builtins.list[str]"]:
        """``{parent id: [child ids]}`` from the parent column, without reading rows."""

        return self._records.child_ids_by_parent()  # the index's own lock (see ids)

    def most_recent(self) -> Optional[Session]:
        """The newest created session, or ``None``."""

        with self._lock:
            sid = self._records.most_recent_id()
            return None if sid is None else self._row(sid)

    def _remove(self, sid: str, *, rollback_creation: bool = False) -> Session | None:
        """Hide the queued deletion from writers, retaining its row for a failed erase."""
        self._records.wait_writable()
        with self._lock:
            existing = self._row(sid)
            if existing is None:
                return None
            if sid in self._initializing:
                raise RuntimeError("Session initialization is still running")
            tickets = self._records.submit_delete(sid)
            self._deleting.add(sid)
            self._forget(sid)
        try:
            self._records.settle_write(tickets)
        except BaseException as exc:
            if rollback_creation:
                raise
            # Supersede even a late delete with the original row and current bucket.
            # A queued restore is visible to readers but is not a storage receipt.
            with self._lock:
                restore = self._queue(existing, lifecycle=True)
            if not isinstance(exc, TimeoutError):
                raise
            try:
                self._records.settle_write(restore)
            except TimeoutError as rollback:
                raise SessionDeleteWriteError(exc, rollback) from rollback
            raise SessionDeleteWriteError(exc) from exc
        finally:
            with self._lock:
                self._deleting.discard(sid)
        return existing

    def delete(self, sid: str) -> bool:
        existing = self._remove(sid)
        if existing is not None:
            from clio_agent import run_secrets  # noqa: PLC0415

            run_secrets.forget(sid)  # what a script gave this conversation ends with it
            # P2.3 SessionEnd lifecycle hook (observation): fires exactly once, only
            # when a session actually existed and was removed.
            from clio_agent.hooks import lifecycle  # noqa: PLC0415

            lifecycle.session_ended(existing)
            self._observe_lifecycle("session.deleted", existing)
        return existing is not None

    def move_workspace(
        self, target: str, moves: Mapping[str, dict[str, Any] | None]
    ) -> builtins.list[Session]:
        """Publish the staged family's workspace changes together, off the server loop."""
        if not target or not moves:
            raise ValueError("Expected a workspace and sessions to move")
        self._records.wait_writable()
        with self._move_lock:
            # Keep the source objects resident until confirmation. Ordinary edits
            # still update them while the move waits for storage.
            with self._lock:
                current: dict[str, Session] = {}
                for sid in moves:
                    row = self._row(sid)
                    if row is None:
                        raise SessionMoveWriteError
                    current[sid] = row
            try:
                # Rebase once on a concurrent edit. Under continued contention
                # restore the latest source state and return a retryable failure.
                for _ in range(2):
                    with self._lock:
                        updated = current.copy()
                        for sid, move in moves.items():
                            row = current[sid]
                            prior = move["from_workspace_id"] if move is not None else target
                            if row.workspace_id != prior or self._identity.get(sid) is not row:
                                raise SessionMoveWriteError
                            if move is None:
                                continue
                            updated[sid] = replace(
                                row,
                                workspace_id=target,
                                metadata=merge_session_metadata(
                                    row.metadata, {"last_workspace_move": move}
                                ),
                                updated_at=_utcnow_iso(),
                            )
                        columns = {sid: record_columns(row) for sid, row in updated.items()}
                        bodies = _session_bodies(updated)
                        ticket, revisions = self._records.submit_move(columns, bodies)
                    self._records.settle_move(ticket)
                    with self._lock:
                        if not self._records.publish_move(columns, bodies, revisions):
                            continue
                        for sid, row in current.items():
                            row.metadata = updated[sid].metadata
                            row.workspace_id = target
                            row.updated_at = updated[sid].updated_at
                            self._mark_written(sid)
                            self._remember(row)
                        return [row for sid, row in current.items() if moves[sid] is not None]
                raise SessionMoveWriteError
            except _MOVE_ERRORS as exc:
                try:
                    with self._lock:
                        latest = {sid: self._identity.get(sid, row) for sid, row in current.items()}
                        restore = self._records.submit_restore(_session_bodies(latest))
                    self._records.settle_move(restore)
                except _MOVE_ERRORS as rollback:
                    raise SessionMoveWriteError(restore_unconfirmed=True) from rollback
                raise SessionMoveWriteError from exc

    def update(
        self,
        sid: str,
        *,
        title: Optional[str] = None,
        expected_title: Optional[str] = None,
        status: Optional[str] = None,
        message_count: Optional[int] = None,
        add_tokens_input: int = 0,
        add_tokens_output: int = 0,
        add_cost_usd: Optional[float] = None,
        usage_totals: tuple[int, int, float, bool] | None = None,
        usage_by_model: Optional[dict[str, dict[str, Any]]] = None,
        mode: Optional[str] = None,
        conversation_mode: Optional[str] = None,
        edit_mode: Optional[str] = None,
        routing_mode: Optional[str] = None,
        approval_mode: Optional[str] = None,
        approval_profile: Optional[str] = None,
        model: Optional[dict[str, str]] = None,
        agent: Optional[dict[str, str]] = None,
        metadata_patch: Optional[dict[str, Any]] = None,
        expected_metadata: Optional[Mapping[str, Any]] = None,
        archived: Optional[bool] = None,
        workspace_id: Optional[str] = None,
    ) -> Optional[Session]:
        """Mutate a session in place.

        Any field left ``None`` is untouched. With ``expected_metadata``, nothing is changed
        and ``None`` is returned unless the metadata still has those values. ``workspace_id`` re-homes the
        session (``POST /v1/sessions/{sid}/move`` owns the guards and the
        session-owned state that follows it); an empty value is refused. ``metadata_patch``
        merges into existing metadata; message marks merge per ID,
        other keys shallowly, without clobbering the rest. The
        ``add_tokens_*`` / ``add_cost_usd`` params accumulate onto
        the session rollup — pass a turn's numbers after each
        forward() call. ``add_cost_usd=None`` (the default) means "no cost
        source for this turn" and leaves ``cost_usd``/``cost_known``
        untouched; pass a real float (0.0 included) only when the turn
        actually produced one, which is what flips ``cost_known`` True.
        ``usage_totals`` replaces that projection with fixed totals, allowing a
        finalized turn to retry a failed flush without accumulating twice.
        """

        changes_branch = metadata_patch is not None and (
            "last_rollback" in metadata_patch or "rollback_history" in metadata_patch
        )
        self._records.wait_writable()  # a change is made to clio-core's row, not the mirror's
        guard = self.rollback_guard(sid) if changes_branch else nullcontext()
        with guard, ExitStack() as after_unlock, self._lock:
            sess = self._row(sid)
            if sess is None:
                return None
            if expected_metadata is not None and any(
                (sess.metadata or {}).get(key) != value for key, value in expected_metadata.items()
            ):
                return None
            if approval_profile is not None:
                if approval_profile and approval_profile not in _SERVER_PROFILES:
                    raise ValueError("Unknown server-owned approval profile")
                sess.approval_profile = approval_profile
            if title is not None:
                if expected_title is not None and sess.title != expected_title:
                    return None
                sess.title = title
            if status is not None:
                # Every other closed vocabulary below is guarded; ``status`` was
                # not, and a dataclass field takes anything. An invented status
                # persists silently and only detonates at the wire boundary,
                # where it 500s the listing for every OTHER session. Refuse it
                # here -- loudly, because the caller is server code with a bug,
                # not a client sending bad input.
                if status not in SESSION_STATUSES:
                    raise ValueError(
                        f"session status {status!r} is outside the wire vocabulary "
                        f"{sorted(SESSION_STATUSES)}"
                    )
                sess.status = status
            if message_count is not None:
                sess.message_count = message_count
            if add_tokens_input:
                sess.tokens_input += add_tokens_input
            if add_tokens_output:
                sess.tokens_output += add_tokens_output
            if add_cost_usd is not None:
                sess.cost_usd += add_cost_usd
                sess.cost_known = True
            if usage_totals is not None:
                sess.tokens_input, sess.tokens_output, sess.cost_usd, sess.cost_known = usage_totals
            if usage_by_model is not None:
                sess.usage_by_model = {ref: dict(row) for ref, row in usage_by_model.items()}
            if mode is not None and mode in {"plan", "edit", "architect"}:
                sess.mode = mode
            if conversation_mode is not None and conversation_mode in CONVERSATION_MODES:
                sess.conversation_mode = conversation_mode
            if edit_mode is not None and edit_mode in {"diff", "whole", "patch"}:
                sess.edit_mode = edit_mode
            if routing_mode is not None and routing_mode in {
                "auto",
                "chat",
                "experts",
                "reasoning_only",
            }:
                sess.routing_mode = routing_mode
            if approval_mode is not None and approval_mode in {
                "ask",
                "auto-edits",
                "bypass",
                "ai-review",
                "spotter-ai",
            }:
                sess.approval_mode = approval_mode
            if model is not None:
                sess.model = dict(model)
            if agent is not None:
                sess.agent = dict(agent)
            if metadata_patch is not None:
                # Readers retain Session rows after get() releases the store lock.
                # Publish a new mapping so an in-flight wire projection can finish
                # iterating its old metadata while task/mail writers patch the row.
                sess.metadata = merge_session_metadata(sess.metadata, metadata_patch)
            if archived is not None:
                sess.archived = bool(archived)
            if workspace_id is not None:
                if not workspace_id:
                    raise ValueError("a session's workspace_id cannot be empty")
                sess.workspace_id = workspace_id
            now = _utcnow_iso()
            if message_count is not None:
                sess.last_interaction_at = now
            sess.updated_at = now
            self._persist(sess, after_unlock=after_unlock)
            return sess

    def sessions_without_interaction_time(self) -> "builtins.list[Session]":
        """Rows that predate ``last_interaction_at`` and still lack it.

        The transcript store answers when each was last used (the ``messages/`` file's
        mtime, or the last atom message with ``transcript.file`` off) and hands the
        answers to :meth:`settle_interaction_times`. Read from the indexed
        ``interaction_known`` column, so a store with none reads no row.
        """

        with self._lock:
            rows = [self._row(sid) for sid in self._records.without_interaction_time()]
        return [row for row in rows if row is not None and not row.last_interaction_at]

    def settle_interaction_times(self, times: Mapping[str, str]) -> None:
        """Record recovered interaction times for rows that still lack one.

        A row that gained a real interaction time meanwhile (a new message) keeps it.
        """

        for sid, when in times.items():
            with ExitStack() as after_unlock, self._lock:
                session = self._row(sid)
                if session is not None and not session.last_interaction_at and when:
                    session.last_interaction_at = when
                    self._persist(session, after_unlock=after_unlock)

    # ---- introspection hooks (for /v1/memory/stats + tests) ----------

    def count(self) -> int:
        with self._lock:
            return self._records.count()
