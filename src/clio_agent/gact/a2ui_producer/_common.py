"""Shared session/catalog resolution and batch application for producer tools (S4).

Both the HTTP producer door (``routes/a2ui.py``) and every producer tool here
cross the SAME atomic validate-then-append service
(``app.state.a2ui_store.apply_batch_outcome``, moved verbatim in spirit from
``a2ui_tools.py``) — this module is the ONE place a tool translates every
typed A2UI exception into the typed refusal shape (S4 item 3/4): a producer
mistake is a tool RESULT, never an exception.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_agent.gact import context as _ctx
from clio_agent.gact.a2ui import (
    A2UICatalogNotProducibleError,
    A2UICatalogUnknownError,
    A2UIFunctionNotInCatalogError,
    A2UISurfaceOwnerError,
    A2UITranscriptFrozenError,
    A2UIValidationError,
)
from clio_agent.gact.a2ui_catalogs.component_refs import (
    ITEMS,
    ReferenceSlots,
    catalog_reference_slots,
    format_slot,
    referenced_ids,
)
from clio_agent.gact.a2ui_catalogs.validation import A2UIMcpAppArgumentsError
from clio_agent.gact.a2ui_component_fold import upsert_components_by_id
from clio_agent.gact.a2ui_producer import _emit
from clio_agent.gact.a2ui_producer._refusal import catalog_hint, component_hint, refusal
from clio_agent.gact.a2ui_store import A2UIRevisionConflictError, A2UISurfaceIdentity

if TYPE_CHECKING:
    from clio_agent.gact.a2ui_store import A2UIBatchOutcome

#: The surface registry rides back in the model lane on every production, so
#: it is bounded: a long session's oldest surfaces are the ones least likely
#: to be revised, so the newest ids survive the cut and the drop is stated,
#: never silent (moved from ``a2ui_tools.py`` verbatim, S4).
MAX_REPORTED_SURFACE_IDS = 32


def active_app_and_session() -> "tuple[Any, str] | dict[str, Any]":
    """Return ``(app, session_id)``, or a typed refusal when neither is live."""

    app = _ctx.active_app()
    session_id = _ctx.active_session_id()
    if app is None or not session_id:
        return refusal(
            "a2ui_session_unavailable",
            detail="A2UI production requires an active GACT session.",
        )
    if app.state.sessions.get(session_id) is None:
        return refusal("a2ui_session_not_found", detail=f"Session not found: {session_id}")
    return app, session_id


def conversation_open_probe(app: Any, sid: str) -> Any:
    """Callable reporting whether a CLIO window currently follows this session's events."""
    bus = getattr(app.state, "bus", None)
    count = getattr(bus, "subscriber_count", None)
    if count is None:
        return None
    return lambda: count(sid) > 0


def last_connected_ago_probe(app: Any, sid: str) -> Any:
    """Callable reporting seconds since the last SSE subscriber detached, or None."""
    bus = getattr(app.state, "bus", None)
    disconnected_ago = getattr(bus, "last_subscriber_disconnected_ago", None)
    if disconnected_ago is None:
        return None
    return lambda: disconnected_ago(sid)


