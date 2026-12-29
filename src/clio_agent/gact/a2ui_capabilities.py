"""A2UI 0.9 capability negotiation: the GACT binding (S3).

docs/design/a2ui-compat-campaign-2026-09.md S3 — the owner module for the
official capability-negotiation objects the protocol defines as TRANSPORT
METADATA (A2A puts them in message metadata; GACT's binding is written down
in ``docs/gact/a2ui-binding.md``):

* ``a2uiClientCapabilities`` (renderer -> agent): what catalogs the client
  can render, preference-ordered, under metadata key ``a2uiClientCapabilities``.
* ``a2uiAgentCapabilities`` / :func:`agent_capabilities` (agent -> renderer):
  what catalogs THIS server can produce, ``{"v0.9": {supportedCatalogIds,
  acceptsInlineCatalogs: false}}``.
* ``a2uiClientDataModel`` (renderer -> the creating server ONLY): the
  client's live surface data model, under metadata key ``a2uiClientDataModel``,
  carried through onto an accepted message as ``a2ui_client_data_model``.

This module never decides routing/completion (⚑ #1) — it VALIDATES (schema),
REMEMBERS (session metadata, no fifth store — RULE 4), and DOOR-GUARDS
(:func:`apply_client_metadata_guards`, the one guard every client-writable
ingest calls). Every degradation is a typed reason recorded through the S2
ledger (:func:`clio_agent.gact.a2ui_catalogs.reasons.record_a2ui_catalog_reason`,
via the registry's ``record_session_reason`` so it also lands in the
per-session ledger ``CatalogRegistry.session_reasons`` reads back) — never
silently dropped, coerced, or defaulted (no-silent-fallback ground rule).

**Session-scoped memory.** ``a2uiClientCapabilities`` persists on
``Session.metadata[A2UI_CLIENT_CAPABILITIES_METADATA_KEY]`` through the
existing :meth:`~clio_agent.gact.sessions.SessionStore.update` path (shallow
metadata merge + flush-to-disk), so "last advertisement wins" and survives a
process restart exactly like ``goal``/``loop`` state (RULE 4: no fifth
store). It is never stored in a NEW structure.

**Sub-agent stripping.** :func:`strip_renderer_metadata` removes the raw
wire keys (``a2uiClientCapabilities``, ``a2uiClientDataModel``) AND the
accepted-message's renamed keys from any metadata mapping about to ride onto
a spawned child/expert turn — the protocol's own rule ("sent exclusively to
the server that created the surface... orchestrators MUST strip it before
sub-agents"), applied at every site :mod:`clio_agent.gact.turn_spawn` and
:mod:`clio_agent.gact.agent_message_transport` hand a metadata mapping to a
child session.

**Selection and per-row projection live in a sibling module.** Catalog
SELECTION (:func:`~clio_agent.gact.a2ui_capability_selection.select_catalog`,
:class:`~clio_agent.gact.a2ui_capability_selection.CatalogSelection`) and the
per-agent catalog projection
(:func:`~clio_agent.gact.a2ui_capability_selection.resolution_catalog_ids`)
are a distinct concern from parsing/remembering/door-guarding,
so they live in :mod:`clio_agent.gact.a2ui_capability_selection` (hygiene
split, issue #1369) — re-exported here so no existing import path changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_schemas.a2ui.v0_9_1.capabilities import A2UIAgentCapabilities, A2UIClientCapabilities
from clio_schemas.a2ui.v0_9_1.data_model import A2UIClientDataModel
from pydantic import ValidationError as _PydanticValidationError

from clio_agent.gact.a2ui_capability_selection import (
    CatalogSelection,
    resolution_catalog_ids,
    select_catalog,
)
from clio_agent.gact.a2ui_catalogs.activation import session_producible_catalog_ids

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.a2ui_catalogs.registry import CatalogRegistry

#: ``Session.metadata`` key holding the last-remembered client capabilities
#: object (no fifth store — RULE 4, mirrors ``goal.GOAL_METADATA_KEY``).
A2UI_CLIENT_CAPABILITIES_METADATA_KEY = "a2ui_client_capabilities"

#: Message-metadata key an accepted message/action carries the validated
#: client data model under (the renamed, normalized form of the wire's
#: ``a2uiClientDataModel``).
A2UI_CLIENT_DATA_MODEL_METADATA_KEY = "a2ui_client_data_model"

#: The raw A2A/renderer transport-metadata keys a client may attach to a
#: message or action. NOT reserved (RESERVED_CLIENT_METADATA_KEYS in
#: ``gact/messaging.py`` stays untouched) — a client is free to send them;
#: this module validates and normalizes them at the door.
A2UI_CLIENT_CAPABILITIES_WIRE_KEY = "a2uiClientCapabilities"
A2UI_CLIENT_DATA_MODEL_WIRE_KEY = "a2uiClientDataModel"

#: Every metadata key :func:`strip_renderer_metadata` removes before a
#: spawned child/expert turn ever sees a mapping derived from a parent
#: message/session: both raw wire keys (defence in depth — a caller that
#: forwards an un-normalized client mapping is still covered) plus BOTH
#: accepted-message renamed keys (the ones actually stored once
#: :func:`apply_client_metadata_guards` has run -- note
#: ``A2UI_CLIENT_CAPABILITIES_METADATA_KEY`` doubles as the SESSION metadata
#: key for the remembered advertisement; :func:`client_capabilities` reads
#: ``Session.metadata`` directly and never goes through this strip, so
#: including it here only affects a message/action metadata mapping).
RENDERER_METADATA_KEYS: frozenset[str] = frozenset(
    {
        A2UI_CLIENT_CAPABILITIES_WIRE_KEY,
        A2UI_CLIENT_CAPABILITIES_METADATA_KEY,
        A2UI_CLIENT_DATA_MODEL_WIRE_KEY,
        A2UI_CLIENT_DATA_MODEL_METADATA_KEY,
    }
)


class A2UICapabilitiesError(ValueError):
    """A typed capabilities/data-model refusal (a door raises this as a 422).

    ``reason`` is a key in
    :data:`clio_agent.gact.a2ui_catalogs.reasons._A2UI_CATALOG_REASON_DEFINITIONS`
    -- the caller is expected to record it via the registry's
    ``record_session_reason`` (never silently swallowed) and translate it
    into an ``ErrorEnvelope`` with that same code.
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def parse_client_capabilities(
    metadata: Mapping[str, Any] | None,
) -> A2UIClientCapabilities | None:
    """Validate ``metadata[A2UI_CLIENT_CAPABILITIES_WIRE_KEY]``, or ``None`` if absent.

    Args:
        metadata: A client-supplied metadata mapping (message or action body).

    Returns:
        The validated capabilities object, or ``None`` when the key is absent
        (an absent advertisement is NOT an error here — :func:`select_catalog`
        is where "no advertisement yet" becomes the typed
        ``a2ui_client_capabilities_unknown`` reason, at SELECTION time, per
        the issue's contract).

    Raises:
        A2UICapabilitiesError: ``reason="a2ui_client_capabilities_invalid"`` when
            the value does not validate as the official ``A2UIClientCapabilities``
            shape; ``reason="a2ui_inline_catalogs_unsupported"`` when the client
            sent ``inlineCatalogs`` (this agent advertises
            ``acceptsInlineCatalogs: false`` — the protocol says a client should
            only send them when the agent accepts them).
    """

    if not metadata or A2UI_CLIENT_CAPABILITIES_WIRE_KEY not in metadata:
        return None
    raw = metadata[A2UI_CLIENT_CAPABILITIES_WIRE_KEY]
    try:
        caps = A2UIClientCapabilities.model_validate(raw)
    except _PydanticValidationError as exc:
        raise A2UICapabilitiesError(
            f"{A2UI_CLIENT_CAPABILITIES_WIRE_KEY} is not a valid A2UI 0.9 client "
            f"capabilities object: {exc}",
            reason="a2ui_client_capabilities_invalid",
        ) from exc
    if caps.v0_9.inlineCatalogs:
        raise A2UICapabilitiesError(
            "inlineCatalogs is unsupported: this agent advertises acceptsInlineCatalogs: false",
            reason="a2ui_inline_catalogs_unsupported",
        )
    return caps


