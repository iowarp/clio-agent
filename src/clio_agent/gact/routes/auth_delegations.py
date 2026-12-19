"""Token-vault credential delegation endpoints (``/v1/auth/delegations``).

Exposes site discovery, delegation planning, creation, recall, and background
keeper ticking over :class:`clio_agent.vault.Vault` and
:class:`clio_agent.gact.relay_carrier.RelayCarrier`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

from clio_schemas.vault import (
    ConsentRequired,
    CredentialExpired,
    CredentialMissing,
    DelegationPlan,
    SignInRequired,
    SwarmOff,
    Upkeep,
    VaultError,
)
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.relay_carrier import get_relay_carrier, list_configured_relay_sites
from clio_agent.vault import (
    Keeper,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    Vault,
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
    """Register ``/v1/auth/delegations`` routes on ``app``."""

    @app.get("/v1/auth/delegations")
    async def list_delegations(
        site: str | None = Query(default=None),
        provider: str | None = Query(default=None),
        include_recalled: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            vault = get_vault()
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

    @app.get("/v1/auth/delegations/sites")
    async def list_delegation_sites(
        probe: bool = Query(default=False),
    ) -> dict[str, Any]:
        try:
            vault = get_vault()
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
            vault = get_vault()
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
            vault = get_vault()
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
            vault = get_vault()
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
                keeper = Keeper(get_vault(), carrier=get_relay_carrier(app))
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
    "ITSELF_UPKEEP_WARNING",
    "apply_upkeep_overrides",
    "parse_duration_seconds",
    "register_auth_delegations_routes",
]