@dataclass(frozen=True)
class ActiveSurfaceView:
    """Single-resolution active-branch visual surface view for one tool call.

    ``records`` is ``None`` when no visual parts are discarded on this session
    so callers read ``app.state.a2ui_store`` directly with zero trace flush,
    zero JSONL read, and zero extra projection. When ``records`` is populated,
    ``durable_identities`` captures the matching ``a2ui_store`` identity
    ``(state, revision, part_id)`` observed atomically at the same instant so
    optimistic edits bind to both active and durable truth without ABA races.
    """

    records: dict[str, Any] | None
    degradations: tuple[dict[str, str], ...] = ()
    durable_identities: Mapping[str, A2UISurfaceIdentity] | None = None

    def durable_identity(
        self, app: Any, session_id: str, surface_id: str
    ) -> A2UISurfaceIdentity | None:
        """Return the durable store identity captured with this view."""
        if self.durable_identities is not None:
            return self.durable_identities.get(surface_id)
        store = app.state.a2ui_store.get(session_id, surface_id)
        return A2UISurfaceIdentity.from_record(store) if store is not None else None

    def list_wire_with_degradations(
        self, app: Any, session_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Return active-branch surface wire rows (created_at order) and degradations."""
        if self.records is None:
            return app.state.a2ui_store.list_wire_with_degradations(session_id)
        rows = sorted(self.records.values(), key=lambda row: row.created_at)
        return [row.to_wire() for row in rows], list(self.degradations)

    def existing(self, app: Any, session_id: str, surface_id: str) -> Any:
        """Return the active-branch surface record for ``surface_id``, or ``None``."""
        if self.records is not None:
            return self.records.get(surface_id)
        return app.state.a2ui_store.get(session_id, surface_id)

    def list_live(self, app: Any, session_id: str) -> "list[Any]":
        """Return non-deleted live surfaces visible on the session's active branch."""
        if self.records is not None:
            return [surface for surface in self.records.values() if surface.state != "deleted"]
        surfaces: list[Any] = []
        for row in app.state.a2ui_store.list_wire(session_id):
            if row.get("state") == "deleted":
                continue
            surface = app.state.a2ui_store.get(session_id, str(row["id"]))
            if surface is not None:
                surfaces.append(surface)
        return surfaces

    def is_diverged(self, app: Any, session_id: str, surface_id: str) -> bool:
        """True when a retained surface carried rolled-back edits in ``a2ui_store`` at view time."""
        if self.records is None:
            return False
        active = self.records.get(surface_id)
        if active is None:
            return False
        durable = self.durable_identity(app, session_id, surface_id)
        return durable != A2UISurfaceIdentity.from_record(active)

    def check_expected_revision(
        self,
        surface_id: str,
        *,
        existing: Any,
        expected_revision: int | None = None,
    ) -> "dict[str, Any] | None":
        """Enforce ``expected_revision`` strictly against the active-branch record."""
        if expected_revision is not None and existing.revision != expected_revision:
            return refusal(
                "a2ui_view_stale",
                detail=(
                    f"Surface {surface_id} changed since revision {expected_revision}; "
                    "inspect before updating."
                ),
            )
        return None

    def check_mutation_target(
        self,
        app: Any,
        session_id: str,
        surface_id: str,
        *,
        existing: Any,
        expected_revision: int | None = None,
    ) -> "dict[str, Any] | None":
        """Enforce active-branch revision and reject targets diverged in live viewer state."""
        stale = self.check_expected_revision(
            surface_id, existing=existing, expected_revision=expected_revision
        )
        if stale is not None:
            return stale
        if self.is_diverged(app, session_id, surface_id):
            return refusal(
                "a2ui_surface_rewound_diverged",
                detail=(
                    f"Surface {surface_id!r} was modified in rolled-back history while its "
                    "durable viewer retains that state; update it on the active branch or "
                    "inspect again after reconverging."
                ),
            )
        return None

    def rebase_messages_for_edit(
        self,
        existing: Any,
        *,
        surface_id: str,
        new_components: "list[dict[str, Any]] | None" = None,
        new_data_model_message: "dict[str, Any] | None" = None,
        replace_data_model: "Mapping[str, Any] | None" = None,
    ) -> "list[dict[str, Any]] | None":
        """Build a clean active-baseline + edit batch that drops rolled-back store state."""
        from clio_agent.gact.a2ui import A2UI_V091_WIRE  # noqa: PLC0415

        existing_messages = getattr(existing, "messages", None) or []
        create_msg = next(
            (
                dict(msg)
                for msg in existing_messages
                if isinstance(msg, Mapping) and isinstance(msg.get("createSurface"), Mapping)
            ),
            None,
        )
        if create_msg is None:
            return None

        rebased: list[dict[str, Any]] = [create_msg]
        components = (
            merged_surface_components(existing, new_components)
            if new_components is not None
            else current_surface_components(existing)
        )
        if components:
            rebased.append(
                {
                    "version": A2UI_V091_WIRE,
                    "updateComponents": {"surfaceId": surface_id, "components": components},
                }
            )
        if replace_data_model is not None:
            rebased.append(
                {
                    "version": A2UI_V091_WIRE,
                    "updateDataModel": {
                        "surfaceId": surface_id,
                        "path": "/",
                        "value": dict(replace_data_model),
                    },
                }
            )
        else:
            for msg in existing_messages:
                if isinstance(msg, Mapping) and isinstance(msg.get("updateDataModel"), Mapping):
                    rebased.append(dict(msg))
            if new_data_model_message is not None:
                rebased.append(dict(new_data_model_message))
        return rebased

    def apply_edit_messages(
        self,
        app: Any,
        session_id: str,
        surface_id: str,
        messages: list[dict[str, Any]],
        *,
        existing: Any,
        expected_revision: int | None = None,
        new_components: "list[dict[str, Any]] | None" = None,
        new_data_model_message: "dict[str, Any] | None" = None,
        replace_data_model: "Mapping[str, Any] | None" = None,
    ) -> "A2UIBatchOutcome | dict[str, Any]":
        """Apply an edit in place, atomically rebasing if a later edit was rewound.

        Stale ``expected_revision`` values always fail against ``existing.revision``
        first (including a revision that only existed in rolled-back store state).
        When the retained surface was modified in a discarded turn, delegating to
        :meth:`A2UIStore.rebase_surface_outcome` acquires the store's session lock
        once, validates BOTH the delete and active-baseline recreate batches
        against the session's real producible catalogs and owner rules, and
        persists both protocol parts all-or-nothing so a competing update, policy
        failure, or frozen transcript always leaves the prior surface intact.
        """
        stale = self.check_expected_revision(
            surface_id, existing=existing, expected_revision=expected_revision
        )
        if stale is not None:
            return stale
        observed_durable = (
            self.durable_identity(app, session_id, surface_id)
            if self.records is not None
            else A2UISurfaceIdentity.from_record(existing)
        )
        if not self.is_diverged(app, session_id, surface_id):
            expected_identities = (
                {surface_id: observed_durable}
                if expected_revision is not None and observed_durable is not None
                else None
            )
            expected_part_ids = (
                {surface_id: observed_durable.part_id}
                if expected_revision is None
                and observed_durable is not None
                and observed_durable.part_id
                else None
            )
            return apply_messages(
                app,
                session_id,
                messages,
                catalog_id=existing.catalog_id,
                expected_revisions={surface_id: expected_revision}
                if expected_revision is not None
                else None,
                expected_identities=expected_identities,
                expected_part_ids=expected_part_ids,
            )

        if observed_durable is None or observed_durable.state == "deleted":
            return refusal(
                "a2ui_surface_rewound_diverged",
                detail=(
                    f"Surface {surface_id!r} was deleted in rolled-back durable viewer history "
                    "and cannot be edited in place; create a new surface_id instead."
                ),
            )
        rebased = self.rebase_messages_for_edit(
            existing,
            surface_id=surface_id,
            new_components=new_components,
            new_data_model_message=new_data_model_message,
            replace_data_model=replace_data_model,
        )
        if rebased is None:
            return refusal(
                "a2ui_surface_rewound_diverged",
                detail=f"Surface {surface_id!r} lacks a createSurface baseline for active rebase.",
            )
        return _translate_apply_errors(
            app,
            session_id,
            existing.catalog_id,
            lambda: app.state.a2ui_store.rebase_surface_outcome(
                session_id,
                surface_id=surface_id,
                messages=rebased,
                expected_store_revision=observed_durable.revision,
                expected_store_identity=observed_durable,
                delete_part_id=f"live_a2ui_{uuid.uuid4().hex[:12]}",
                recreate_part_id=f"live_a2ui_{uuid.uuid4().hex[:12]}",
                persist_parts=lambda parts: _emit.emit_surface_parts(app, session_id, parts),
            ),
        )

    def registry_fields(self, outcome: "A2UIBatchOutcome") -> dict[str, Any]:
        """Return bounded ``session_surface_ids`` filtered to active surfaces without refolding."""
        registry = outcome.session_surface_ids
        if self.records is not None:
            visible = {
                surface_id
                for surface_id, record in self.records.items()
                if record.state != "deleted"
            }
            for record in outcome.surfaces:
                if record.state == "deleted":
                    visible.discard(record.id)
                else:
                    visible.add(record.id)
            registry = tuple(surface_id for surface_id in registry if surface_id in visible)
        truncated = len(registry) > MAX_REPORTED_SURFACE_IDS
        fields: dict[str, Any] = {"session_surface_ids": list(registry[-MAX_REPORTED_SURFACE_IDS:])}
        if truncated:
            fields["session_surface_ids_truncated"] = True
        return fields


def _cold_index_unambiguously_active(
    session: Any,
    entries: list[Any] | None,
    *,
    live_parts: Sequence[Any] = (),
) -> bool:
    """True only when a cold session's A2UI index proves no visual part is discarded.

    Never infers safety from missing rollback metadata alone: requires an
    up-to-date index entry (with recorded carrier metadata) for every
    A2UI-bearing message, zero preservation carriers (rollback, compaction, or
    unknown), no ``transcript_cleared_at``, no durable rollback records, and no
    visual part referencing a ``message_id`` outside the indexed messages
    themselves. Any other case returns ``False`` so the caller falls back to
    the full ledger / semantic-trace check.
    """
    if entries is None:
        return False

    from clio_agent.gact.routes.session_a2ui_preservation import (  # noqa: PLC0415
        PRESERVATION_MARKER,
    )
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        _msg_field,
        _visual_part_owners,
    )

    meta = _msg_field(session, "metadata")
    meta = meta if isinstance(meta, Mapping) else {}
    if meta.get("transcript_cleared_at"):
        return False
    if meta.get("last_rollback") or meta.get("rollback_history"):
        return False

    indexed_mids: set[str] = set()
    for entry in entries:
        if not getattr(entry, "metadata_recorded", False):
            return False
        if getattr(entry, "synthetic", "") == PRESERVATION_MARKER:
            return False
        mid = str(getattr(entry, "message_id", "") or "")
        if mid:
            indexed_mids.add(mid)

    def _has_external_message_ref(part: Any) -> bool:
        owner_meta, corr_meta = _visual_part_owners(part)
        for candidate in (owner_meta, corr_meta):
            if not isinstance(candidate, Mapping):
                continue
            ref_mid = str(candidate.get("message_id") or "")
            if ref_mid and ref_mid not in indexed_mids:
                return True
        return False

    for entry in entries:
        for part in getattr(entry, "parts", None) or ():
            if str(_msg_field(part, "type") or "") in {"a2ui", "a2ui_action"}:
                if _has_external_message_ref(part):
                    return False

    for part in live_parts:
        if str(_msg_field(part, "type") or "") in {"a2ui", "a2ui_action"}:
            if _has_external_message_ref(part):
                return False

    return True