def parse_client_data_model(
    metadata: Mapping[str, Any] | None,
) -> A2UIClientDataModel | None:
    """Validate ``metadata[A2UI_CLIENT_DATA_MODEL_WIRE_KEY]``, or ``None`` if absent.

    Shape validation only (S3 scope) — S5 owns ingestion/fold semantics.

    Raises:
        A2UICapabilitiesError: ``reason="a2ui_client_data_model_invalid"`` when
            the value does not validate as the official ``A2UIClientDataModel``
            shape (``{"version": "v0.9"|"v0.9.1", "surfaces": {...}}``).
    """

    if not metadata or A2UI_CLIENT_DATA_MODEL_WIRE_KEY not in metadata:
        return None
    raw = metadata[A2UI_CLIENT_DATA_MODEL_WIRE_KEY]
    try:
        return A2UIClientDataModel.model_validate(raw)
    except _PydanticValidationError as exc:
        raise A2UICapabilitiesError(
            f"{A2UI_CLIENT_DATA_MODEL_WIRE_KEY} is not a valid A2UI 0.9 client data "
            f"model object: {exc}",
            reason="a2ui_client_data_model_invalid",
        ) from exc


def session_requested_send_data_model(app: "FastAPI", session_id: str, *, view: Any = None) -> bool:
    """Return whether any active LIVE surface in this session requested ``sendDataModel``.

    Reads the shared active-branch visual projection
    (:func:`clio_agent.gact.a2ui_producer._common.active_surface_view`) rather
    than raw ``a2ui_store.list_wire`` so a surface from rolled-back history
    (retained only on a preservation carrier for durable viewer/audit history)
    never authorizes ``a2uiClientDataModel`` on the active branch.
    """

    store = getattr(app.state, "a2ui_store", None)
    if store is None:
        return False
    if view is None:
        from clio_agent.gact.a2ui_producer._common import active_surface_view  # noqa: PLC0415

        view = active_surface_view(app, session_id)
    for surface in view.list_live(app, session_id):
        for message in getattr(surface, "messages", None) or []:
            if not isinstance(message, Mapping):
                continue
            create = message.get("createSurface")
            if isinstance(create, Mapping) and bool(create.get("sendDataModel")):
                return True
    return False


