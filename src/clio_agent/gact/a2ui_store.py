"""Transcript-backed A2UI persistence and publication facade."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock, RLock
from typing import TYPE_CHECKING, Any, Callable, Mapping

from clio_agent.errors import ClioError
from clio_agent.gact.a2ui import (
    A2UISurfaceRecord,
    A2UITranscriptFrozenError,
    A2UIValidationError,
    apply_batch,
    project_a2ui_parts,
    utcnow_iso,
)
from clio_agent.gact.a2ui_actions.record import ActionFoldState, fold_action_records
from clio_agent.gact.a2ui_surface_index import surface_index
from clio_agent.gact.events import Event, EventBus
from clio_agent.gact.protocol.constants import A2UI_V091

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.parts import Part

_PersistPart = Callable[["Part"], bool]


class A2UIRevisionConflictError(ValueError):
    """A conditional producer attempted to overwrite a newer surface revision."""


@dataclass
class _ProjectionCache:
    """One session's incrementally-foldable A2UI projection (S8, issue
    #1374 item B).

    Self-verifying, not hook-driven: rather than requiring every ledger-
    mutating code path (undo/rewind/delete/preservation-reattach/
    compaction/restart/...) to remember an explicit "invalidate this
    session" call — a design that silently serves STALE data the first time
    a future code path forgets one — :meth:`A2UIStore._project` checks
    reality on every call instead. ``folded_a2ui_ids``/``folded_action_ids``
    are the ORDERED tuples of part ids already folded into ``surfaces``; a
    cache is reusable only when the CURRENT causally-ordered part sequence
    is a pure EXTENSION of these (verified by tuple slice equality) AND
    ``registry_generation``/``agent_identity`` still match. Anything
    else — a part removed, reordered, a late-arriving part whose stamp
    sorts before the cached high-water mark, a plugin install/uninstall, or
    the session switching its agent — is NOT a pure extension
    and triggers a full refold from scratch, recorded as a typed
    ``a2ui_projection_cache_invalidated`` reason (never a silent stale
    serve).
    """

    surfaces: dict[tuple[str, str], A2UISurfaceRecord]
    degradations: list[dict[str, str]]
    action_degradations: list[dict[str, str]]
    action_state: ActionFoldState
    folded_a2ui_ids: tuple[str, ...]
    folded_action_ids: tuple[str, ...]
    registry_generation: int
    agent_identity: str


@dataclass(frozen=True)
class A2UISurfaceIdentity:
    """ABA-free durable identity of one surface record (state, revision, creating part_id)."""

    state: str
    revision: int
    part_id: str

    @classmethod
    def from_record(cls, record: Any) -> "A2UISurfaceIdentity":
        return cls(
            state=str(getattr(record, "state", "") or ""),
            revision=int(getattr(record, "revision", 0) or 0),
            part_id=str(getattr(record, "part_id", "") or ""),
        )


@dataclass(frozen=True)
class A2UIBatchOutcome:
    """Server truth about one applied batch, read under the session lock.

    ``created_surface_ids`` is the fold's own verdict — the surfaces this batch
    brought into existence — not a caller's belief about what it sent. A
    producer that picks its own operation (``create_a2ui_surface`` emits
    ``createSurface`` only when the id is absent or deleted) cannot otherwise
    tell a brand-new surface from a revision, because both end on the same
    revision/state shape.

    Attributes:
        surfaces: One record per applied message, in batch order.
        created_surface_ids: Ids this batch created, in creation order.
        session_surface_ids: Every live (non-deleted) surface id in the session
            after the batch, oldest first.
    """

    surfaces: list[A2UISurfaceRecord]
    created_surface_ids: tuple[str, ...]
    session_surface_ids: tuple[str, ...]


def _decode_failed(session_id: str) -> ClioError:
    """The typed error for a transcript whose stored text cannot be decoded.

    Unreadable persisted bytes stay intact. Readers can report this session's
    degradation while still returning questions/permissions.
    """

    return ClioError(
        f"Interactive transcript for session {session_id!r} contains invalid text",
        error_type="a2ui_transcript_decode_failed",
        details={"session_id": session_id},
    )


def _live_surface_ids(surfaces: Mapping[tuple[str, str], A2UISurfaceRecord]) -> tuple[str, ...]:
    """Return the projection's non-deleted surface ids, oldest first.

    Mirrors :meth:`A2UIStore.list_wire`'s ordering so a producer's registry
    view and a client's snapshot enumerate the same session in the same order.

    Args:
        surfaces: A folded projection keyed by ``(session_id, surface_id)``.

    Returns:
        The live surface ids ordered by creation time.
    """

    rows = sorted(surfaces.values(), key=lambda row: row.created_at)
    return tuple(row.id for row in rows if row.state != "deleted")


class A2UIStore:
    """Compatibility facade over the transcript-owned A2UI projection."""

    def __init__(self, *, app: "FastAPI", bus: EventBus) -> None:
        self._app = app
        self._bus = bus
        self._session_locks: dict[str, RLock] = {}
        self._session_locks_guard = Lock()
        # S8 review round (issue #1374 item B): per-session incremental
        # projection cache -- see ``_ProjectionCache``. In-memory only, gone
        # on process restart (a fresh process folds from the persisted
        # ledger on first touch, same as before this cache existed).
        self._projection_cache: dict[str, _ProjectionCache] = {}

    def _session_lock(self, session_id: str) -> RLock:
        """Return the per-session lock serializing this store's producers.

        The HTTP routes run on the event loop while ``create_a2ui_surface`` runs
        on the turn executor thread, so the read-project -> validate -> persist
        sequence needs a real lock to stay atomic between them.

        Args:
            session_id: Session whose A2UI state is being folded.

        Returns:
            The reentrant lock owned by that session.
        """

        with self._session_locks_guard:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = RLock()
                self._session_locks[session_id] = lock
            return lock

    def forget_session(self, session_id: str) -> None:
        """Drop this session's projection cache AND lock -- session DELETE ONLY.

        ``DELETE /v1/sessions/{sid}`` never pruned either -- a per-session-
        ever-created leak this store's OWN ``_ProjectionCache`` addition
        would otherwise widen. Called from the session-delete route,
        alongside ``CatalogRegistry.forget_session``.

        NEVER call this from a resident-ledger EVICTION hook (S8 review
        round 3, issue #1374 item A) -- see :meth:`forget_projection`, the
        eviction-safe half of what this used to do unconditionally.
        """

        with self._session_locks_guard:
            self._session_locks.pop(session_id, None)
        self._projection_cache.pop(session_id, None)
        index = surface_index(self._app)
        if index is not None:
            index.forget(session_id)

    def forget_projection(self, session_id: str) -> None:
        """Drop ONLY this session's projection cache entry, never its lock.

        S8 review round 3, issue #1374 item A (HIGH): a resident-ledger
        EVICTION (``resident_ledgers.py``'s ``on_evict`` hook), unlike a
        session DELETE, can fire for a session that is mid-write on ANOTHER
        thread right now -- ``ResidentLedgerSet._evict``'s victim is picked
        from every RESIDENT session during cap enforcement, not scoped to
        the session a caller is currently touching. The old ``forget_session``
        call from this hook popped ``_session_locks[session_id]`` too: the
        next ``_session_lock`` call then minted a FRESH ``RLock`` while the
        in-flight writer still held the ORIGINAL one, letting a second
        writer enter the session's critical section concurrently -- exactly
        the idempotency check-then-persist race that lock exists to
        prevent. Only a genuine session DELETE, which no writer can outlive,
        may remove the lock (:meth:`forget_session`). The projection cache
        is always safe to drop underneath an in-flight write: ``_project``
        re-reads ``self._projection_cache.get(session_id)`` fresh on every
        call, inside the (unchanged) lock, so a concurrent drop here just
        means that call's next read is a full refold instead of a cache
        hit -- never a torn or duplicated write.
        """

        self._projection_cache.pop(session_id, None)

    def _messages(self, session_id: str) -> list[Any]:
        """Read the transcript with a typed failure for invalid stored text."""
        try:
            return self._app.state.messages.get(session_id, []) or []
        except UnicodeDecodeError as exc:
            raise _decode_failed(session_id) from exc

    def _peek_messages(self, session_id: str) -> list[Any] | None:
        """Read the transcript without making it resident (the index rebuild).

        Returns ``None`` when the ledger is unavailable (not persisted or not
        registered), preserving the distinction from a genuinely empty ``[]``.
        """
        messages: Any = self._app.state.messages
        peek = getattr(messages, "peek", None)
        try:
            rows: Any = peek(session_id) if callable(peek) else messages.get(session_id)
        except UnicodeDecodeError as exc:
            raise _decode_failed(session_id) from exc
        if rows is None:
            return None
        return list(rows)

    def _peek_a2ui_messages(self, session_id: str) -> list[Any] | None:
        """Read only A2UI-bearing messages, streaming one chunk at a time when possible."""
        messages: Any = self._app.state.messages
        get_if_resident = getattr(messages, "get_if_resident", None)
        resident = get_if_resident(session_id) if callable(get_if_resident) else None
        if isinstance(resident, list):
            return list(resident)
        from clio_agent.gact.a2ui_surface_index import (  # noqa: PLC0415
            scan_a2ui_messages_from_lane,
        )
        from clio_agent.gact.transcript_projection import (  # noqa: PLC0415
            canonical_log_arc,
            has_atoms,
        )

        arc = canonical_log_arc(self._app) or getattr(self._app.state, "arc", None)
        if arc is not None and getattr(arc, "_segments", None) is not None:
            if not has_atoms(arc, session_id):
                t_index = getattr(self._app.state, "transcript_index", None)
                has_session = getattr(t_index, "has_session", None)
                if callable(has_session):
                    return [] if has_session(session_id) else None
                sessions = getattr(self._app.state, "sessions", None)
                if isinstance(sessions, Mapping) and session_id in sessions:
                    return []
                return None
            return scan_a2ui_messages_from_lane(arc, session_id)
        return self._peek_messages(session_id)

    def _persisted_entries(self, session_id: str) -> list[Any] | None:
        """Return indexed A2UI-bearing message entries when the index is usable."""

        index = surface_index(self._app)
        if index is None:
            return None
        interruptions = getattr(self._app.state, "restart_interruptions", None)
        if interruptions is not None and interruptions.waiting(session_id):
            interruptions.settle_quietly(session_id)
            if interruptions.waiting(session_id):
                return None
        return index.entries(session_id, lambda: self._peek_a2ui_messages(session_id))

    def _persisted_parts(self, session_id: str) -> list[Any]:
        """Every part of the session's ledger the A2UI fold reads, in ledger order.

        From the session's A2UI index (:mod:`clio_agent.gact.a2ui_surface_index`)
        when the app has one: the fold needs only the ``a2ui``/``a2ui_action``
        parts, and reading them from the ledger made every listing load whole
        ledgers. A conversation a restart interrupted is closed first, as loading
        its ledger would have done; one that cannot be closed yet is read as is.
        """

        index = surface_index(self._app)
        if index is None:
            return [
                part
                for message in self._messages(session_id)
                for part in (getattr(message, "parts", None) or [])
            ]
        entries = self._persisted_entries(session_id)
        if entries is None:
            return [
                part
                for message in (self._peek_a2ui_messages(session_id) or [])
                for part in (getattr(message, "parts", None) or [])
            ]
        return [part for entry in entries for part in entry.parts]

    def _all_part_ids(self, session_id: str) -> set[str]:
        """Return every part id already recorded for ``session_id``."""

        ids: set[str] = set()
        for message in self._messages(session_id):
            for part in getattr(message, "parts", []) or []:
                ids.add(str(getattr(part, "id", "") or ""))
        for part in (getattr(self._app.state, "live_assistant_parts", {}) or {}).get(
            session_id, []
        ):
            ids.add(str(getattr(part, "id", "") or ""))
        ids.discard("")
        return ids

    def _parts(
        self,
        session_id: str,
        *,
        part_type: str = "a2ui",
        persisted: list[Any] | None = None,
    ) -> list[Any]:
        """Return this session's A2UI(-family) parts in causal (recorded) order.

        The persisted ledger and the in-flight live parts are two views of one
        turn: a tool-produced surface lives only in ``live_assistant_parts``
        until the turn finalizes, so folding every persisted part first would
        order an HTTP part written mid-turn *before* the createSurface it
        depends on. Every A2UI part carries the ``recorded_at`` stamp minted in
        :meth:`apply_batch`, so ordering by it keeps the fold causal regardless
        of which writer landed first.

        Args:
            session_id: Session to project.
            part_type: The part type to return.
            persisted: The session's persisted parts in ledger order, when the
                caller already read them (:meth:`_persisted_parts`).

        Returns:
            The session's deduplicated A2UI parts, oldest first.
        """

        candidates: list[Any] = list(
            persisted if persisted is not None else self._persisted_parts(session_id)
        )
        candidates.extend(
            (getattr(self._app.state, "live_assistant_parts", {}) or {}).get(session_id, [])
        )
        stamped: list[tuple[str, int, Any]] = []
        seen: set[str] = set()
        carried = ""
        for part in candidates:
            if getattr(part, "type", "") != part_type:
                continue
            part_id = str(getattr(part, "id", "") or "")
            if part_id and part_id in seen:
                continue
            if part_id:
                seen.add(part_id)
            # An unstamped part (a legacy or hand-built record) inherits its
            # predecessor's stamp so the stable sort leaves it where it arrived.
            carried = str((getattr(part, "metadata", None) or {}).get("recorded_at") or carried)
            stamped.append((carried, len(stamped), part))
        stamped.sort(key=lambda row: (row[0], row[1]))
        return [row[2] for row in stamped]

    def _agent_identity(self, session_id: str) -> str:
        """This session's OWN pinned resolution digest.

        Cache-key component (S8, issue #1374 item B): a session whose agent
        changes (a plugin added or removed) changes what its producible
        catalog set is WITHOUT touching a message or bumping
        ``CatalogRegistry.generation`` -- so an already-cached projection must
        be treated as invalidated when this identity changes, exactly like a
        registry generation bump.
        """

        from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
            SessionAgentUnavailable,
            session_resolution,
        )

        # Resolving pins a never-pinned session first, so the identity read before
        # a session's first fold is the one every later read sees.
        try:
            return session_resolution(self._app, session_id).digest
        except SessionAgentUnavailable as exc:
            return f"unavailable:{exc.reason}"

    def _project(
        self, session_id: str
    ) -> tuple[dict[tuple[str, str], A2UISurfaceRecord], list[dict[str, str]]]:
        """Fold this session's ``a2ui``/``a2ui_action`` parts, incrementally.

        See :class:`_ProjectionCache`. Locked per session (the same lock
        ``apply_batch_outcome``/``persist_action_part`` already hold when
        THEY call this, reentrant, so this closes the cache's own read/write
        race for the read-only callers -- ``get``/``list_wire``/
        ``projection_degradations`` -- that never held any lock before.
        """

        with self._session_lock(session_id):
            from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
                session_catalog_resolver,
            )

            registry = getattr(self._app.state, "a2ui_catalogs", None)
            registry_generation = registry.generation if registry is not None else 0
            agent_identity = self._agent_identity(session_id)

            persisted = self._persisted_parts(session_id)
            a2ui_parts = self._parts(session_id, part_type="a2ui", persisted=persisted)
            action_parts = self._action_parts(session_id, persisted=persisted)
            a2ui_ids = tuple(str(getattr(p, "id", "") or "") for p in a2ui_parts)
            action_ids = tuple(str(getattr(p, "id", "") or "") for p in action_parts)

            cache = self._projection_cache.get(session_id)
            reusable = (
                cache is not None
                and cache.registry_generation == registry_generation
                and cache.agent_identity == agent_identity
                and a2ui_ids[: len(cache.folded_a2ui_ids)] == cache.folded_a2ui_ids
                and action_ids[: len(cache.folded_action_ids)] == cache.folded_action_ids
            )

            new_degradations: list[dict[str, str]]
            if reusable:
                assert cache is not None  # narrows for mypy; `reusable` already proved it
                new_a2ui_parts = a2ui_parts[len(cache.folded_a2ui_ids) :]
                new_action_parts = action_parts[len(cache.folded_action_ids) :]
                surfaces = cache.surfaces
                degradations = cache.degradations
                action_degradations = cache.action_degradations
                action_state = cache.action_state
                new_degradations = []
                # S8 review round (issue #1374, focused re-review item 2):
                # created_surface_ids collects any id a createSurface in
                # new_a2ui_parts just (re)established -- including recreating
                # a previously-DELETED id, which builds a brand-new record
                # with empty actions. A from-scratch fold always re-attaches
                # that id's whole action history afterward (its action pass
                # runs once, over every action part, at the end); this
                # incremental fold must force the same reattachment even when
                # no NEW action part arrived this call, from the already-
                # cached action_state -- never a silent identity-loses-
                # history gap.
                created_surface_ids: set[str] = set()
                if new_a2ui_parts:
                    before = len(degradations)
                    surfaces, degradations = project_a2ui_parts(
                        new_a2ui_parts,
                        session_id,
                        catalogs=session_catalog_resolver(self._app, session_id),
                        existing_surfaces=surfaces,
                        existing_degradations=degradations,
                        created_surface_ids=created_surface_ids,
                    )
                    new_degradations.extend(degradations[before:])
                if new_action_parts or created_surface_ids:
                    before = len(action_degradations)
                    action_degradations = list(action_degradations)
                    action_degradations.extend(
                        fold_action_records(
                            new_action_parts,
                            session_id,
                            surfaces,
                            state=action_state,
                            reattach_surface_ids=created_surface_ids,
                        )
                    )
                    new_degradations.extend(action_degradations[before:])
            else:
                if cache is not None:
                    # A real cache existed and is NOT a pure extension of
                    # reality -- never silently trust it; typed + recorded.
                    if registry is not None:
                        registry.record_session_reason(
                            session_id, "a2ui_projection_cache_invalidated"
                        )
                surfaces, degradations = project_a2ui_parts(
                    a2ui_parts,
                    session_id,
                    catalogs=session_catalog_resolver(self._app, session_id),
                )
                action_state = ActionFoldState()
                action_degradations = fold_action_records(
                    action_parts, session_id, surfaces, state=action_state
                )
                new_degradations = [*degradations, *action_degradations]

            # a2ui_catalog_unavailable is declared in the typed reason catalog;
            # record it ONCE per degradation (adversarial S2 review found it
            # missing entirely; a later review found the naive fix re-recorded
            # every degradation on every fold -- only NEWLY discovered ones
            # reach the ledger now, exactly once).
            if registry is not None:
                for degradation in new_degradations:
                    if degradation.get("code") == "a2ui_catalog_unavailable":
                        registry.record_session_reason(
                            session_id,
                            "a2ui_catalog_unavailable",
                            part_id=degradation.get("part_id", ""),
                            detail=degradation.get("reason", ""),
                        )

            self._projection_cache[session_id] = _ProjectionCache(
                surfaces=surfaces,
                degradations=degradations,
                action_degradations=action_degradations,
                action_state=action_state,
                folded_a2ui_ids=a2ui_ids,
                folded_action_ids=action_ids,
                registry_generation=registry_generation,
                agent_identity=agent_identity,
            )
            return surfaces, [*degradations, *action_degradations]

    @property
    def load_degradation(self) -> dict[str, str] | None:
        """Return the typed notice for a superseded pre-release sidecar."""

        value = getattr(self._app.state, "a2ui_ledger_degradation", None)
        return dict(value) if isinstance(value, Mapping) else None

    def projection_degradations(self, session_id: str) -> list[dict[str, str]]:
        """Return typed quarantine reasons for unreadable persisted parts."""

        return self._project(session_id)[1]

    def get(self, session_id: str, surface_id: str) -> A2UISurfaceRecord | None:
        """Return a session-scoped surface derived from transcript parts."""

        return self._project(session_id)[0].get((session_id, surface_id))

    def surface_identities(self, session_id: str) -> dict[str, A2UISurfaceIdentity]:
        """Return the current durable identity for every surface in ``session_id``."""

        with self._session_lock(session_id):
            surfaces, _ = self._project(session_id)
            return {
                surface_id: A2UISurfaceIdentity.from_record(record)
                for (_sid, surface_id), record in surfaces.items()
            }

    def list_wire(self, session_id: str) -> list[dict[str, Any]]:
        """Return transcript-derived surfaces ordered by creation time."""

        return self.list_wire_with_degradations(session_id)[0]

    def list_wire_with_degradations(
        self, session_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Return the surfaces AND why any persisted part was quarantined.

        One projection pass for both. A caller that wanted the rows and the
        reasons had to call :meth:`list_wire` and
        :meth:`projection_degradations` separately, walking the session's whole
        message ledger twice — and the pending-interaction projection, which
        needs both, took the first walk and dropped the reasons on the floor.
        """

        surfaces, degradations = self._project(session_id)
        rows = sorted(surfaces.values(), key=lambda row: row.created_at)
        return [row.to_wire() for row in rows], list(degradations)

    def announce_ledger_clear(self, session_id: str, reason: str) -> list[str]:
        """Publish a typed lifecycle deletion for every surface a wipe removes.

        A2UI state is transcript-owned, so clearing a session's ledger destroys
        its surfaces. Callers that intend that destruction (plan-exit
        ``clear_context``) announce it here so a connected client stops
        rendering a surface the server no longer has, with the reason carried on
        the event instead of the surface silently disappearing on reconnect.

        Args:
            session_id: Session whose ledger is about to be replaced.
            reason: Typed reason recorded on each published deletion.

        Returns:
            The ids of the surfaces announced as deleted, in creation order.
        """

        announced: list[str] = []
        with self._session_lock(session_id):
            for record in sorted(self._project(session_id)[0].values(), key=lambda r: r.created_at):
                if record.state == "deleted":
                    continue
                announced.append(record.id)
                self._bus.publish(
                    Event(
                        type="a2ui.surface.deleted",
                        session_id=session_id,
                        payload={"surface_id": record.id, "reason": reason},
                    )
                )
        return announced

    def _action_parts(self, session_id: str, *, persisted: list[Any] | None = None) -> list[Any]:
        """Return this session's ``a2ui_action`` parts in causal order (S5)."""

        return self._parts(session_id, part_type="a2ui_action", persisted=persisted)

    def persist_action_part(
        self, session_id: str, part: "Part", *, idempotency_key: str = ""
    ) -> dict[str, Any] | None:
        """Persist one ``a2ui_action`` lifecycle snapshot (S5), atomically.

        The SAME durable writer :meth:`apply_batch_outcome` uses for a surface
        part -- an action record rides the identical transcript ledger, never
        a new store (RULE 4). When ``idempotency_key`` is given (a NEW
        ``received`` record only -- a transition snapshot never passes one),
        the idempotency lookup over this session's already-persisted action
        records and the persist itself happen under the SAME per-session
        lock :meth:`apply_batch_outcome` uses, closing the race a caller-side
        check-then-persist could not (adversarial review finding #1,
        BLOCKING): two concurrent submissions of the same key can no longer
        both observe "no existing record" and both persist.

        Returns:
            The EXISTING record's wire dict when ``idempotency_key`` already
            matches a persisted record on this surface (nothing new
            written), or ``None`` once ``part`` has been freshly persisted.
        """

        from clio_agent.gact.a2ui_actions.record import (  # noqa: PLC0415
            find_by_idempotency_key,
        )

        with self._session_lock(session_id):
            if idempotency_key:
                surface_id = str(getattr(part, "surface_id", "") or "")
                surface = self.get(session_id, surface_id)
                existing = (
                    find_by_idempotency_key(surface.actions, idempotency_key)
                    if surface is not None
                    else None
                )
                if existing is not None:
                    return existing
            self._persist_part(session_id, part)
            return None

    def _persist_part(self, session_id: str, part: "Part") -> bool:
        return self._persist_parts(session_id, [part])

    def _persist_parts(self, session_id: str, parts: list["Part"]) -> bool:
        from clio_agent.gact.session_store import _append_session_message  # noqa: PLC0415
        from clio_agent.gact.types import Message  # noqa: PLC0415

        if not parts:
            return True
        now = utcnow_iso()
        message = Message(
            id=f"msg_a2ui_{parts[0].id}",
            session_id=session_id,
            role="assistant",
            created_at=now,
            updated_at=now,
            parts=list(parts),
            metadata={"a2ui_protocol_version": A2UI_V091},
        )
        # Callers perform finite persistence off the application loop.
        # Publication follows this confirmed canonical write.
        _append_session_message(self._app, session_id, message)
        return True

    def apply(
        self,
        session_id: str,
        message: Mapping[str, Any],
        **kwargs: Any,
    ) -> A2UISurfaceRecord:
        """Persist and publish one ordered server message."""

        return self.apply_batch(session_id, [message], **kwargs)[0]

    def apply_batch(
        self,
        session_id: str,
        messages: list[Mapping[str, Any]],
        *,
        run_id: str = "",
        message_id: str = "",
        part_id: str = "",
        persist_part: _PersistPart | None = None,
    ) -> list[A2UISurfaceRecord]:
        """Atomically validate, append one transcript part, and publish a batch."""

        return self.apply_batch_outcome(
            session_id,
            messages,
            run_id=run_id,
            message_id=message_id,
            part_id=part_id,
            persist_part=persist_part,
        ).surfaces

    def apply_batch_outcome(
        self,
        session_id: str,
        messages: list[Mapping[str, Any]],
        *,
        run_id: str = "",
        message_id: str = "",
        part_id: str = "",
        persist_part: _PersistPart | None = None,
        expected_revisions: Mapping[str, int] | None = None,
        expected_identities: Mapping[str, A2UISurfaceIdentity] | None = None,
        expected_part_ids: Mapping[str, str] | None = None,
        owner: Mapping[str, Any] | None = None,
        producible: frozenset[str] | None = None,
    ) -> A2UIBatchOutcome:
        """Apply a batch and report what it created plus the session's registry.

        Args:
            session_id: Session the batch belongs to.
            messages: The ordered official server messages.
            run_id: Correlated run id recorded on a created surface.
            message_id: Correlated message id recorded on a created surface.
            part_id: Transcript part id; minted when empty.
            persist_part: Writer for the transcript part; the session message
                log is used when omitted.
            owner: The MCP server producing the batch (HS1), recorded on the part
                and on each surface it creates; ``None`` for the agent.
            producible: Catalog ids a ``createSurface`` may name; the session's
                producible set when omitted.

        Returns:
            The applied records plus the created/live-registry truth, all read
            inside the session lock that made the fold atomic.

        Raises:
            A2UIValidationError: If any message is rejected, or the correlation
                part id is already recorded in this session.
            A2UITranscriptFrozenError: If the ledger can no longer accept the
                part; nothing is persisted or published.
        """

        from uuid import uuid4  # noqa: PLC0415

        from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
            session_catalog_resolver,
            session_producible_catalog_ids,
        )
        from clio_agent.gact.parts import Part  # noqa: PLC0415

        with self._session_lock(session_id):
            current, _ = self._project(session_id)
            for surface_id, expected in (expected_revisions or {}).items():
                surface = current.get((session_id, surface_id))
                if surface is None or surface.state == "deleted" or surface.revision != expected:
                    raise A2UIRevisionConflictError(
                        f"Surface {surface_id} changed since revision {expected}; inspect before updating."
                    )
            for surface_id, expected_id in (expected_identities or {}).items():
                surface = current.get((session_id, surface_id))
                if (
                    surface is None
                    or surface.state == "deleted"
                    or A2UISurfaceIdentity.from_record(surface) != expected_id
                ):
                    raise A2UIRevisionConflictError(
                        f"Surface {surface_id} changed since revision {expected_id.revision}; "
                        "inspect before updating."
                    )
            for surface_id, expected_pid in (expected_part_ids or {}).items():
                surface = current.get((session_id, surface_id))
                if surface is None or surface.state == "deleted" or surface.part_id != expected_pid:
                    raise A2UIRevisionConflictError(
                        f"Surface {surface_id} was replaced or deleted; inspect before updating."
                    )
            persisted_part_id = part_id or f"a2ui_{uuid4().hex}"
            if persisted_part_id in self._all_part_ids(session_id):
                # A reused id would be dropped by the projection's part dedupe,
                # silently discarding this batch after a 200. Refuse it instead.
                raise A2UIValidationError(
                    f"A2UI correlation part_id is already recorded in this session: "
                    f"{persisted_part_id}"
                )
            timestamp = utcnow_iso()
            # Every production door (HTTP POST /messages, create_a2ui_surface)
            # routes through here, so the session-producible gate lives in ONE
            # place: a createSurface against an installed-but-inactive plugin
            # catalog is refused with a2ui_catalog_not_producible regardless of
            # which door it came through.
            producible = (
                frozenset(producible)
                if producible is not None
                else frozenset(session_producible_catalog_ids(self._app, session_id))
            )
            folded, applied = apply_batch(
                current,
                session_id,
                messages,
                catalogs=session_catalog_resolver(self._app, session_id),
                producible=producible,
                run_id=run_id,
                message_id=message_id,
                part_id=persisted_part_id,
                observed_at=timestamp,
                owner=owner,
            )
            first_surface = applied[0][1]
            existing = current.get((session_id, first_surface))
            metadata = {
                "recorded_at": timestamp,
                "run_id": run_id,
                "message_id": message_id,
                "projection_only": bool(existing is not None and existing.state != "deleted"),
            }
            if owner:
                metadata["owner"] = dict(owner)
            part = Part(
                id=persisted_part_id,
                type="a2ui",
                surface_id=first_surface,
                a2ui_protocol_version=A2UI_V091,
                a2ui_messages=[dict(message) for message in messages],
                metadata=metadata,
            )
            writer = persist_part or (lambda candidate: self._persist_part(session_id, candidate))
            if not writer(part):
                raise A2UITranscriptFrozenError(
                    "A2UI transcript is frozen; no surface state was persisted"
                )
            for operation, surface_id, surface in applied:
                event_type = (
                    "a2ui.surface.deleted"
                    if operation == "deleteSurface"
                    else "a2ui.surface.upserted"
                )
                payload = (
                    {"surface_id": surface_id}
                    if operation == "deleteSurface"
                    else surface.to_wire()
                )
                self._bus.publish(Event(type=event_type, session_id=session_id, payload=payload))
            return A2UIBatchOutcome(
                surfaces=[surface for _, _, surface in applied],
                created_surface_ids=tuple(
                    surface_id
                    for operation, surface_id, _ in applied
                    if operation == "createSurface"
                ),
                session_surface_ids=_live_surface_ids(folded),
            )

    def rebase_surface_outcome(
        self,
        session_id: str,
        *,
        surface_id: str,
        messages: list[Mapping[str, Any]],
        expected_store_revision: int | None = None,
        expected_store_identity: A2UISurfaceIdentity | None = None,
        run_id: str = "",
        message_id: str = "",
        delete_part_id: str = "",
        recreate_part_id: str = "",
        persist_parts: Callable[[list[Part]], bool] | None = None,
        owner: Mapping[str, Any] | None = None,
        producible: frozenset[str] | None = None,
    ) -> A2UIBatchOutcome:
        """Atomically delete and recreate one diverged surface under the session lock.

        ``a2ui.py`` forbids ``deleteSurface`` and ``createSurface`` for the same
        surface inside a single protocol batch, so cross-rewind rebasing emits
        two ordered A2UI parts (delete, then recreate + edit). Holding
        ``self._session_lock(session_id)`` across revision verification, full
        catalog/owner validation of BOTH batches, and one all-or-nothing
        ``persist_parts([delete_part, recreate_part])`` write guarantees that:

        * a competing update or stale revision cannot interleave between delete
          and recreate;
        * a catalog, schema, or owner error never deletes the prior surface; and
        * a frozen transcript persists neither part and publishes no events.
        """

        from uuid import uuid4  # noqa: PLC0415

        from clio_agent.gact.a2ui import A2UI_V091_WIRE  # noqa: PLC0415
        from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
            session_catalog_resolver,
            session_producible_catalog_ids,
        )
        from clio_agent.gact.parts import Part  # noqa: PLC0415

        with self._session_lock(session_id):
            current, _ = self._project(session_id)
            store_surface = current.get((session_id, surface_id))
            if expected_store_identity is None and expected_store_revision is None:
                raise A2UIValidationError(
                    "rebase_surface_outcome requires expected_store_identity or expected_store_revision"
                )
            identity_mismatch = expected_store_identity is not None and (
                store_surface is None
                or store_surface.state == "deleted"
                or A2UISurfaceIdentity.from_record(store_surface) != expected_store_identity
            )
            revision_mismatch = expected_store_revision is not None and (
                store_surface is None
                or store_surface.state == "deleted"
                or store_surface.revision != expected_store_revision
            )
            if identity_mismatch or revision_mismatch:
                expected_rev = (
                    expected_store_identity.revision
                    if expected_store_identity is not None
                    else expected_store_revision
                )
                raise A2UIRevisionConflictError(
                    f"Surface {surface_id} changed since revision {expected_rev}; "
                    "inspect before updating."
                )
            del_part_id = delete_part_id or f"a2ui_{uuid4().hex}"
            rec_part_id = recreate_part_id or f"a2ui_{uuid4().hex}"
            existing_ids = self._all_part_ids(session_id)
            if (
                del_part_id == rec_part_id
                or del_part_id in existing_ids
                or rec_part_id in existing_ids
            ):
                raise A2UIValidationError(
                    "A2UI rebase correlation part_ids must be distinct and unused in this session."
                )
            timestamp = utcnow_iso()
            catalogs = session_catalog_resolver(self._app, session_id)
            effective_producible = (
                frozenset(producible)
                if producible is not None
                else frozenset(session_producible_catalog_ids(self._app, session_id))
            )
            delete_messages: list[dict[str, Any]] = [
                {"version": A2UI_V091_WIRE, "deleteSurface": {"surfaceId": surface_id}}
            ]
            after_delete, delete_applied = apply_batch(
                current,
                session_id,
                list(delete_messages),
                catalogs=catalogs,
                producible=effective_producible,
                run_id=run_id,
                message_id=message_id,
                part_id=del_part_id,
                observed_at=timestamp,
                owner=owner,
            )
            folded, recreate_applied = apply_batch(
                after_delete,
                session_id,
                messages,
                catalogs=catalogs,
                producible=effective_producible,
                run_id=run_id,
                message_id=message_id,
                part_id=rec_part_id,
                observed_at=timestamp,
                owner=owner,
            )
            base_metadata: dict[str, Any] = {
                "recorded_at": timestamp,
                "run_id": run_id,
                "message_id": message_id,
                "projection_only": True,
            }
            if owner:
                base_metadata["owner"] = dict(owner)
            delete_part = Part(
                id=del_part_id,
                type="a2ui",
                surface_id=surface_id,
                a2ui_protocol_version=A2UI_V091,
                a2ui_messages=delete_messages,
                metadata=dict(base_metadata),
            )
            recreate_part = Part(
                id=rec_part_id,
                type="a2ui",
                surface_id=surface_id,
                a2ui_protocol_version=A2UI_V091,
                a2ui_messages=[dict(message) for message in messages],
                metadata=dict(base_metadata),
            )
            writer = persist_parts or (lambda parts: self._persist_parts(session_id, parts))
            if not writer([delete_part, recreate_part]):
                raise A2UITranscriptFrozenError(
                    "A2UI transcript is frozen; no surface state was persisted"
                )
            for operation, target_surface_id, surface in [*delete_applied, *recreate_applied]:
                event_type = (
                    "a2ui.surface.deleted"
                    if operation == "deleteSurface"
                    else "a2ui.surface.upserted"
                )
                payload = (
                    {"surface_id": target_surface_id}
                    if operation == "deleteSurface"
                    else surface.to_wire()
                )
                self._bus.publish(Event(type=event_type, session_id=session_id, payload=payload))
            return A2UIBatchOutcome(
                surfaces=[surface for _, _, surface in recreate_applied],
                created_surface_ids=(),
                session_surface_ids=_live_surface_ids(folded),
            )


__all__ = ["A2UIBatchOutcome", "A2UIStore"]