def active_surface_view(app: Any, session_id: str) -> ActiveSurfaceView:
    """Resolve an active-branch visual surface view once for the current tool call."""
    state = getattr(app, "state", None)
    sessions = getattr(state, "sessions", None)
    messages_map = getattr(state, "messages", None)
    if sessions is None or messages_map is None:
        return ActiveSurfaceView(None)
    sess = sessions.get(session_id)
    if sess is None:
        return ActiveSurfaceView(None)
    live_parts = list((getattr(state, "live_assistant_parts", None) or {}).get(session_id, ()))
    has_live_visual = any(
        getattr(part, "type", "") in {"a2ui", "a2ui_action"} for part in live_parts
    )
    store = getattr(state, "a2ui_store", None)
    indexed_entries: list[Any] | None = None
    if store is not None:
        persisted_entries_fn = getattr(store, "_persisted_entries", None)
        if callable(persisted_entries_fn):
            indexed_entries = persisted_entries_fn(session_id)
            if (
                indexed_entries is not None
                and not has_live_visual
                and not any(
                    getattr(part, "type", "") in {"a2ui", "a2ui_action"}
                    for entry in indexed_entries
                    for part in (getattr(entry, "parts", None) or ())
                )
            ):
                return ActiveSurfaceView(None)

    get_if_resident = getattr(messages_map, "get_if_resident", None)
    if callable(get_if_resident):
        resident = get_if_resident(session_id)
        if resident is None:
            if _cold_index_unambiguously_active(sess, indexed_entries, live_parts=live_parts):
                return ActiveSurfaceView(None)
            messages = list(messages_map.get(session_id, ()))
        else:
            messages = list(resident)
    else:
        messages = list(messages_map.get(session_id, ()))

    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        resolve_active_branch,
        visual_rollback_scope_from_metadata,
    )
    from clio_agent.gact.session_export_review import (  # noqa: PLC0415
        active_surface_records_with_degradations,
    )

    scope, needs_event_trace = visual_rollback_scope_from_metadata(
        session_id, sess, messages, live_parts=live_parts
    )
    if needs_event_trace:
        from clio_agent.gact.session_export import _events  # noqa: PLC0415

        raw_events, _ = _events(app, session_id)
        scope = resolve_active_branch(
            app,
            session_id,
            session=sess,
            messages=messages,
            raw_events=raw_events,
        )
        if not scope.has_discarded_history:
            return ActiveSurfaceView(None)
    elif scope is None:
        return ActiveSurfaceView(None)

    store_lock = getattr(store, "_session_lock", None) if store is not None else None
    identities_fn = getattr(store, "surface_identities", None) if store is not None else None
    if callable(store_lock) and callable(identities_fn):
        with store_lock(session_id):
            if callable(get_if_resident):
                current_resident = get_if_resident(session_id)
                snapshot_messages = (
                    list(current_resident) if current_resident is not None else messages
                )
            else:
                snapshot_messages = list(messages_map.get(session_id, ()))
            records, degradations = active_surface_records_with_degradations(
                app, scope, snapshot_messages
            )
            durable_identities = identities_fn(session_id)
        return ActiveSurfaceView(records, tuple(degradations), durable_identities)

    records, degradations = active_surface_records_with_degradations(app, scope, messages)
    return ActiveSurfaceView(records, tuple(degradations))


