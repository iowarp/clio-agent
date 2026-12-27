"""The in-process snapshot behind ``GET /v1/provider-catalog``.

Discovery is a handshake per provider, so ordinary reads serve one snapshot
instead of re-probing every provider. Parts of it are retired as follows:

* ``refresh=true`` re-probes every provider, or only ``provider=<id>``.
* :func:`invalidate_provider` — called when a provider's credential state
  changes out of band (sign-in completed, an explicit "Check provider") —
  drops that provider's cached handshake and marks its snapshot entry for
  re-discovery on the very next read, so no client has to know to ask. An
  invalidation that arrives while a read is awaiting discovery is kept for the
  next read, never dropped.
* A changed set of saved servers or addresses is picked up on the next read,
  using one configuration snapshot for all of that read's endpoint decisions.
* A provider served from its last-good list (a live probe came back empty) is
  re-probed in the background with bounded backoff until a live answer
  replaces it (:mod:`clio_agent.gact.provider_catalog_reprobe`).

Every write stamps the providers it covers with a monotonically increasing
sequence number (:func:`provider_seq`), so a slower background re-probe never
merges its older answer over a newer refresh.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clio_agent.gact.events import Event
from clio_agent.gact.local_server_store import LocalServerEntry, catalog_servers, with_saved_address
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.provider_catalog import discover_provider
from clio_agent.policy.model_providers import provider_refusal
from clio_agent.providers.api_base import normalize as _normalize_api_base
from clio_agent.providers.catalog import as_lm_presets
from clio_agent.providers.handshake import cache as handshake_cache
from clio_agent.providers.identity import EndpointKey, endpoint_key
from clio_agent.providers.model_discovery import LAST_GOOD_CATALOG_SOURCE

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import LMProviderPreset

_INVALIDATED_ATTR = "provider_catalog_invalidated"
_SEQ_ATTR = "provider_catalog_seq"
_CHECKING_ATTR = "provider_catalog_checking"
_SEQUENCE = itertools.count(1)


class UnknownCatalogProviderError(LookupError):
    """``provider=<id>`` named no registered provider preset."""


def invalidate_provider(app: "FastAPI", provider_id: str) -> None:
    """Retire one provider's catalog evidence after its credential state changed.

    Drops every cached handshake report and stored endpoint/deployment capability
    record for the provider, and marks its snapshot entry so the next catalog read
    re-discovers it (with no ``refresh`` flag needed). Other providers' entries are
    untouched.
    """
    from clio_agent.providers.capabilities import invalidation as cap_invalidation  # noqa: PLC0415

    handshake_cache.invalidate_provider(provider_id)
    cap_invalidation.invalidate_provider(provider_id)
    _pending(app).add(provider_id)


def _pending(app: "FastAPI") -> set[str]:
    pending = getattr(app.state, _INVALIDATED_ATTR, None)
    if not isinstance(pending, set):
        pending = set()
        setattr(app.state, _INVALIDATED_ATTR, pending)
    return pending


def _checking(app: "FastAPI") -> set[str]:
    checking = getattr(app.state, _CHECKING_ATTR, None)
    if not isinstance(checking, set):
        checking = set()
        setattr(app.state, _CHECKING_ATTR, checking)
    return checking


def mark_checking(app: "FastAPI", provider_ids: "Iterable[str]") -> None:
    """Record that a background probe is now RUNNING for ``provider_ids``.

    Purely a live "in flight right now" signal for :func:`read_catalog`'s
    per-response overlay -- never merged into the persisted snapshot, since
    "checking" is a property of this instant, not of the cached record. Set
    by :mod:`clio_agent.gact.provider_catalog_reprobe` around its own
    handshake call, so a client reading the catalog WHILE ALCF's stale entry
    is being re-probed sees "checking" instead of the stale failure quietly
    flipping to ready with nothing in between (#1446 follow-up).
    """
    _checking(app).update(provider_ids)


def clear_checking(app: "FastAPI", provider_ids: "Iterable[str]") -> None:
    """The counterpart to :func:`mark_checking`, called when the probe settles."""
    _checking(app).difference_update(provider_ids)


def checking_provider_ids(app: "FastAPI") -> frozenset[str]:
    """Provider ids with a background probe or unified AuthEngine check in flight right now."""
    checking = set(_checking(app))
    engine = getattr(getattr(app, "state", None), "auth_engine", None)
    if engine is not None:
        checking.update(engine.checking_dependent_targets())
    return frozenset(checking)


def provider_seq(app: "FastAPI", provider_id: str, api_base: str) -> int:
    """The sequence number of the last snapshot write for this ``(provider_id,
    api_base)`` endpoint identity (0: never) -- see :mod:`clio_agent.providers.identity`."""

    seqs = getattr(app.state, _SEQ_ATTR, None)
    if not isinstance(seqs, dict):
        return 0
    return int(seqs.get(endpoint_key(provider_id, api_base), 0))


def commit(app: "FastAPI", payload: dict[str, Any], provider_ids: list[str]) -> None:
    """Install ``payload`` as the snapshot and stamp the providers it re-evidenced.

    Each id is stamped under its endpoint identity -- ``(provider_id,
    normalized api_base)``, the api_base its OWN record in ``payload`` was
    actually discovered against -- so a provider whose configured endpoint
    changes stamps a different key rather than overwriting the freshness
    ledger for its old one (model-capabilities brief Part 3).
    """

    seqs = getattr(app.state, _SEQ_ATTR, None)
    if not isinstance(seqs, dict):
        seqs = {}
        setattr(app.state, _SEQ_ATTR, seqs)
    stamp = next(_SEQUENCE)
    by_id = {
        str(record.get("id")): record
        for record in payload.get("providers") or []
        if isinstance(record, dict)
    }
    for provider_id in provider_ids:
        api_base = str(by_id.get(provider_id, {}).get("endpoint") or "")
        seqs[endpoint_key(provider_id, api_base)] = stamp
    app.state.provider_catalog = payload


def publish(app: "FastAPI", payload: dict[str, Any]) -> None:
    """Broadcast catalog updates globally (reaches ``/v1/events`` and every active session stream)."""

    app.state.bus.publish(Event(type="provider_catalog.refreshed", session_id="", payload=payload))


def update_model_context_controls(
    app: "FastAPI", provider_id: str, model_id: str, controls: dict[str, Any]
) -> None:
    """Patch one model's ``context_controls`` in the live catalog snapshot and notify clients.

    Avoids re-running a provider handshake just because a user saved a working-context
    choice, while ensuring ``GET /v1/provider-catalog`` and SSE subscribers reflect
    the new choice immediately.
    """
    cached = getattr(app.state, "provider_catalog", None)
    if not isinstance(cached, dict):
        return
    providers = cached.get("providers")
    if not isinstance(providers, list):
        return
    changed = False
    updated_providers: list[Any] = []
    for provider in providers:
        if not isinstance(provider, dict) or str(provider.get("id") or "") != provider_id:
            updated_providers.append(provider)
            continue
        models = provider.get("models")
        if not isinstance(models, list):
            updated_providers.append(provider)
            continue
        updated_models: list[Any] = []
        for row in models:
            if isinstance(row, dict) and str(row.get("model_id") or "") == model_id:
                updated_models.append({**row, "context_controls": controls})
                changed = True
            else:
                updated_models.append(row)
        updated_providers.append({**provider, "models": updated_models})
    if not changed:
        return
    payload = {**cached, "providers": updated_providers}
    app.state.provider_catalog = payload
    publish(app, _with_checking_overlay(app, payload))


def _payload(providers: list[dict[str, Any]]) -> dict[str, Any]:
    return {"catalog_id": "active", "providers": providers, "authoritative": "live_handshake"}


def is_stale(record: dict[str, Any]) -> bool:
    """Whether a provider record is a served last-good list (not current evidence)."""

    freshness = record.get("freshness")
    return isinstance(freshness, dict) and freshness.get("source") == LAST_GOOD_CATALOG_SOURCE


def stale_provider_ids(payload: Any) -> list[str]:
    """Ids of the providers ``payload`` serves from a last-good list."""

    if not isinstance(payload, dict):
        return []
    return [
        str(provider.get("id") or "")
        for provider in payload.get("providers") or []
        if isinstance(provider, dict) and provider.get("id") and is_stale(provider)
    ]


def merge(payload: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    """Replace the matching provider entries in ``payload`` (preset order is kept)."""

    by_id = {str(record.get("id")): record for record in records}
    providers = [
        by_id.pop(str(provider.get("id")), provider)
        for provider in payload.get("providers") or []
        if isinstance(provider, dict)
    ]
    providers.extend(by_id.values())
    return _payload(providers)


def _configured_preset_override(app: "FastAPI") -> tuple[str, Any] | None:
    """The one preset row whose ``api_base`` the active bind has overridden.

    ``app.state.lm_config`` (set by ``PUT /v1/providers/lm``) carries the
    endpoint a person actually configured; the static catalog preset only
    ever carries its compiled-in default. Discovery for that ONE bound
    provider must probe the CONFIGURED endpoint -- otherwise a llama.cpp/vLLM
    server pointed at a non-default port is never actually asked, its real
    model id is never discovered, and the catalog keeps serving whatever the
    default port would have answered (#1418 cause C).

    Returns ``(provider_id, overridden_preset)``, or ``None`` when nothing is
    bound or the bound endpoint matches the catalog default already (compared
    normalized -- Part 3 -- so a cosmetic difference like a trailing slash
    never reads as an override). This app runs one active LM at a time, so
    there is still only ever one relevant api_base per provider_id; what Part
    3 adds is that the freshness ledger (:func:`provider_seq` / :func:`commit`)
    is keyed on that api_base too, not just the id, so a rebind's discovery
    can never be mistaken for stale evidence of the id's PREVIOUS endpoint.
    A rebind also still invalidates the whole snapshot wholesale
    (``app.state.provider_catalog = None`` in the ``PUT`` handler); this only
    has to pick the right base for the rebuild that follows.
    """
    cfg = getattr(app.state, "lm_config", None) or {}
    provider_id = str(cfg.get("provider_id") or "")
    api_base = str(cfg.get("api_base") or "")
    if not provider_id or not api_base:
        return None
    preset = next((p for p in as_lm_presets() if p.id == provider_id), None)
    if preset is None or _normalize_api_base(preset.api_base) == _normalize_api_base(api_base):
        return None
    return provider_id, preset.model_copy(update={"api_base": api_base})


@dataclass(frozen=True)
class CatalogPresets:
    """Endpoint identities and custom-server origins for one catalog read."""

    by_id: dict[str, LMProviderPreset]
    custom_origins: dict[str, str]


def resolve_presets(app: "FastAPI", servers: tuple[LocalServerEntry, ...]) -> CatalogPresets:
    """Every catalog preset, with the actively bound provider's api_base override applied.

    The single source both :func:`discover` and the freshness-ledger seq
    lookups use for "what api_base is this provider_id's identity right now",
    so the two stay consistent (:func:`_configured_preset_override`).
    """

    # A runtime's address saved on Settings > Providers is the one probed.
    presets = {preset.id: with_saved_address(preset, servers) for preset in as_lm_presets()}
    override = _configured_preset_override(app)
    if override is not None:
        presets[override[0]] = override[1]
    custom_origins = {}
    for preset_id, preset in _saved_servers(servers):
        presets.setdefault(preset.id, preset)
        custom_origins[preset.id] = preset_id
    return CatalogPresets(presets, custom_origins)


def _resolve_presets(app: "FastAPI") -> dict[str, "LMProviderPreset"]:
    """Resolve a fresh view for synchronous consumers."""
    return resolve_presets(app, catalog_servers()).by_id


def _saved_servers(servers: tuple[LocalServerEntry, ...]) -> list[tuple[str, "LMProviderPreset"]]:
    """Each saved custom server as its own catalog provider, keyed by its server id.

    A custom server (``server-<slug>``) is reached through the preset it was
    saved with (the OpenAI-compatible ``vllm`` one), at its own address and
    under its own id, so discovery lists its models and the fleet sees it as an
    account. Its key is resolved by id via ``clio_agent.vault``. Returns
    ``(id of the preset it is reached through, its own preset)`` pairs. Never
    raises: an unreadable configuration lists no servers.
    """

    bases = {preset.id: preset for preset in as_lm_presets()}
    return [
        (
            entry.preset_id,
            bases[entry.preset_id].model_copy(
                update={
                    "id": entry.id,
                    "label": entry.label,
                    "api_base": entry.address,
                    "managed_service_id": "",
                }
            ),
        )
        for entry in servers
        if entry.custom and entry.preset_id in bases
    ]


def saved_server_preset(provider_id: str) -> "LMProviderPreset | None":
    """A saved custom server's own catalog provider (``server-<slug>``), or ``None``.

    The catalog, the fleet and a conversation pinned to the server all name it by
    this id, so per-provider routes resolve it here as well as among the presets.
    """

    return next(
        (preset for _, preset in _saved_servers(catalog_servers()) if preset.id == provider_id),
        None,
    )


def _is_saved_server_row(row: Any) -> bool:
    return isinstance(row, dict) and bool(row.get("saved_server"))


async def discover(
    app: "FastAPI",
    provider_ids: list[str],
    *,
    refresh: bool,
    refresh_only: str = "",
    view: CatalogPresets | None = None,
) -> list[dict[str, Any]]:
    """Discover the named providers concurrently (unknown ids are skipped).

    ``refresh_only`` limits a forced refresh to that provider; siblings in
    the same batch still reconcile through the normal handshake cache.
    The provider currently bound as the active global LM is probed at its
    CONFIGURED ``api_base`` rather than the catalog preset's default; see
    :func:`_configured_preset_override`.
    """

    if view is None:
        view = resolve_presets(app, await run_off_loop(catalog_servers))
    presets, saved = view.by_id, view.custom_origins
    records = await asyncio.gather(
        *(
            discover_provider(
                presets[provider_id],
                refresh=refresh and (not refresh_only or provider_id == refresh_only),
            )
            for provider_id in provider_ids
            if provider_id in presets
        )
    )
    # A saved server's row names the preset it is reached through.
    return [
        {**record, "saved_server": True, "preset_id": saved[str(record.get("id"))]}
        if str(record.get("id")) in saved
        else record
        for record in records
    ]


def _keep_newer(
    app: "FastAPI", records: list[dict[str, Any]], seqs: dict[EndpointKey, int]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Swap in the CURRENT entry for any provider re-written while ``records`` was awaited.

    Returns the records to install and the ids they newly evidence: a provider
    whose sequence moved (a background re-probe answered meanwhile, or its
    configured endpoint changed underneath this read) keeps that newer entry
    and is not re-stamped. ``seqs`` is keyed by endpoint identity
    (:func:`provider_seq`), captured before discovery ran.
    """
    current = getattr(app.state, "provider_catalog", None)
    newer = {
        str(row.get("id")): row
        for row in ((current or {}).get("providers") or [])
        if isinstance(row, dict)
    }
    kept: list[dict[str, Any]] = []
    stamped: list[str] = []
    for record in records:
        provider_id = str(record.get("id") or "")
        api_base = str(record.get("endpoint") or "")
        key = endpoint_key(provider_id, api_base)
        if provider_seq(app, provider_id, api_base) != seqs.get(key, 0) and provider_id in newer:
            kept.append(newer[provider_id])
        else:
            kept.append(record)
            stamped.append(provider_id)
    return kept, stamped


def _schedule_reprobe(app: "FastAPI", payload: dict[str, Any]) -> None:
    from clio_agent.gact.provider_catalog_reprobe import (  # noqa: PLC0415 - cycle
        schedule_stale_reprobe,
    )

    schedule_stale_reprobe(app, payload)


async def read_catalog(
    app: "FastAPI", *, refresh: bool = False, provider_id: str = ""
) -> dict[str, Any]:
    """Serve the catalog snapshot with the live "checking" overlay applied.

    Thin wrapper around :func:`_read_catalog_snapshot` (the actual
    re-discovery logic, untouched) so every caller -- this route, tests,
    anything else that reads the catalog -- gets the same per-response
    ``checking`` stamp without that logic having to thread it through its own
    several early returns.
    """
    payload = await _read_catalog_snapshot(app, refresh=refresh, provider_id=provider_id)
    return _with_checking_overlay(app, payload)


def _with_checking_overlay(app: "FastAPI", payload: dict[str, Any]) -> dict[str, Any]:
    """Stamp each provider row with whether a background probe is running for
    it RIGHT NOW (:func:`checking_provider_ids`) -- the client's only way to
    tell "never checked" apart from "checking, hang on" instead of a stale
    row silently flipping to ready with nothing in between (#1446 follow-up).
    Never written back into the snapshot: "in flight" is a property of this
    instant, not of the cached record.
    """
    checking = checking_provider_ids(app)
    providers = payload.get("providers")
    if not isinstance(providers, list):
        return payload
    return {
        **payload,
        "providers": [
            {**provider, "checking": provider.get("id") in checking}
            if isinstance(provider, dict)
            else provider
            for provider in providers
        ],
    }


def _matches_endpoint(row: dict[str, Any], preset: LMProviderPreset) -> bool:
    """Does this evidence still refer to the preset's current endpoint?"""
    return _normalize_api_base(str(row.get("endpoint") or "")) == _normalize_api_base(
        preset.api_base
    )


def _with_saved_servers(
    app: "FastAPI", cached: dict[str, Any], presets: dict[str, "LMProviderPreset"]
) -> tuple[dict[str, Any], set[str]]:
    """Drop removed servers and rediscover added or moved endpoints.

    Saving or forgetting a server changes the providers the snapshot covers,
    so the next plain read picks that up without a full refresh.
    """

    rows = [row for row in cached.get("providers") or [] if isinstance(row, dict)]
    ids = {str(row.get("id")) for row in rows}
    builtin = {preset.id for preset in as_lm_presets()}
    changed = {pid for pid in presets if pid not in builtin and pid not in ids}
    # The address can change outside the API or while a previous read is in flight.
    for row in rows:
        pid = str(row.get("id"))
        if pid in presets and not _matches_endpoint(row, presets[pid]):
            changed.add(pid)
    kept = [row for row in rows if not _is_saved_server_row(row) or row.get("id") in presets]
    if len(kept) != len(rows):
        cached = _payload(kept)
        commit(app, cached, [])
    return cached, changed


def _retire_changed_refusals(app: "FastAPI", cached: Any) -> None:
    """Re-read the rows whose provider the policy now refuses, or allows again."""

    for row in cached.get("providers") or [] if isinstance(cached, dict) else []:
        provider_id = str(row.get("id") or "") if isinstance(row, dict) else ""
        if provider_id and bool(row.get("refused")) != bool(provider_refusal(provider_id)):
            invalidate_provider(app, provider_id)


async def _read_catalog_snapshot(
    app: "FastAPI", *, refresh: bool = False, provider_id: str = ""
) -> dict[str, Any]:
    """Serve the catalog snapshot, re-discovering exactly what must be re-discovered.

    Args:
        app: The GACT application (owns the snapshot on ``app.state``).
        refresh: Force a live re-probe (bypassing the handshake TTL cache).
        provider_id: Limit a refresh to one provider; its entry is merged into the
            snapshot. Empty means every provider.

    Raises:
        UnknownCatalogProviderError: ``provider_id`` names no registered preset.
    """

    view = resolve_presets(app, await run_off_loop(catalog_servers))
    presets = view.by_id
    preset_ids = list(presets)
    if provider_id and provider_id not in preset_ids:
        raise UnknownCatalogProviderError(provider_id)
    cached = getattr(app.state, "provider_catalog", None)
    _retire_changed_refusals(app, cached)
    pending = _pending(app)
    # Only the invalidations seen NOW are answered by this read; one that
    # arrives while discovery is awaited stays pending for the next read.
    taken = set(pending)
    seqs = {
        endpoint_key(pid, presets[pid].api_base): provider_seq(app, pid, presets[pid].api_base)
        for pid in preset_ids
        if pid in presets
    }
    if not isinstance(cached, dict) and provider_id:
        # No snapshot yet (boot, or retired by a model refresh): build it from
        # cached handshakes, forcing only the provider that was asked about.
        others, targeted = await asyncio.gather(
            discover(
                app, [pid for pid in preset_ids if pid != provider_id], refresh=False, view=view
            ),
            discover(app, [provider_id], refresh=refresh, view=view),
        )
        records, stamped = _keep_newer(app, [*others, *targeted], seqs)
        by_id = {str(record.get("id")): record for record in records}
        payload = _payload([by_id[pid] for pid in preset_ids if pid in by_id])
        pending.difference_update(taken)
        commit(app, payload, stamped)
        publish(app, payload)
        _schedule_reprobe(app, payload)
        return payload
    if not isinstance(cached, dict) or (refresh and not provider_id):
        records, stamped = _keep_newer(
            app, await discover(app, preset_ids, refresh=refresh, view=view), seqs
        )
        payload = _payload(records)
        pending.difference_update(taken)
        commit(app, payload, stamped)
        if refresh:
            publish(app, payload)
        _schedule_reprobe(app, payload)
        return payload

    cached, changed = _with_saved_servers(app, cached, presets)
    targets = sorted((taken & set(preset_ids)) | changed)
    if provider_id and (refresh or provider_id in taken) and provider_id not in targets:
        targets.append(provider_id)
    if not targets:
        _schedule_reprobe(app, cached)
        return cached
    discovered = await discover(app, targets, refresh=refresh, refresh_only=provider_id, view=view)
    records, stamped = _keep_newer(app, discovered, seqs)
    pending.difference_update(targets)
    current = getattr(app.state, "provider_catalog", None)
    payload = merge(current if isinstance(current, dict) else cached, records)
    commit(app, payload, stamped)
    publish(app, payload)
    _schedule_reprobe(app, payload)
    return payload


def cached_provider_row(
    app: "FastAPI", provider_id: str, *, view: CatalogPresets | None = None
) -> dict[str, Any] | None:
    """Return the fresh cached catalog row for ``provider_id``, or ``None`` if absent/stale."""

    if provider_id in _pending(app):
        return None
    cached = getattr(app.state, "provider_catalog", None)
    if not isinstance(cached, dict):
        return None
    preset = (view.by_id if view is not None else _resolve_presets(app)).get(provider_id)
    if preset is None:
        return None
    for row in cached.get("providers") or ():
        if not isinstance(row, dict) or str(row.get("id") or "") != provider_id:
            continue
        if not _matches_endpoint(row, preset):
            return None
        if bool(row.get("refused")) != bool(provider_refusal(provider_id)):
            return None
        return row
    return None


__all__ = [
    "CatalogPresets",
    "UnknownCatalogProviderError",
    "cached_provider_row",
    "checking_provider_ids",
    "clear_checking",
    "commit",
    "discover",
    "invalidate_provider",
    "is_stale",
    "mark_checking",
    "merge",
    "provider_seq",
    "publish",
    "read_catalog",
    "resolve_presets",
    "stale_provider_ids",
]
