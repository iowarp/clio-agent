"""A persisted per-session index of a session's A2UI parts.

A session's surfaces, their action records and the reasons a part was set aside
are a fold of its ``a2ui`` and ``a2ui_action`` parts. Those parts are a small
slice of the transcript, but reading them from the transcript meant reading the
whole message ledger, and a client that lists pending interactions for a
session and its children asks for them on every poll. Each poll then loaded
every child's ledger, which pushed the other sessions out of the resident set
and loaded them again on the next poll.

This index keeps that slice by itself, one file per session::

    <state root>/a2ui-index/<session>.json      the index
    <state root>/a2ui-index/<session>.pending   a write is in progress

The index holds, in ledger order, every message that carries an A2UI-family
part: its ``id``, ``turn_id`` and ``created_at`` and those parts as stored.
:class:`~clio_agent.gact.a2ui_store.A2UIStore` folds exactly the parts the
ledger would have given it, so surfaces and degradations do not change.

The transcript stays the source of truth. The writers that change a ledger
(``session_store`` append, replace and clear, the turn's final message and an
accepted human message) report each confirmed change here. A change is
bracketed by the ``.pending`` marker, so a process that stops between the
transcript write and the index write leaves the marker behind and the next
read rebuilds the index. A session with no index (one created before this
index existed, or one whose index could not be kept) is rebuilt once from its
ledger, read without making it resident, and the index (empty or not) is then
written so later reads use it.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Optional

from clio_agent.gact.routes.session_a2ui_preservation import PRESERVATION_MARKER
from clio_agent.platform_paths import atomic_write_text

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import Message

logger = logging.getLogger(__name__)

INDEX_VERSION = 1
INDEX_DIRNAME = "a2ui-index"
A2UI_PART_TYPES = frozenset({"a2ui", "a2ui_action"})

# A rebuild that a concurrent write overtakes is read again, at most this many
# times; the last read is still served, just not stored.
_REBUILD_ATTEMPTS = 3


@dataclass(frozen=True)
class _Entry:
    """One ledger message that carries A2UI-family parts."""

    message_id: str
    turn_id: str
    created_at: str
    parts: tuple[Any, ...]
    synthetic: str = ""
    preserved_by: str = ""
    metadata_recorded: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.message_id, self.turn_id)


class _SessionState:
    """What this process knows about one session's index.

    ``loaded`` means ``entries`` reflects the file: ``None`` then means there is
    no usable index and the next read rebuilds it. ``generation`` changes with
    every tracked ledger write, so a rebuild can tell whether a write overtook
    it. ``keep_marker`` holds the ``.pending`` marker when a stale index file
    could not be removed, so the next process rebuilds it too.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.loaded = False
        self.entries: Optional[list[_Entry]] = None
        self.generation = 0
        self.inflight = 0
        self.rebuilding = 0
        self.keep_marker = False


def _carries_a2ui(message: Any) -> bool:
    return any(
        getattr(part, "type", "") in A2UI_PART_TYPES
        for part in (getattr(message, "parts", None) or [])
    )


def _entry(message: Any) -> _Entry:
    raw_meta = getattr(message, "metadata", None)
    if isinstance(raw_meta, Mapping):
        synthetic = str(raw_meta.get("synthetic") or "")
        preserved_by = str(raw_meta.get("preserved_by") or "")
        metadata_recorded = True
    else:
        synthetic = ""
        preserved_by = ""
        metadata_recorded = False
    return _Entry(
        message_id=str(getattr(message, "id", "") or ""),
        turn_id=str(getattr(message, "turn_id", "") or ""),
        created_at=str(getattr(message, "created_at", "") or ""),
        parts=tuple(
            part
            for part in (getattr(message, "parts", None) or [])
            if getattr(part, "type", "") in A2UI_PART_TYPES
        ),
        synthetic=synthetic,
        preserved_by=preserved_by,
        metadata_recorded=metadata_recorded,
    )


def _entries_from(messages: Iterable[Any]) -> list[_Entry]:
    return [_entry(message) for message in messages if _carries_a2ui(message)]


def _flatten(entries: list[_Entry]) -> list[Any]:
    return [part for entry in entries for part in entry.parts]


def _safe_name(session_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in session_id)