def existing_surface(app: Any, session_id: str, surface_id: str) -> Any:
    """Return the active-branch surface record for ``surface_id``, or ``None``."""
    return active_surface_view(app, session_id).existing(app, session_id, surface_id)


def current_surface_components(existing: Any) -> "list[dict[str, Any]]":
    """Replay ``existing``'s own ``updateComponents`` message history into the
    FULL, currently-live component list (an empty list for ``None``/a
    brand-new surface) -- the surface record stores raw ordered messages, not
    a pre-reduced view, so every producer call that needs "what does this
    surface look like right now" folds it the same way, here, once.

    As of G2 (iowarp/gact-tui#513 comment 5937313752), ``a2ui.py`` itself
    already materializes a surface's stored messages down to AT MOST one
    ``updateComponents`` entry on every write (``a2ui_component_fold.
    materialize_update_components``), so this loop folding several such
    entries together only matters for a surface persisted before that
    change; either way the result is the same live component list.
    """

    merged: list[dict[str, Any]] = []
    if existing is None:
        return merged
    for message in getattr(existing, "messages", None) or []:
        update = message.get("updateComponents") if isinstance(message, dict) else None
        components = update.get("components") if isinstance(update, dict) else None
        if isinstance(components, list):
            merged = upsert_components_by_id(merged, components)
    return merged