_LIVE_CAPS_KEY = "a2ui_live_client_capabilities"
_LIVE_GEN_KEY = "a2ui_live_client_capabilities_gen"


def _live_caps_store(
    app: "FastAPI",
) -> dict[str, tuple[int, A2UIClientCapabilities]]:
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    return per_app_dict(_LIVE_CAPS_KEY, app=app)


def _live_gen_store(app: "FastAPI") -> dict[str, int]:
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415

    return per_app_dict(_LIVE_GEN_KEY, app=app)


def _bump_live_gen(app: "FastAPI", session_id: str) -> int:
    gens = _live_gen_store(app)
    nxt = gens.get(session_id, 0) + 1
    gens[session_id] = nxt
    return nxt


def remember_client_capabilities(
    app: "FastAPI", session_id: str, caps: A2UIClientCapabilities
) -> None:
    """Record ``caps`` as the session's active and last-advertised client capabilities.

    "Last advertisement wins": a later advertisement with a different
    ``supportedCatalogIds`` list overwrites the live in-memory entry and the
    durable ``Session.metadata`` key (RULE 4, no fifth store). Identical
    advertisements still refresh the live attachment in memory without
    rewriting ``sessions.json`` on disk.
    """

    session = app.state.sessions.get(session_id)
    if session is None:
        return
    gen = _bump_live_gen(app, session_id)
    _live_caps_store(app)[session_id] = (gen, caps)
    dumped = caps.model_dump(mode="json", by_alias=True, exclude_none=True)
    existing = (session.metadata or {}).get(A2UI_CLIENT_CAPABILITIES_METADATA_KEY)
    if existing == dumped:
        return
    app.state.sessions.update(
        session_id,
        metadata_patch={A2UI_CLIENT_CAPABILITIES_METADATA_KEY: dumped},
    )