class A2UISurfaceIndex:
    """The per-session A2UI part index under ``root``."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._guard = threading.Lock()
        self._states: dict[str, _SessionState] = {}
        self._forgotten: set[str] = set()

    # ---- paths and state ------------------------------------------------ #

    def _paths(self, session_id: str) -> tuple[Path, Path]:
        safe = _safe_name(session_id)
        return self._root / f"{safe}.json", self._root / f"{safe}.pending"

    def _state(self, session_id: str) -> _SessionState:
        with self._guard:
            state = self._states.get(session_id)
            if state is None:
                state = _SessionState()
                self._states[session_id] = state
            return state

    def _read_file(self, session_id: str, path: Path) -> Optional[list[_Entry]]:
        from clio_agent.gact.parts import Part  # noqa: PLC0415

        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            logger.warning("A2UI index unreadable session=%s path=%s", session_id, path)
            return None
        try:
            payload = json.loads(text)
            if payload.get("version") != INDEX_VERSION or payload.get("session_id") != session_id:
                return None
            return [
                _Entry(
                    message_id=str(row["id"]),
                    turn_id=str(row.get("turn_id") or ""),
                    created_at=str(row.get("created_at") or ""),
                    parts=tuple(Part.model_validate(part) for part in row["parts"]),
                    synthetic=str(row["synthetic"])
                    if isinstance(row.get("synthetic"), str)
                    else "",
                    preserved_by=str(row["preserved_by"])
                    if isinstance(row.get("preserved_by"), str)
                    else "",
                    metadata_recorded=(
                        isinstance(row.get("synthetic"), str)
                        and isinstance(row.get("preserved_by"), str)
                    ),
                )
                for row in payload["messages"]
            ]
        except (AttributeError, KeyError, TypeError, ValueError):
            logger.warning("A2UI index unparsable session=%s path=%s", session_id, path)
            return None

    def _load_locked(self, state: _SessionState, session_id: str) -> Optional[list[_Entry]]:
        if state.loaded:
            return state.entries
        state.loaded = True
        path, marker = self._paths(session_id)
        if state.inflight == 0 and marker.exists():
            # A write began and never finished (the process stopped mid-write).
            self._invalidate_locked(state, session_id)
            return None
        state.entries = self._read_file(session_id, path)
        return state.entries

    def _invalidate_locked(self, state: _SessionState, session_id: str) -> None:
        state.loaded = True
        state.entries = None
        state.generation += 1
        path, _marker = self._paths(session_id)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            state.keep_marker = True
            logger.warning("A2UI index could not be removed session=%s path=%s", session_id, path)

    def _persist_locked(self, state: _SessionState, session_id: str, entries: list[_Entry]) -> bool:
        if session_id in self._forgotten:
            return False
        path, marker = self._paths(session_id)
        serialized_rows: list[dict[str, Any]] = []
        for entry in entries:
            row: dict[str, Any] = {
                "id": entry.message_id,
                "turn_id": entry.turn_id,
                "created_at": entry.created_at,
                "parts": [part.model_dump(mode="json") for part in entry.parts],
            }
            if entry.metadata_recorded:
                row["synthetic"] = entry.synthetic
                row["preserved_by"] = entry.preserved_by
            serialized_rows.append(row)
        payload = {
            "version": INDEX_VERSION,
            "session_id": session_id,
            "messages": serialized_rows,
        }
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        except (OSError, TypeError, ValueError):
            logger.exception("A2UI index write failed session=%s path=%s", session_id, path)
            self._invalidate_locked(state, session_id)
            return False
        state.loaded = True
        state.entries = entries
        state.keep_marker = False
        if state.inflight == 0:
            # A marker a stopped process left behind is answered by this write.
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                logger.warning("A2UI index marker not removed session=%s", session_id)
        return True

    # ---- write side ------------------------------------------------------ #

    @contextmanager
    def writing(self, session_id: str, message: Any = None) -> Iterator[None]:
        """Bracket one transcript write that may change this session's index.

        ``message`` is the one message being appended or re-recorded; omit it for
        a whole-ledger replace or clear. A message with no A2UI part that the
        index does not hold cannot change the index and is not bracketed.
        """

        state = self._enter(session_id, message)
        try:
            yield
        except BaseException:
            if state is not None:
                self._exit(state, session_id, failed=True)
            raise
        if state is not None:
            self._exit(state, session_id, failed=False)

    def _enter(self, session_id: str, message: Any) -> Optional[_SessionState]:
        state = self._state(session_id)
        _path, marker = self._paths(session_id)
        with state.lock:
            entries = self._load_locked(state, session_id)
            if message is not None and not _carries_a2ui(message) and not state.rebuilding:
                key = _entry(message).key
                if not entries or all(entry.key != key for entry in entries):
                    return None
            try:
                self._root.mkdir(parents=True, exist_ok=True)
                marker.touch()
            except OSError:
                logger.warning("A2UI index marker not written session=%s", session_id)
            state.inflight += 1
            state.generation += 1
            return state

    def _exit(self, state: _SessionState, session_id: str, *, failed: bool) -> None:
        _path, marker = self._paths(session_id)
        with state.lock:
            state.inflight -= 1
            state.generation += 1
            if failed:
                # Whether the transcript changed is unknown: rebuild from it.
                self._invalidate_locked(state, session_id)
            if state.inflight == 0 and not state.keep_marker:
                try:
                    marker.unlink(missing_ok=True)
                except OSError:
                    logger.warning("A2UI index marker not removed session=%s", session_id)

    def note_message(
        self,
        session_id: str,
        message: "Message",
        rows: Any,
        *,
        newly_recorded: bool,
        ordered: bool,
    ) -> None:
        """Mirror one projected message (``transcript_recording.project_message``).

        ``rows`` is the session's resident ledger after the projection placed the
        message, or ``None`` when the ledger is not resident. With it, the index is
        that ledger's A2UI slice. Without it, a new message appended at the end is
        appended here too; any other placement is not knowable from the index
        alone, so the index is dropped and rebuilt from the record on next read.
        """

        state = self._state(session_id)
        with state.lock:
            entries = self._load_locked(state, session_id)
            if entries is None:
                return  # no index yet: the first read builds it from the record
            key = _entry(message).key
            matched = any(entry.key == key for entry in entries)
            if not matched and not _carries_a2ui(message):
                return
            if rows is not None:
                updated = _entries_from(list(rows))
            elif newly_recorded and not ordered and not matched:
                updated = [*entries, _entry(message)]
            else:
                self._invalidate_locked(state, session_id)
                return
            self._persist_locked(state, session_id, updated)

    def note_replaced(self, session_id: str, messages: list[Any]) -> None:
        """Record a whole-ledger replace: the index becomes ``messages``' A2UI slice."""

        state = self._state(session_id)
        with state.lock:
            self._persist_locked(state, session_id, _entries_from(messages))

    def note_cleared(self, session_id: str) -> None:
        """Record a cleared ledger: an empty index."""

        state = self._state(session_id)
        with state.lock:
            self._persist_locked(state, session_id, [])

    def forget(self, session_id: str) -> None:
        """Remove a deleted session's index and marker."""

        with self._guard:
            self._forgotten.add(session_id)
            state = self._states.pop(session_id, None)
        if state is not None:
            with state.lock:
                state.generation += 1
        for path in self._paths(session_id):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("A2UI index not removed session=%s path=%s", session_id, path)

    # ---- read side ------------------------------------------------------- #

    def entries(
        self, session_id: str, read_ledger: Callable[[], Optional[list[Any]]]
    ) -> Optional[list[_Entry]]:
        """Return the session's indexed A2UI-bearing message entries in ledger order.

        Reads the index. When there is none, ``read_ledger`` (a read that does not
        keep the ledger resident) rebuilds it, and the rebuilt index is stored
        unless a write overtook the read; that read is then repeated.

        Returns ``None`` when the ledger is unavailable (``read_ledger()`` returns
        ``None``), when the session was forgotten, when persistence fails and
        invalidates the index, or when all ``_REBUILD_ATTEMPTS`` are overtaken by
        concurrent writes, so callers never mistake an unavailable or stale
        rebuild for an authoritative empty or current index.
        """

        for _attempt in range(_REBUILD_ATTEMPTS):
            state = self._state(session_id)
            with state.lock:
                entries = self._load_locked(state, session_id)
                if entries is not None:
                    return list(entries)
                generation = state.generation
                state.rebuilding += 1
            try:
                rows = read_ledger()
            finally:
                with state.lock:
                    state.rebuilding -= 1
            if rows is None:
                return None
            built = _entries_from(rows)
            with state.lock:
                current = state.loaded and state.entries is None
                with self._guard:
                    owned = self._states.get(session_id) is state
                    forgotten = session_id in self._forgotten
                if forgotten:
                    return None
                if owned and current and state.generation == generation and not state.inflight:
                    if self._persist_locked(state, session_id, built):
                        return list(built)
                    return None
        return None

    def parts(self, session_id: str, read_ledger: Callable[[], Optional[list[Any]]]) -> list[Any]:
        """Return the session's A2UI-family parts in ledger order."""

        entries = self.entries(session_id, read_ledger)
        if entries is not None:
            return _flatten(entries)
        rows = read_ledger()
        return _flatten(_entries_from(rows)) if rows is not None else []