def merged_surface_components(
    existing: Any, new_components: "list[dict[str, Any]]"
) -> "list[dict[str, Any]]":
    """The surface's FULL component list AFTER upserting ``new_components``.

    Used for the surface-definition artifact (#1533 S4): a producer call may
    only touch a SUBSET of a multi-component surface (``update_a2ui_components``,
    or ``create_a2ui_surface`` revising an existing id), so the stored
    definition must be the whole live surface, never just this call's own
    payload.
    """

    return upsert_components_by_id(current_surface_components(existing), new_components)


def surface_reference_slots(app: Any, session_id: str, catalog_id: str) -> "ReferenceSlots | None":
    """The reference slots of ``catalog_id`` as this session resolves it, or ``None``.

    ``None`` means the catalog is not resolvable here; the batch's own catalog
    check then refuses it with its typed reason.
    """

    from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
        session_catalog_resolver,
    )

    entry = session_catalog_resolver(app, session_id).get(catalog_id) if catalog_id else None
    return None if entry is None else catalog_reference_slots(entry)


def _attachment_ways(slots: "ReferenceSlots") -> str:
    owners: dict[str, list[str]] = {}
    for name, paths in slots.items():
        for path in paths:
            if path and path[-1] == ITEMS:
                path = path[:-1]
            owners.setdefault(format_slot(path), []).append(name)
    return "; ".join(f"{slot} ({', '.join(names)})" for slot, names in owners.items())


