"""Token-vault credential delegation endpoints (``/v1/auth/delegations``).

Exposes site discovery, delegation planning, creation, recall, and background
keeper ticking over :class:`clio_agent.vault.Vault` and
:class:`clio_agent.gact.relay_carrier.RelayCarrier`.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NoReturn

from clio_schemas.vault import (
    AskMode,
    ConsentRequired,
    CredentialExpired,
    CredentialMissing,
    Delegation,
    DelegationPlan,
    PendingDelegationPrompt,
    SignInRequired,
    SwarmOff,
    Upkeep,
    VaultError,
)
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.relay_carrier import get_relay_carrier, list_configured_relay_sites
from clio_agent.gact.vault_settings import (
    persist_provider_swarm_setting,
    persist_vault_ask_mode,
    sync_vault_settings,
)
from clio_agent.vault import (
    Keeper,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    Vault,
    format_utc_iso,
    get_vault,
)

ITSELF_UPKEEP_WARNING = (
    "This site will hold a refresh token until you sign out at the provider; "
    "Taking back deletes the site's file if the site is reachable."
)

_DURATION_PART_RE = re.compile(r"(\d+)\s*([dhms])", re.IGNORECASE)
_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_UPKEEP_ALIASES: dict[str, Upkeep | None] = {
    "auto": None,
    "source": Upkeep.SOURCE,
    "itself": Upkeep.ITSELF,
    "nothing": Upkeep.NOTHING,
    "static": Upkeep.NOTHING,
}


class _DelegationRequest(BaseModel):
    """Payload accepted by ``POST /v1/auth/delegations/plan`` and ``POST /v1/auth/delegations``."""

    site: str = Field(..., min_length=1)
    providers: list[str] = Field(..., min_length=1)
    duration_seconds: int = Field(default=14400, ge=60)
    duration: str | None = Field(default=None)
    until_recalled: bool = Field(default=False)
    upkeep_overrides: dict[str, str] | None = Field(default=None)
    remember_for_site: bool = Field(default=False)


class _ApproveDelegationRequest(BaseModel):
    """Payload accepted by ``POST /v1/auth/delegations/approve``."""

    request_id: str | None = Field(default=None)
    pending_id: str | None = Field(default=None)
    site: str | None = Field(default=None)
    providers: list[str] | None = Field(default=None)
    duration_seconds: int | None = Field(default=None, ge=60)
    duration: str | None = Field(default=None)
    until_recalled: bool | None = Field(default=None)
    upkeep_overrides: dict[str, str] | None = Field(default=None)
    remember_for_site: bool = Field(default=False)
    ask_mode: AskMode | None = Field(default=None)
    ask_scope: Literal["site", "global"] = Field(default="site")


class _ProviderSwarmRequest(BaseModel):
    """Payload accepted by ``PUT /v1/auth/providers/{provider}/swarm``."""

    enabled: bool | None = Field(default=None)
    swarm: Literal["on", "off", "auto"] | None = Field(default=None)


@dataclass
class _PendingDelegationEntry:
    """In-memory pending launch-approval record held on ``app.state``."""

    prompt: PendingDelegationPrompt
    providers: list[str]
    sites: list[str]
    lease_until: datetime | None
    until_recalled: bool
    upkeep_overrides: dict[str, str] | None = None
    event: asyncio.Event | None = None
    decision: Literal["pending", "approved", "declined"] = "pending"
    delegations: list[Delegation] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class DelegationLaunchResult:
    """Outcome of :func:`request_or_auto_delegate`."""

    status: Literal["delegated", "pending"]
    plan: DelegationPlan
    delegations: list[Delegation] = field(default_factory=list)
    pending: PendingDelegationPrompt | None = None


def _pending_registry(app: Any) -> tuple[threading.Lock, dict[str, _PendingDelegationEntry]]:
    lock = getattr(app.state, "_pending_delegations_lock", None)
    store = getattr(app.state, "_pending_delegations", None)
    if lock is None or store is None:
        lock = threading.Lock()
        store = {}
        app.state._pending_delegations_lock = lock
        app.state._pending_delegations = store
    return lock, store


def _home_vault(app: Any) -> Vault:
    vault = get_vault()
    if (
        vault.identity.role == "home"
        and not os.environ.get("CLIO_VAULT_DIR", "").strip()
        and vault.carrier is None
    ):
        vault.set_carrier(get_relay_carrier(app))
    return vault


def _format_utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _emit_pending_event(
    app: Any,
    event_type: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
) -> None:
    bus = getattr(app.state, "bus", None)
    if bus is None:
        return
    try:
        bus.publish(Event(type=event_type, session_id=GLOBAL_EVENT_STREAM, payload=payload))
        if session_id and session_id != GLOBAL_EVENT_STREAM:
            bus.publish(Event(type=event_type, session_id=session_id, payload=payload))
    except Exception:  # noqa: BLE001
        pass


async def request_or_auto_delegate(
    app: Any,
    *,
    providers: list[str],
    sites: list[str],
    lease_until: datetime | None,
    until_recalled: bool = False,
    upkeep_overrides: dict[str, str] | None = None,
    session_id: str | None = None,
    run_label: str | None = None,
    wait_timeout_s: float = 0.0,
) -> DelegationLaunchResult:
    """Plan delegation and either auto-delegate or queue a pending approval prompt.

    Honours ``vault.ask`` (``every_launch`` | ``once_per_site`` | ``never``) and
    ``<vault_dir>/approved_sites.json``. When ``plan.requires_approval`` is
    ``False`` (``never``, or ``once_per_site`` with all ``(site, provider)``
    pairs already approved), delegates immediately; otherwise records a
    :class:`PendingDelegationPrompt` retrievable via
    ``GET /v1/auth/delegations/pending`` and resolvable via
    ``POST /v1/auth/delegations/approve`` or
    ``POST /v1/auth/delegations/{pending_id}/decline``.
    """
    vault = _home_vault(app)
    sync_vault_settings(vault)
    carrier = get_relay_carrier(app)
    plan = await asyncio.to_thread(
        vault.plan,
        providers,
        sites,
        lease_until,
        until_recalled=until_recalled,
        carrier=carrier,
    )
    plan = apply_upkeep_overrides(vault, plan, upkeep_overrides)

    if plan.sites and all(not s.supported for s in plan.sites):
        first = plan.sites[0]
        raise VaultError(
            first.problem_code or "site_unsupported",
            first.problem or f"Site '{first.site_id}' cannot accept a token-vault delegation.",
        )
    if not plan.items:
        reasons = (
            "; ".join(f"{ex.provider}: {ex.reason or ex.reason_code}" for ex in plan.excluded)
            or "No requested providers can be delegated."
        )
        raise SwarmOff("vault", reasons)

    if not plan.requires_approval:
        delegations = await asyncio.to_thread(vault.delegate, plan, carrier)
        _wake_keeper(app)
        _emit_delegation_event(
            app,
            {
                "action": "created",
                "sites": list(sites),
                "delegation_ids": [d.id for d in delegations],
                "auto_approved": True,
            },
        )
        return DelegationLaunchResult(
            status="delegated",
            plan=plan,
            delegations=delegations,
        )

    request_id = f"pend-{secrets.token_hex(6)}"
    prompt = PendingDelegationPrompt(
        request_id=request_id,
        created_at=_format_utc_iso_now(),
        plan=plan,
        session_id=session_id,
        run_label=run_label or "",
    )
    waiter = asyncio.Event() if wait_timeout_s > 0 else None
    entry = _PendingDelegationEntry(
        prompt=prompt,
        providers=list(providers),
        sites=list(sites),
        lease_until=lease_until,
        until_recalled=until_recalled,
        upkeep_overrides=dict(upkeep_overrides) if upkeep_overrides else None,
        event=waiter,
    )
    lock, store = _pending_registry(app)
    with lock:
        store[request_id] = entry

    _emit_pending_event(
        app,
        "auth.delegation.pending",
        {"pending": prompt.model_dump(mode="json")},
        session_id=session_id,
    )

    if waiter is not None and wait_timeout_s > 0:
        try:
            await asyncio.wait_for(waiter.wait(), timeout=wait_timeout_s)
        except TimeoutError:
            return DelegationLaunchResult(status="pending", plan=plan, pending=prompt)
        if entry.decision == "approved":
            return DelegationLaunchResult(
                status="delegated",
                plan=entry.prompt.plan,
                delegations=list(entry.delegations),
                pending=prompt,
            )
        raise ConsentRequired(
            "vault",
            entry.error or "Credential sharing was declined.",
        )

    return DelegationLaunchResult(status="pending", plan=plan, pending=prompt)


def parse_duration_seconds(
    duration: str | None,
    default_seconds: int = 14400,
    *,
    until_recalled: bool = False,
) -> tuple[int | None, bool]:
    """Parse a human duration string such as ``'4h'`` or ``'1h30m'`` into seconds."""
    if until_recalled:
        return None, True
    if duration is None or not duration.strip():
        return max(60, int(default_seconds)), False
    cleaned = duration.strip().lower()
    if cleaned in {"until-recalled", "until_recalled", "forever", "none"}:
        return None, True
    if cleaned.isdigit():
        seconds = int(cleaned)
        if seconds < 60:
            raise ValueError("Duration must be at least 60 seconds")
        return seconds, False

    total = 0
    pos = 0
    for match in _DURATION_PART_RE.finditer(cleaned):
        if cleaned[pos : match.start()].strip():
            raise ValueError(f"Unrecognized duration format: {duration!r}")
        total += int(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()]
        pos = match.end()
    if pos == 0 or cleaned[pos:].strip():
        raise ValueError(f"Unrecognized duration format: {duration!r}")
    if total < 60:
        raise ValueError("Duration must be at least 60 seconds")
    return total, False


def apply_upkeep_overrides(
    vault: Vault,
    plan: DelegationPlan,
    overrides: dict[str, str] | None,
) -> DelegationPlan:
    """Apply validated per-provider upkeep overrides to ``plan``."""
    if not overrides:
        return plan

    canonical_overrides: dict[str, Upkeep | None] = {}
    for raw_provider, raw_upkeep in overrides.items():
        key = (
            "*" if raw_provider.strip() == "*" else vault.catalog.canonical_id(raw_provider.strip())
        )
        mode_key = str(raw_upkeep or "").strip().lower()
        if mode_key not in _UPKEEP_ALIASES:
            allowed = ", ".join(sorted(_UPKEEP_ALIASES))
            raise ValueError(
                f"Invalid upkeep override {raw_upkeep!r} for {raw_provider!r}; expected one of: {allowed}"
            )
        canonical_overrides[key] = _UPKEEP_ALIASES[mode_key]

    updated_items = []
    for item in plan.items:
        target = canonical_overrides.get(item.provider, canonical_overrides.get("*"))
        if target is None or target == item.upkeep:
            updated_items.append(item)
            continue

        spec = vault.catalog.get(item.provider)
        kind_spec = spec.kind_spec(item.kind) if spec is not None else None
        if target == Upkeep.ITSELF:
            if kind_spec is not None and kind_spec.refresh == "single_use":
                raise ValueError(
                    f"Provider '{item.provider}' uses single-use refresh tokens and cannot use "
                    "upkeep='itself'; keep it alive from home (upkeep='source') instead."
                )
            if kind_spec is None or kind_spec.refresh != "reusable":
                raise ValueError(
                    f"Provider '{item.provider}' ({item.kind}) cannot refresh itself on a site."
                )
        updated_items.append(item.model_copy(update={"upkeep": target}))

    return plan.model_copy(update={"items": updated_items})


def _item_reason(upkeep: Upkeep, swarm_reason: str) -> str:
    if swarm_reason:
        return swarm_reason
    if upkeep == Upkeep.SOURCE:
        return "Kept alive from this home vault while the lease is active."
    if upkeep == Upkeep.ITSELF:
        return "Site holds a refresh token and renews independently."
    return "Static copy valid until the lease ends or is taken back."


def _format_plan_response(plan: DelegationPlan) -> dict[str, Any]:
    raw = plan.model_dump(mode="json")
    lease_until = raw.get("lease_until")
    enriched_items: list[dict[str, Any]] = []
    for item, item_dict in zip(plan.items, raw.get("items", []), strict=True):
        swarm_reason = item.swarm.reason if item.swarm is not None else ""
        enriched = dict(item_dict)
        enriched["reason"] = _item_reason(item.upkeep, swarm_reason)
        enriched["lease_until"] = lease_until
        if item.upkeep == Upkeep.ITSELF:
            enriched["warning"] = ITSELF_UPKEEP_WARNING
        else:
            enriched["warning"] = None
        enriched_items.append(enriched)
    raw["items"] = enriched_items
    return raw


def _emit_delegation_event(app: FastAPI, payload: dict[str, Any]) -> None:
    bus = getattr(app.state, "bus", None)
    if bus is None:
        return
    try:
        bus.publish(
            Event(
                type="auth.delegation.updated",
                session_id=GLOBAL_EVENT_STREAM,
                payload=payload,
            )
        )
    except Exception:  # noqa: BLE001
        pass


def _wake_keeper(app: FastAPI) -> None:
    keeper = getattr(app.state, "vault_keeper", None)
    if keeper is None:
        return
    wake_fn = getattr(keeper, "wake", None)
    if callable(wake_fn):
        try:
            wake_fn()
        except Exception:  # noqa: BLE001
            pass


def _raise_vault_http_error(exc: Exception) -> NoReturn:
    if isinstance(exc, SecretVaultLockedError):
        raise HTTPException(status_code=423, detail=str(exc)) from exc
    if isinstance(exc, SecretStoreBlockedError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, CredentialMissing):
        raise HTTPException(
            status_code=404,
            detail=exc.to_payload().model_dump(mode="json"),
        ) from exc
    if isinstance(exc, (CredentialExpired, SignInRequired)):
        raise HTTPException(
            status_code=401,
            detail=exc.to_payload().model_dump(mode="json"),
        ) from exc
    if isinstance(exc, (SwarmOff, ConsentRequired)):
        raise HTTPException(
            status_code=403,
            detail=exc.to_payload().model_dump(mode="json"),
        ) from exc
    if isinstance(exc, VaultError):
        raise HTTPException(
            status_code=400,
            detail=exc.to_payload().model_dump(mode="json"),
        ) from exc
    if isinstance(exc, (ValueError, KeyError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=str(exc)) from exc


def register_auth_delegations_routes(app: FastAPI) -> None:
    """Register ``/v1/auth/delegations``, ``/v1/auth/credentials``, and provider swarm routes."""

    @app.get("/v1/auth/credentials")
    async def list_auth_credentials() -> dict[str, Any]:
        """List stored/external credentials with swarm + location metadata and provider catalog."""
        try:
            vault = _home_vault(app)
            settings = sync_vault_settings(vault)
            posture = vault.posture()
            creds = await asyncio.to_thread(vault.list, include_external=True)
            signed_in_ids = {
                vault.catalog.canonical_id(c.provider) for c in creds if c.rejected_at is None
            }
            catalog_rows: list[dict[str, Any]] = []
            for spec in vault.catalog.all_providers():
                signed_in = spec.id in signed_in_ids
                effective_swarm = vault.credential_swarm_info(spec.id, signed_in=True)
                catalog_rows.append(
                    {
                        "id": spec.id,
                        "title": spec.title,
                        "category": spec.category,
                        "signed_in": signed_in,
                        "default_swarm": spec.swarm,
                        "swarm": (
                            effective_swarm.model_dump(mode="json")
                            if signed_in and effective_swarm is not None
                            else None
                        ),
                        "catalog_swarm": (
                            effective_swarm.model_dump(mode="json")
                            if effective_swarm is not None
                            else None
                        ),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        return {
            "credentials": [c.model_dump(mode="json") for c in creds],
            "providers": catalog_rows,
            "posture": posture.model_dump(mode="json"),
            "ask_mode": settings.ask_mode,
            "site_ask_modes": dict(settings.site_ask_modes),
            "approved_sites": {
                sid: sorted(provs) for sid, provs in sorted(vault.approved_sites().items())
            },
            "policy": {
                "allow_remote_grant_forwarding": bool(
                    settings.policy.allow_remote_grant_forwarding
                ),
                "max_remote_grant_ttl_s": settings.policy.max_remote_grant_ttl_s,
                "policy_locked": bool(settings.policy_locked),
            },
        }

    async def _set_provider_swarm_impl(
        provider: str, body: _ProviderSwarmRequest
    ) -> dict[str, Any]:
        if body.swarm is None and body.enabled is None:
            raise HTTPException(
                status_code=400,
                detail="Specify either 'enabled' (bool) or 'swarm' ('on' | 'off' | 'auto').",
            )
        mode: Literal["on", "off", "auto"]
        if body.swarm is not None:
            mode = body.swarm
        else:
            mode = "on" if body.enabled else "off"

        try:
            vault = _home_vault(app)
            settings = sync_vault_settings(vault)
            spec = vault.catalog.require(provider)
            if spec.swarm == "never":
                raise HTTPException(
                    status_code=403,
                    detail={
                        "reason_code": spec.swarm_off_reason_code or "local_only",
                        "reason": spec.swarm_off_reason
                        or f"{spec.title} cannot be copied to remote machines.",
                    },
                )
            if mode == "on" and not settings.policy.allow_remote_grant_forwarding:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "reason_code": "policy_disabled",
                        "reason": "Organization policy disables sharing credentials with remote sites.",
                    },
                )
            # Check if the active credential's kind forbids swarm (e.g. external CLI).
            active_creds = [
                c
                for c in vault.list(provider=spec.id, include_external=True)
                if c.rejected_at is None
            ]
            if mode == "on" and active_creds:
                active_ks = spec.kind_spec(active_creds[0].kind)
                if active_ks is not None and active_ks.swarm_disallowed:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "reason_code": active_ks.swarm_off_reason_code or "custom",
                            "reason": active_ks.swarm_off_reason
                            or f"{spec.title} ({active_ks.kind}) cannot be used on other machines.",
                        },
                    )
            await asyncio.to_thread(persist_provider_swarm_setting, spec.id, mode, vault=vault)
            swarm_info = vault.credential_swarm_info(spec.id, signed_in=True)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        _emit_delegation_event(
            app,
            {"action": "swarm_updated", "provider": spec.id, "mode": mode},
        )
        return {
            "provider": spec.id,
            "mode": mode,
            "swarm": swarm_info.model_dump(mode="json") if swarm_info is not None else None,
        }

    @app.put("/v1/auth/providers/{provider}/swarm")
    async def put_provider_swarm(provider: str, body: _ProviderSwarmRequest) -> dict[str, Any]:
        """Toggle whether ``provider``'s credential may be copied to swarm sites."""
        return await _set_provider_swarm_impl(provider, body)

    @app.post("/v1/auth/credentials/{provider}/swarm")
    async def post_credential_swarm(provider: str, body: _ProviderSwarmRequest) -> dict[str, Any]:
        """Alias for ``PUT /v1/auth/providers/{provider}/swarm``."""
        return await _set_provider_swarm_impl(provider, body)

    async def _renew_provider_impl(provider: str) -> dict[str, Any]:
        try:
            vault = _home_vault(app)
            sync_vault_settings(vault)
            carrier = get_relay_carrier(app)
            if vault.identity.role == "home" and not os.environ.get("CLIO_VAULT_DIR", "").strip():
                vault.set_carrier(carrier)
            refreshed = await asyncio.to_thread(vault.renew, provider, carrier=carrier)
            affected = [
                d
                for d in vault.ledger.list(include_ended=False)
                if any(p.credential_id == refreshed.id for p in d.providers)
            ]
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        if refreshed.provider in {"github", "copilot"}:
            try:
                from clio_agent.runtime import github_cli_account  # noqa: PLC0415

                if github_cli_account.linked_account() is not None:
                    github_cli_account.sync_from_vault()
            except Exception:  # noqa: BLE001
                pass

        _emit_delegation_event(
            app,
            {"action": "credential_renewed", "provider": refreshed.provider},
        )
        return {
            "ok": True,
            "provider": refreshed.provider,
            "credential_id": refreshed.id,
            "expires_at": format_utc_iso(refreshed.expires_at),
            "delegations": [d.model_dump(mode="json") for d in affected],
        }

    @app.post("/v1/auth/providers/{provider}/renew")
    async def post_provider_renew(provider: str) -> dict[str, Any]:
        """Force immediate renewal for ``provider`` and push updates to active delegations."""
        return await _renew_provider_impl(provider)

    @app.post("/v1/auth/credentials/{provider}/renew")
    async def post_credential_renew(provider: str) -> dict[str, Any]:
        """Alias for ``POST /v1/auth/providers/{provider}/renew``."""
        return await _renew_provider_impl(provider)

    @app.get("/v1/auth/delegations")
    async def list_delegations(
        site: str | None = Query(default=None),
        provider: str | None = Query(default=None),
        include_recalled: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            vault = _home_vault(app)
            sync_vault_settings(vault)
            items = vault.delegations()
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        if not include_recalled:
            items = [d for d in items if d.state != "ended"]
        if site:
            items = [d for d in items if d.site_id == site]
        if provider:
            canon = vault.catalog.canonical_id(provider)
            items = [d for d in items if any(p.provider == canon for p in d.providers)]

        return {
            "delegations": [d.model_dump(mode="json") for d in items],
            "sites": list_configured_relay_sites(app),
        }

    @app.get("/v1/auth/delegations/pending")
    async def list_pending_delegations() -> dict[str, Any]:
        """Return launch delegation prompts currently awaiting the user's approval."""
        lock, store = _pending_registry(app)
        with lock:
            entries = [e for e in store.values() if e.decision == "pending"]
        return {
            "pending": [entry.prompt.model_dump(mode="json") for entry in entries],
        }

    @app.post("/v1/auth/delegations/approve")
    async def approve_pending_delegation(
        body: _ApproveDelegationRequest,
    ) -> dict[str, Any]:
        """Approve a pending launch delegation (or direct plan), persist preferences, and delegate."""
        req_id = (body.request_id or body.pending_id or "").strip()
        entry: _PendingDelegationEntry | None = None
        lock, store = _pending_registry(app)
        if req_id:
            with lock:
                entry = store.get(req_id)
            if entry is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Pending delegation '{req_id}' was not found or already resolved.",
                )

        try:
            vault = _home_vault(app)
            sync_vault_settings(vault)
            carrier = get_relay_carrier(app)

            if entry is not None:
                sites = list(entry.sites)
                providers = list(entry.providers)
                until_recalled = (
                    body.until_recalled if body.until_recalled is not None else entry.until_recalled
                )
                if body.duration is not None or body.duration_seconds is not None:
                    seconds, until_recalled = parse_duration_seconds(
                        body.duration,
                        body.duration_seconds or 14400,
                        until_recalled=until_recalled,
                    )
                    lease_until = (
                        None
                        if until_recalled or seconds is None
                        else datetime.now(UTC) + timedelta(seconds=seconds)
                    )
                else:
                    lease_until = None if until_recalled else entry.lease_until
                overrides = (
                    body.upkeep_overrides
                    if body.upkeep_overrides is not None
                    else entry.upkeep_overrides
                )
            else:
                if not body.site or not body.providers:
                    raise HTTPException(
                        status_code=400,
                        detail="Provide 'request_id' or both 'site' and 'providers'.",
                    )
                sites = [body.site]
                providers = list(body.providers)
                seconds, until_recalled = parse_duration_seconds(
                    body.duration,
                    body.duration_seconds or 14400,
                    until_recalled=bool(body.until_recalled),
                )
                lease_until = (
                    None
                    if until_recalled or seconds is None
                    else datetime.now(UTC) + timedelta(seconds=seconds)
                )
                overrides = body.upkeep_overrides

            plan = await asyncio.to_thread(
                vault.plan,
                providers,
                sites,
                lease_until,
                until_recalled=until_recalled,
                carrier=carrier,
            )
            plan = apply_upkeep_overrides(vault, plan, overrides)
            if plan.sites and all(not s.supported for s in plan.sites):
                problem = (
                    plan.sites[0].problem or f"Site '{sites[0]}' is not available for delegation."
                )
                raise HTTPException(status_code=503, detail=problem)
            if not plan.items:
                reasons = (
                    "; ".join(
                        f"{ex.provider}: {ex.reason or ex.reason_code}" for ex in plan.excluded
                    )
                    or "No requested providers are available to share."
                )
                raise HTTPException(status_code=409, detail=reasons)

            created = await asyncio.to_thread(vault.delegate, plan, carrier)

            approved_providers = [item.provider for item in plan.items]
            for sid in sites:
                effective_ask = body.ask_mode or vault.settings.ask_mode_for_site(sid)
                if body.remember_for_site or effective_ask == "once_per_site":
                    await asyncio.to_thread(vault.record_site_approval, sid, approved_providers)

            if body.ask_mode is not None:
                target_site = sites[0] if body.ask_scope == "site" and sites else None
                await asyncio.to_thread(
                    persist_vault_ask_mode,
                    body.ask_mode,
                    site_id=target_site,
                    vault=vault,
                )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        if entry is not None:
            with lock:
                entry.decision = "approved"
                entry.delegations = list(created)
                store.pop(req_id, None)
            if entry.event is not None:
                entry.event.set()

        _wake_keeper(app)
        _emit_delegation_event(
            app,
            {
                "action": "approved",
                "request_id": req_id or None,
                "sites": sites,
                "delegation_ids": [d.id for d in created],
            },
        )
        return {
            "request_id": req_id or None,
            "approved": True,
            "delegations": [d.model_dump(mode="json") for d in created],
            "plan": _format_plan_response(plan),
        }

    @app.post("/v1/auth/delegations/{pending_id}/decline")
    async def decline_pending_delegation(pending_id: str) -> dict[str, Any]:
        """Decline a pending launch delegation prompt."""
        lock, store = _pending_registry(app)
        with lock:
            entry = store.pop(pending_id, None)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail=f"Pending delegation '{pending_id}' was not found or already resolved.",
            )
        entry.decision = "declined"
        entry.error = "Credential sharing was declined by the user."
        if entry.event is not None:
            entry.event.set()

        _emit_delegation_event(
            app,
            {
                "action": "declined",
                "request_id": pending_id,
                "sites": list(entry.sites),
            },
        )
        return {"request_id": pending_id, "declined": True}

    @app.get("/v1/auth/delegations/sites")
    async def list_delegation_sites(
        probe: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            vault = _home_vault(app)
            delegations = vault.delegations()
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        active_counts: dict[str, int] = {}
        site_labels: dict[str, str] = {}
        for d in delegations:
            if d.site_id not in site_labels and d.site_label:
                site_labels[d.site_id] = d.site_label
            if d.state != "ended":
                active_counts[d.site_id] = active_counts.get(d.site_id, 0) + 1

        configured = list_configured_relay_sites(app)
        seen_ids = {s["id"] for s in configured}
        rows: list[dict[str, Any]] = []
        for entry in configured:
            sid = entry["id"]
            rows.append(
                {
                    "id": sid,
                    "label": entry.get("label") or site_labels.get(sid) or sid,
                    "host": entry.get("host") or "",
                    "active_delegations": active_counts.get(sid, 0),
                }
            )
        for sid, count in sorted(active_counts.items()):
            if sid not in seen_ids:
                rows.append(
                    {
                        "id": sid,
                        "label": site_labels.get(sid) or sid,
                        "host": "",
                        "active_delegations": count,
                    }
                )

        if probe:
            carrier = get_relay_carrier(app)
            for row in rows:
                sid = row["id"]
                try:
                    status = await asyncio.to_thread(carrier.where, sid)
                    row["status"] = status.model_dump(mode="json")
                    row["reachable"] = bool(
                        status.supported or status.problem_code != "unreachable"
                    )
                except Exception as exc:  # noqa: BLE001
                    row["reachable"] = False
                    row["error"] = str(exc)

        return {"sites": rows}

    @app.post("/v1/auth/delegations/plan")
    async def plan_delegation(body: _DelegationRequest) -> dict[str, Any]:
        try:
            seconds, until_recalled = parse_duration_seconds(
                body.duration,
                body.duration_seconds,
                until_recalled=body.until_recalled,
            )
            lease_until = (
                None
                if until_recalled or seconds is None
                else datetime.now(UTC) + timedelta(seconds=seconds)
            )
            vault = _home_vault(app)
            sync_vault_settings(vault)
            carrier = get_relay_carrier(app)
            plan = await asyncio.to_thread(
                vault.plan,
                body.providers,
                [body.site],
                lease_until,
                until_recalled=until_recalled,
                carrier=carrier,
            )
            plan = apply_upkeep_overrides(vault, plan, body.upkeep_overrides)
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)
        return _format_plan_response(plan)

    @app.post("/v1/auth/delegations")
    async def create_delegation(body: _DelegationRequest) -> dict[str, Any]:
        try:
            seconds, until_recalled = parse_duration_seconds(
                body.duration,
                body.duration_seconds,
                until_recalled=body.until_recalled,
            )
            lease_until = (
                None
                if until_recalled or seconds is None
                else datetime.now(UTC) + timedelta(seconds=seconds)
            )
            vault = _home_vault(app)
            sync_vault_settings(vault)
            carrier = get_relay_carrier(app)
            plan = await asyncio.to_thread(
                vault.plan,
                body.providers,
                [body.site],
                lease_until,
                until_recalled=until_recalled,
                carrier=carrier,
            )
            plan = apply_upkeep_overrides(vault, plan, body.upkeep_overrides)
            if plan.sites and all(not s.supported for s in plan.sites):
                problem = (
                    plan.sites[0].problem or f"Site '{body.site}' is not available for delegation."
                )
                raise HTTPException(status_code=503, detail=problem)
            if not plan.items:
                reasons = (
                    "; ".join(
                        f"{ex.provider}: {ex.reason or ex.reason_code}" for ex in plan.excluded
                    )
                    or "No requested providers are available to share."
                )
                raise HTTPException(status_code=409, detail=reasons)
            created = await asyncio.to_thread(vault.delegate, plan, carrier)
            if (
                body.remember_for_site
                or vault.settings.ask_mode_for_site(body.site) == "once_per_site"
            ):
                await asyncio.to_thread(
                    vault.record_site_approval,
                    body.site,
                    [item.provider for item in plan.items],
                )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        _wake_keeper(app)
        _emit_delegation_event(
            app,
            {
                "action": "created",
                "site": body.site,
                "delegation_ids": [d.id for d in created],
            },
        )
        return {
            "delegations": [d.model_dump(mode="json") for d in created],
            "applied": [
                {
                    "delegation_id": d.id,
                    "site_id": d.site_id,
                    "site_label": d.site_label,
                    "providers": [p.model_dump(mode="json") for p in d.providers],
                    "lease_until": d.lease_until,
                    "until_recalled": d.until_recalled,
                }
                for d in created
            ],
            "plan": _format_plan_response(plan),
        }

    async def _recall_impl(delegation_id: str) -> dict[str, Any]:
        try:
            vault = _home_vault(app)
            if vault.ledger.get(delegation_id) is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Delegation '{delegation_id}' not found.",
                )
            carrier = get_relay_carrier(app)
            result = await asyncio.to_thread(vault.recall, delegation_id, carrier)
            record = vault.ledger.get(delegation_id)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        pending_recall = not result.site_reached
        _wake_keeper(app)
        _emit_delegation_event(
            app,
            {
                "action": "recalled",
                "delegation_id": delegation_id,
                "site": result.site_id,
                "removed_on_site": result.site_reached,
                "pending_recall": pending_recall,
            },
        )
        return {
            "delegation": record.model_dump(mode="json") if record is not None else None,
            "recall": result.model_dump(mode="json"),
            "removed_on_site": result.site_reached,
            "pending_recall": pending_recall,
        }

    @app.delete("/v1/auth/approved-sites/{site_id:path}")
    async def revoke_site_approval(site_id: str) -> dict[str, Any]:
        """Undo "Don't ask again" for a site: its next run asks before it gets sign-ins."""
        try:
            vault = _home_vault(app)
            settings = sync_vault_settings(vault)
            if site_id not in vault.approved_sites() and site_id not in settings.site_ask_modes:
                raise HTTPException(
                    status_code=404,
                    detail=f"No approval is saved for site '{site_id}'.",
                )
            await asyncio.to_thread(vault.revoke_site_approval, site_id)
            await asyncio.to_thread(persist_vault_ask_mode, None, site_id=site_id, vault=vault)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        _emit_delegation_event(app, {"action": "approval_revoked", "site": site_id})
        return {"site": site_id, "approved": False}

    @app.delete("/v1/auth/delegations/{delegation_id}")
    async def delete_delegation(delegation_id: str) -> dict[str, Any]:
        return await _recall_impl(delegation_id)

    @app.post("/v1/auth/delegations/{delegation_id}/recall")
    async def recall_delegation_route(delegation_id: str) -> dict[str, Any]:
        return await _recall_impl(delegation_id)

    @app.post("/v1/auth/delegations/keeper/tick")
    async def tick_vault_keeper() -> dict[str, Any]:
        try:
            keeper = getattr(app.state, "vault_keeper", None)
            if keeper is None:
                keeper = Keeper(_home_vault(app), carrier=get_relay_carrier(app))
            report = await asyncio.to_thread(keeper.run_once)
        except Exception as exc:  # noqa: BLE001
            _raise_vault_http_error(exc)

        if any(
            report.get(k)
            for k in (
                "refreshed_delegations",
                "retried_recalls",
                "ended_expired",
                "needs_attention",
            )
        ):
            _emit_delegation_event(app, {"action": "keeper_tick", "report": report})
        return {"report": report}


__all__ = [
    "DelegationLaunchResult",
    "ITSELF_UPKEEP_WARNING",
    "apply_upkeep_overrides",
    "parse_duration_seconds",
    "register_auth_delegations_routes",
    "request_or_auto_delegate",
]