def forget_live_renderer(app: "FastAPI", session_id: str) -> None:
    """Drop all in-memory live renderer state for a deleted session."""

    _live_caps_store(app).pop(session_id, None)
    _live_gen_store(app).pop(session_id, None)


def clear_client_capabilities(app: "FastAPI", session_id: str) -> None:
    """Explicitly clear both live and durable client capabilities for ``session_id``."""

    _bump_live_gen(app, session_id)
    _live_caps_store(app).pop(session_id, None)
    session = app.state.sessions.get(session_id)
    if session is None:
        return
    if (session.metadata or {}).get(A2UI_CLIENT_CAPABILITIES_METADATA_KEY) is None:
        return
    app.state.sessions.update(
        session_id,
        metadata_patch={A2UI_CLIENT_CAPABILITIES_METADATA_KEY: None},
    )


def detach_live_renderer(app: "FastAPI", session_id: str) -> None:
    """Drop the live renderer attachment once no SSE subscriber and no turn remain.

    Called when the last session SSE subscriber disconnects so a subsequent
    headless REST caller never inherits stale Web/Desktop capabilities. If a
    turn is currently in flight, detachment waits until that turn releases and
    is skipped if a client re-subscribes or re-advertises in the meantime.
    """

    live = _live_caps_store(app)
    entry = live.get(session_id)
    if entry is None:
        return
    observed_gen = entry[0]

    def _finish() -> None:
        bus = getattr(app.state, "bus", None)
        if bus is not None and bus.subscriber_count(session_id) > 0:
            return
        current = live.get(session_id)
        if current is not None and current[0] == observed_gen:
            live.pop(session_id, None)

    runner = getattr(app.state, "turn_runner", None)
    if runner is not None and hasattr(runner, "run_when_released"):
        runner.run_when_released(session_id, _finish)
    else:
        _finish()


def active_client_capabilities(app: "FastAPI", session_id: str) -> A2UIClientCapabilities | None:
    """Return the session's currently active live client capabilities, or ``None``.

    Unlike :func:`client_capabilities` (which reads the durable record on
    ``Session.metadata``), this reflects only capabilities actively advertised
    in this server process while the renderer has not detached or cleared.
    """

    if app.state.sessions.get(session_id) is None:
        return None
    entry = _live_caps_store(app).get(session_id)
    return entry[1] if entry is not None else None


def update_client_capabilities(
    app: "FastAPI", session_id: str, raw_client: Any
) -> A2UIClientCapabilities | None:
    """Validate and apply a direct capability update (``PUT /a2ui/capabilities``).

    ``raw_client is None`` clears capabilities; any non-None value is validated
    through the same strict :func:`parse_client_capabilities` guard and records
    typed refusal reasons in the S2 per-session ledger before re-raising.
    """

    if raw_client is None:
        clear_client_capabilities(app, session_id)
        return None
    registry: "CatalogRegistry | None" = getattr(app.state, "a2ui_catalogs", None)
    try:
        caps = parse_client_capabilities({A2UI_CLIENT_CAPABILITIES_WIRE_KEY: raw_client})
    except A2UICapabilitiesError as exc:
        if registry is not None:
            registry.record_session_reason(session_id, exc.reason)
        raise
    assert caps is not None
    remember_client_capabilities(app, session_id, caps)
    return caps