def component_tree_error(components: list[dict[str, Any]], slots: "ReferenceSlots") -> str | None:
    """Explain missing or unattached components in a new surface's root tree.

    ``slots`` are the catalog's component-reference properties per component
    type (:func:`~clio_agent.gact.a2ui_catalogs.component_refs.catalog_reference_slots`),
    so the walk follows every reference a catalog declares, for every type.
    """

    by_id = {str(component.get("id")): component for component in components}
    seen: set[str] = set()
    pending = ["root"]
    while pending:
        component_id = pending.pop()
        if component_id in seen:
            continue
        component = by_id.get(component_id)
        if component is None:
            return f'component id="{component_id}" is referenced but not defined'
        seen.add(component_id)
        own_slots = slots.get(str(component.get("component") or ""), ())
        pending.extend(referenced_ids(component, own_slots))
    unattached = [component_id for component_id in by_id if component_id not in seen]
    if unattached:
        return (
            f'Components {", ".join(unattached)} are not reachable from id="root" '
            "and will not render. Reference each id from a component under root "
            "through one of its component properties: "
            f"{_attachment_ways(slots)}."
        )
    return None


def surface_registry_fields(
    outcome: "A2UIBatchOutcome",
    *,
    app: Any = None,
    session_id: str = "",
) -> dict[str, Any]:
    """Return the bounded ``session_surface_ids`` result fields for one outcome."""

    if app is not None and session_id:
        return active_surface_view(app, session_id).registry_fields(outcome)
    return ActiveSurfaceView(None).registry_fields(outcome)


def _translate_apply_errors(
    app: Any,
    session_id: str,
    catalog_id: str,
    fn: Any,
) -> Any:
    """Execute ``fn()`` and translate typed A2UI errors into tool refusal dicts."""
    try:
        return fn()
    except A2UIRevisionConflictError as exc:
        return refusal("a2ui_view_stale", detail=str(exc))
    except A2UITranscriptFrozenError:
        return refusal(
            "a2ui_transcript_frozen",
            detail="the turn's ledger is already settled; nothing was persisted",
        )
    except A2UICatalogUnknownError as exc:
        app.state.a2ui_catalogs.record_session_reason(
            session_id, "a2ui_catalog_unknown", catalog_id=exc.catalog_id
        )
        return refusal("a2ui_catalog_unknown", detail=str(exc))
    except A2UICatalogNotProducibleError as exc:
        app.state.a2ui_catalogs.record_session_reason(
            session_id, "a2ui_catalog_not_producible", catalog_id=exc.catalog_id
        )
        return refusal("a2ui_catalog_not_producible", detail=str(exc))
    except A2UIFunctionNotInCatalogError as exc:
        app.state.a2ui_catalogs.record_session_reason(
            session_id,
            "a2ui_function_not_in_catalog",
            function_name=exc.function_name,
            catalog_id=exc.catalog_id,
        )
        return refusal(
            "a2ui_function_not_in_catalog",
            detail=str(exc),
            hint=catalog_hint(app, exc.catalog_id),
        )
    except A2UIMcpAppArgumentsError as exc:
        return refusal(exc.reason, detail=str(exc))
    except A2UISurfaceOwnerError as exc:
        return refusal(exc.reason, detail=str(exc))
    except A2UIValidationError as exc:
        return refusal(
            "a2ui_validation_failed",
            detail=str(exc),
            hint=component_hint(app, catalog_id, str(exc)),
        )