def surface_index(app: "FastAPI") -> Optional[A2UISurfaceIndex]:
    """The app's A2UI part index, or ``None`` when the app has none."""

    index = getattr(getattr(app, "state", None), "a2ui_surface_index", None)
    return index if isinstance(index, A2UISurfaceIndex) else None


@contextmanager
def tracking_write(app: "FastAPI", session_id: str, message: Any = None) -> Iterator[None]:
    """:meth:`A2UISurfaceIndex.writing` for ``app``, a no-op without an index."""

    index = surface_index(app)
    if index is None:
        yield
        return
    with index.writing(session_id, message):
        yield


@dataclass(frozen=True)
class _StreamedA2UIMessage:
    """Minimal message stub carrying only A2UI-family parts from a chunk scan."""

    id: str
    turn_id: str
    created_at: str
    parts: list[Any]
    metadata: Optional[dict[str, Any]] = None


def scan_a2ui_messages_from_lane(arc: Any, session_id: str) -> Optional[list[_StreamedA2UIMessage]]:
    """Scan ``MESSAGE_PART_SCOPE`` one chunk at a time, retaining only A2UI parts.

    Keeps peak memory O(1 chunk) instead of materializing multi-gigabyte legacy
    transcripts in memory when rebuilding an absent A2UI index. Returns ``None``
    when the canonical segment store is unavailable.
    """
    from clio_agent.arc.lane_chunking import lane_scopes  # noqa: PLC0415
    from clio_agent.arc.lane_generations import current_base  # noqa: PLC0415
    from clio_agent.gact.part_atoms import (  # noqa: PLC0415
        MESSAGE_PART_SCOPE,
        retracted_part_ids,
    )
    from clio_agent.gact.transcript_pages import _read_chunk  # noqa: PLC0415
    from clio_agent.gact.types import Part  # noqa: PLC0415

    store = getattr(arc, "_segments", None)
    if store is None:
        return None

    ordered_keys: list[str] = []
    meta_by_msg: dict[str, tuple[str, str]] = {}
    parts_by_msg: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    metadata_by_msg: dict[str, dict[str, Any]] = {}
    retract_atoms: list[dict[str, Any]] = []

    def _record_message_metadata(msg_id: str, envelope: Any) -> None:
        if not isinstance(envelope, Mapping):
            return
        raw_meta = envelope.get("metadata")
        if not isinstance(raw_meta, Mapping):
            return
        prev = metadata_by_msg.get(msg_id)
        if prev is not None and prev.get("synthetic") == PRESERVATION_MARKER:
            return
        metadata_by_msg[msg_id] = dict(raw_meta)

    with store._lock_for(session_id, MESSAGE_PART_SCOPE):
        base = current_base(store, session_id, MESSAGE_PART_SCOPE)
        scopes = lane_scopes(store, session_id, base)
        for scope in scopes:
            chunk = _read_chunk(store, session_id, scope)
            for seg in chunk:
                if seg.status != "live" or not isinstance(seg.content, dict):
                    continue
                atom = seg.content
                kind = atom.get("kind")
                role = str(atom.get("atom_role") or "")
                if kind == "retract" or role == "retract":
                    retract_atoms.append(atom)
                    continue
                msg_id = str(atom.get("message_id") or "")
                if role == "envelope":
                    if msg_id in parts_by_msg:
                        _record_message_metadata(msg_id, atom.get("message"))
                    continue
                part = atom.get("part")
                if not isinstance(part, dict) or part.get("type") not in A2UI_PART_TYPES:
                    continue
                if msg_id not in parts_by_msg:
                    ordered_keys.append(msg_id)
                    parts_by_msg[msg_id] = []
                    meta_by_msg[msg_id] = (
                        str(atom.get("turn_id") or ""),
                        str(atom.get("created_at") or ""),
                    )
                _record_message_metadata(msg_id, atom.get("message"))
                parts_by_msg[msg_id].append((seg.logical_time, part))

    retracted = retracted_part_ids(retract_atoms) if retract_atoms else set()
    out: list[_StreamedA2UIMessage] = []
    for msg_id in ordered_keys:
        raw_parts = sorted(parts_by_msg[msg_id], key=lambda item: item[0])
        live_parts: list[Any] = []
        for _, pdict in raw_parts:
            pid = str(pdict.get("id") or "")
            if pid and pid in retracted:
                continue
            live_parts.append(Part.model_validate(pdict))
        if live_parts:
            turn_id, created_at = meta_by_msg[msg_id]
            out.append(
                _StreamedA2UIMessage(
                    id=msg_id,
                    turn_id=turn_id,
                    created_at=created_at,
                    parts=live_parts,
                    metadata=metadata_by_msg.get(msg_id),
                )
            )
    return out


__all__ = [
    "A2UI_PART_TYPES",
    "INDEX_DIRNAME",
    "INDEX_VERSION",
    "A2UISurfaceIndex",
    "scan_a2ui_messages_from_lane",
    "surface_index",
    "tracking_write",
]