def normalize_message_renderer_metadata(
    app: "FastAPI | None", session_id: str, metadata: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Strip capability metadata from per-message/attempt payloads and normalize data models.

    ``a2uiClientCapabilities`` is session-level state already remembered via
    :func:`apply_client_metadata_guards` and must never accumulate on individual
    messages or retry attempts. ``a2uiClientDataModel`` carries changing
    per-turn form/surface state and is normalized (and per-surface filtered)
    into :data:`A2UI_CLIENT_DATA_MODEL_METADATA_KEY`.
    """

    out = dict(metadata) if metadata else {}
    out.pop(A2UI_CLIENT_CAPABILITIES_WIRE_KEY, None)
    out.pop(A2UI_CLIENT_CAPABILITIES_METADATA_KEY, None)
    if A2UI_CLIENT_DATA_MODEL_WIRE_KEY in out:
        raw_dm_payload = out.pop(A2UI_CLIENT_DATA_MODEL_WIRE_KEY)
        if app is not None:
            from clio_agent.gact.a2ui_actions.client_state import (  # noqa: PLC0415
                filter_owned_data_model,
            )

            parsed_dm = parse_client_data_model({A2UI_CLIENT_DATA_MODEL_WIRE_KEY: raw_dm_payload})
            if parsed_dm is not None:
                filtered_dm = filter_owned_data_model(app, session_id, parsed_dm)
                raw_dm_payload = filtered_dm.model_dump(
                    mode="json", by_alias=True, exclude_none=True
                )
        out[A2UI_CLIENT_DATA_MODEL_METADATA_KEY] = raw_dm_payload
    return out


def apply_client_metadata_guards(
    app: "FastAPI",
    session_id: str,
    metadata: Mapping[str, Any] | None,
    *,
    view: Any = None,
) -> A2UIClientDataModel | None:
    """Validate, remember, and typed-record A2UI renderer transport metadata.

    The ONE door guard every client-writable ingest that MAY carry
    ``a2uiClientCapabilities``/``a2uiClientDataModel`` calls (POST
    ``/messages`` and the A2UI action route): parses + validates
    ``a2uiClientCapabilities`` (remembering it on success regardless of what
    happens afterward in the caller), parses + validates
    ``a2uiClientDataModel`` (refusing it when no live surface in this
    session requested ``sendDataModel``), and records every refusal's typed
    reason through the S2 per-session ledger BEFORE re-raising. A caller
    translates the raised :class:`A2UICapabilitiesError` into its own
    transport's error envelope (HTTP 422).

    Returns:
        The validated client data model, or ``None`` when the request
        carried none. A caller that wants to carry it through onto an
        accepted record (message/action) attaches it itself, under
        :data:`A2UI_CLIENT_DATA_MODEL_METADATA_KEY`.

    The WHOLE request is validated before anything is remembered: a request
    that carries a perfectly valid ``a2uiClientCapabilities`` alongside an
    ``a2uiClientDataModel`` that gets refused (malformed, or not requested by
    any live surface) must not leave the capabilities persisted -- a refused
    request has no partial effects.
    """

    registry: "CatalogRegistry | None" = getattr(app.state, "a2ui_catalogs", None)
    try:
        caps = parse_client_capabilities(metadata)
        data_model = parse_client_data_model(metadata)
        if data_model is not None and not session_requested_send_data_model(
            app, session_id, view=view
        ):
            raise A2UICapabilitiesError(
                "a2uiClientDataModel was sent but no live surface in this session "
                "requested sendDataModel",
                reason="a2ui_data_model_not_requested",
            )
    except A2UICapabilitiesError as exc:
        if registry is not None:
            registry.record_session_reason(session_id, exc.reason)
        raise
    if caps is not None:
        remember_client_capabilities(app, session_id, caps)
    return data_model


def client_capabilities(app: "FastAPI", session_id: str) -> A2UIClientCapabilities | None:
    """Return the session's last-remembered client capabilities, or ``None``."""

    session = app.state.sessions.get(session_id)
    if session is None:
        return None
    raw = (session.metadata or {}).get(A2UI_CLIENT_CAPABILITIES_METADATA_KEY)
    if not isinstance(raw, Mapping):
        return None
    try:
        return A2UIClientCapabilities.model_validate(raw)
    except _PydanticValidationError:
        # A value this module itself wrote can only fail to re-validate if the
        # stored session row was hand-edited/corrupted out of band -- never a
        # bare None: record the SAME typed reason parsing uses, tagged
        # source="stored" so it is distinguishable from a live parse failure,
        # then treat it as "no advertisement" (never crash a read path over
        # it; the typed a2ui_client_capabilities_unknown reason still fires at
        # selection time).
        registry: "CatalogRegistry | None" = getattr(app.state, "a2ui_catalogs", None)
        if registry is not None:
            registry.record_session_reason(
                session_id, "a2ui_client_capabilities_invalid", source="stored"
            )
        return None


def agent_capabilities(app: "FastAPI", session_id: str | None) -> dict[str, Any]:
    """Build the official ``{"v0.9": {supportedCatalogIds, acceptsInlineCatalogs}}``.

    Args:
        app: The FastAPI app carrying ``app.state.a2ui_catalogs``.
        session_id: A session to scope ``supportedCatalogIds`` to its
            PRODUCIBLE set -- exactly the catalogs the session's agent
            declares, in its declared preference order (v15 S8; no builtin
            is implicit) -- or ``None`` for the server-wide capability
            (every INSTALLED catalog in registry order, builtins then
            installed plugins' catalogs; no agent is in scope, so the order states no
            preference) -- the shape ``GET /v1/capabilities`` advertises.

    Returns:
        A plain dict (``by_alias=True`` dump) validated round-trip through
        :class:`A2UIAgentCapabilities` so a malformed id list can never reach
        the wire silently coerced.
    """

    if session_id is not None:
        ids = session_producible_catalog_ids(app, session_id)
    else:
        registry: "CatalogRegistry | None" = getattr(app.state, "a2ui_catalogs", None)
        installed = registry.installed() if registry else []
        ids = list(dict.fromkeys(entry.catalog_id for entry in installed))
    return _official_capabilities(ids)


def builtin_agent_capabilities(app: "FastAPI") -> dict[str, Any]:
    """The server-wide capability object over the builtin catalogs only.

    Needs no plugin-store I/O. ``GET /v1/capabilities`` serves it, with a typed
    degradation, only until the first installed-catalog snapshot is collected.
    """

    registry: "CatalogRegistry | None" = getattr(app.state, "a2ui_catalogs", None)
    builtin = registry.builtin() if registry else []
    return _official_capabilities(list(dict.fromkeys(entry.catalog_id for entry in builtin)))


def _official_capabilities(ids: list[str]) -> dict[str, Any]:
    model = A2UIAgentCapabilities.model_validate(
        {"v0.9": {"supportedCatalogIds": ids, "acceptsInlineCatalogs": False}}
    )
    return model.model_dump(mode="json", by_alias=True)


def strip_renderer_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return ``metadata`` with every renderer transport-metadata key removed.

    The protocol's own rule for ``sendDataModel``: "sent exclusively to the
    server that created the surface"; "orchestrators MUST strip it before
    sub-agents." Applied at every site that hands a metadata mapping derived
    from a parent turn/session to a spawned child/expert turn (see the module
    docstring). A no-op (returns ``{}``) for an absent/empty mapping.
    """

    if not metadata:
        return {}
    return {key: value for key, value in metadata.items() if key not in RENDERER_METADATA_KEYS}


__all__ = [
    "A2UI_CLIENT_CAPABILITIES_METADATA_KEY",
    "A2UI_CLIENT_CAPABILITIES_WIRE_KEY",
    "A2UI_CLIENT_DATA_MODEL_METADATA_KEY",
    "A2UI_CLIENT_DATA_MODEL_WIRE_KEY",
    "RENDERER_METADATA_KEYS",
    "A2UICapabilitiesError",
    "CatalogSelection",
    "active_client_capabilities",
    "agent_capabilities",
    "apply_client_metadata_guards",
    "clear_client_capabilities",
    "client_capabilities",
    "detach_live_renderer",
    "forget_live_renderer",
    "normalize_message_renderer_metadata",
    "parse_client_capabilities",
    "parse_client_data_model",
    "remember_client_capabilities",
    "resolution_catalog_ids",
    "select_catalog",
    "session_requested_send_data_model",
    "strip_renderer_metadata",
    "update_client_capabilities",
]