def apply_messages(
    app: Any,
    session_id: str,
    messages: list[dict[str, Any]],
    *,
    catalog_id: str,
    part_id: str = "",
    expected_revisions: Mapping[str, int] | None = None,
    expected_identities: Mapping[str, A2UISurfaceIdentity] | None = None,
    expected_part_ids: Mapping[str, str] | None = None,
) -> "A2UIBatchOutcome | dict[str, Any]":
    """Apply one ordered batch, translating every typed A2UI error into a refusal.

    Returns the store's :class:`~clio_agent.gact.a2ui_store.A2UIBatchOutcome`
    on success, or a typed refusal dict (see ``_refusal.refusal``) on any
    catalog/validation/transcript failure — a caller checks
    ``isinstance(result, dict)`` to tell the two apart.
    """

    minted_part_id = part_id or f"live_a2ui_{uuid.uuid4().hex[:12]}"

    def persist_part(candidate: Any) -> bool:
        return _emit.emit_surface_part(app, session_id, candidate)

    return _translate_apply_errors(
        app,
        session_id,
        catalog_id,
        lambda: app.state.a2ui_store.apply_batch_outcome(
            session_id,
            messages,
            part_id=minted_part_id,
            persist_part=persist_part,
            expected_revisions=expected_revisions,
            expected_identities=expected_identities,
            expected_part_ids=expected_part_ids,
        ),
    )


def resolve_components(
    app: Any,
    session_id: str,
    components: "Optional[list[dict[str, Any]]]",
    components_path: str,
) -> "list[dict[str, Any]] | dict[str, Any]":
    """Resolve the caller's component list from exactly one of two sources.

    ``components`` (inline) or ``components_path`` (a workspace JSON file
    holding the components array) — passing both or neither is a typed
    refusal, never a guess at which one the caller meant. A resolved
    ``components_path`` must name an existing, readable, workspace-contained
    JSON file whose top-level value is an array.
    """

    has_inline = components is not None
    has_path = bool(components_path.strip())
    if has_inline and has_path:
        return refusal(
            "a2ui_components_source_conflict",
            detail="pass exactly one of components or components_path, never both",
        )
    if not has_inline and not has_path:
        return refusal(
            "a2ui_components_source_missing",
            detail="pass one of components (inline) or components_path (a workspace JSON file)",
        )
    if has_inline:
        assert components is not None
        return components

    from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
        _contained,
        _session_workspace_id,
        _workspace_root,
    )
    from clio_agent.runtime.session_scratch import (  # noqa: PLC0415
        resolve_session_publish_file,
        session_publish_dir,
    )

    workspace_id = _session_workspace_id(app, session_id)
    root = _workspace_root(app, workspace_id)
    if root is None:
        return refusal(
            "a2ui_components_path_unresolved",
            detail="this session's workspace root is unresolvable; cannot read components_path",
        )
    candidate = Path(components_path).expanduser()
    ws_candidate = candidate if candidate.is_absolute() else root / candidate
    resolved: Path | None = None
    if _contained(ws_candidate, root):
        resolved = ws_candidate.resolve(strict=False)
    elif candidate.is_absolute():
        resolved = resolve_session_publish_file(session_id, candidate)
    if resolved is None:
        publish_root = session_publish_dir(session_id, create=False)
        publish_note = f" or its publishable output folder ({publish_root})" if publish_root else ""
        return refusal(
            "a2ui_components_path_unresolved",
            detail=f"{components_path!r} is outside this session's workspace ({root}){publish_note}",
        )
    if not resolved.is_file():
        return refusal(
            "a2ui_components_path_unresolved",
            detail=f"components_path names no file in this session's workspace: {components_path!r}",
        )
    try:
        raw = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return refusal(
            "a2ui_components_path_unresolved",
            detail=f"components_path could not be read: {exc}",
        )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return refusal(
            "a2ui_components_path_invalid",
            detail=f"components_path is not valid JSON: {exc}",
        )
    if not isinstance(parsed, list):
        return refusal(
            "a2ui_components_path_invalid",
            detail="components_path JSON must be an array of component objects",
        )
    non_objects = [index for index, entry in enumerate(parsed) if not isinstance(entry, dict)]
    if non_objects:
        return refusal(
            "a2ui_components_path_invalid",
            detail=(
                "components_path JSON must be an array of component OBJECTS; "
                f"non-object entries at index(es): {non_objects}"
            ),
        )
    return parsed


__all__ = [
    "MAX_REPORTED_SURFACE_IDS",
    "active_app_and_session",
    "apply_messages",
    "current_surface_components",
    "existing_surface",
    "merged_surface_components",
    "resolve_components",
    "surface_registry_fields",
]
