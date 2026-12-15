"""Deterministic Issuer placement planner (§8.3).

Evaluates requested providers, holder count, target locality, available Issuer
placements, and ``SecretStoragePolicy`` at plan time — before a remote job is
submitted — and fails closed with a typed :class:`GrantError` if no single
placement satisfies all constraints.

Ladder order:
- Local run (``is_local=True``): ``in_process_local``
- Remote run (``is_local=False``): ``laptop_relay`` -> ``org_hub`` (slot only)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from clio_schemas.grants import IssuerLocation, ProviderAuthSpec, SlotRange
from clio_schemas.secret_storage import SecretStoragePolicy

from clio_agent.grants.errors import GrantError
from clio_agent.grants.provider_catalog import ProviderCatalog, default_provider_catalog

__all__ = [
    "PlacementDecision",
    "PlacementRequest",
    "plan_issuer_placement",
]

_LOCAL_LADDER: tuple[IssuerLocation, ...] = ("in_process_local",)
_REMOTE_LADDER: tuple[IssuerLocation, ...] = ("laptop_relay", "org_hub")


@dataclass(frozen=True)
class PlacementRequest:
    """Inputs evaluated by :func:`plan_issuer_placement`."""

    providers: tuple[str, ...]
    is_local: bool = True
    num_holders: int = 1
    calendar_ttl_s: int = 3600
    active_compute_cap_s: int | None = None
    available_locations: tuple[IssuerLocation, ...] | None = None
    policy: SecretStoragePolicy | None = None
    target_site: str | None = None


@dataclass(frozen=True)
class PlacementDecision:
    """Deterministic placement chosen at plan time."""

    issuer_location: IssuerLocation
    provider_specs: tuple[ProviderAuthSpec, ...]
    holder_slots: SlotRange
    calendar_ttl_s: int
    active_compute_cap_s: int | None
    target_site: str | None


def plan_issuer_placement(
    request: PlacementRequest,
    *,
    catalog: ProviderCatalog | None = None,
) -> PlacementDecision:
    """Choose an Issuer placement or fail closed with a typed :class:`GrantError`.

    Zero per-provider ``if/else``: all provider rules come from ``catalog``.
    """
    if request.num_holders < 1:
        raise GrantError(
            "grant_slot_violation",
            f"num_holders must be >= 1, got {request.num_holders}.",
        )
    if request.calendar_ttl_s < 1:
        raise GrantError(
            "grant_malformed",
            f"calendar_ttl_s must be >= 1, got {request.calendar_ttl_s}.",
        )
    if not request.providers:
        raise GrantError("grant_malformed", "At least one provider is required for placement.")

    cat = catalog or default_provider_catalog()
    policy = request.policy

    # 1. Policy forwarding gate for remote placements.
    if not request.is_local and policy is not None:
        if not policy.allow_remote_grant_forwarding:
            raise GrantError(
                "issuer_policy_denied",
                "Remote credential grant forwarding is disabled by SecretStoragePolicy.",
                detail={"policy_key": "secrets.allow_remote_grant_forwarding"},
            )
        if (
            policy.max_remote_grant_ttl_s is not None
            and request.calendar_ttl_s > policy.max_remote_grant_ttl_s
        ):
            raise GrantError(
                "issuer_policy_denied",
                (
                    f"Requested remote grant TTL ({request.calendar_ttl_s}s) exceeds "
                    f"policy max_remote_grant_ttl_s ({policy.max_remote_grant_ttl_s}s)."
                ),
                detail={"policy_key": "secrets.max_remote_grant_ttl_s"},
            )

    # 2. Resolve every provider spec from catalog data and enforce static rules.
    unique_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in request.providers:
        norm = raw_id.strip().lower()
        if norm and norm not in seen:
            seen.add(norm)
            unique_ids.append(norm)

    specs: list[ProviderAuthSpec] = []
    for pid in unique_ids:
        spec = cat.get(pid)
        if not spec.allowed_issuer_locations:
            reason = spec.disallow_reason or f"Provider '{spec.provider_id}' is disallowed."
            raise GrantError(
                "provider_disallowed",
                reason,
                detail={"provider_id": spec.provider_id},
            )
        if spec.max_holders is not None and request.num_holders > spec.max_holders:
            raise GrantError(
                "provider_holder_limit_exceeded",
                (
                    f"Provider '{spec.provider_id}' ({spec.mode}) permits at most "
                    f"{spec.max_holders} concurrent holder(s); requested {request.num_holders}."
                ),
                detail={
                    "provider_id": spec.provider_id,
                    "max_holders": str(spec.max_holders),
                    "requested_holders": str(request.num_holders),
                },
            )
        specs.append(spec)

    # 3. Compute candidate ladder intersected with availability, policy, and provider specs.
    ladder: Sequence[IssuerLocation] = _LOCAL_LADDER if request.is_local else _REMOTE_LADDER
    available: set[IssuerLocation] = (
        set(request.available_locations)
        if request.available_locations is not None
        else ({"in_process_local"} if request.is_local else {"laptop_relay"})
    )
    policy_allowed: set[IssuerLocation] = (
        set(policy.allowed_issuer_locations)
        if policy is not None
        else {"in_process_local", "laptop_relay", "org_hub"}
    )

    surviving: list[IssuerLocation] = []
    rejected_reasons: list[str] = []
    for candidate in ladder:
        if candidate not in available:
            rejected_reasons.append(f"{candidate}: not available")
            continue
        if candidate not in policy_allowed:
            rejected_reasons.append(f"{candidate}: blocked by policy")
            continue
        disallowing = [
            spec.provider_id for spec in specs if candidate not in spec.allowed_issuer_locations
        ]
        if disallowing:
            rejected_reasons.append(
                f"{candidate}: not allowed by {', '.join(disallowing)}",
            )
            continue
        surviving.append(candidate)

    if not surviving:
        policy_blocked = any("blocked by policy" in r for r in rejected_reasons) and not any(
            "not allowed by" in r for r in rejected_reasons
        )
        raise GrantError(
            "issuer_policy_denied" if policy_blocked else "issuer_placement_unavailable",
            (
                "No Issuer placement satisfies all requested providers and policy "
                f"({'; '.join(rejected_reasons) or 'empty ladder'})."
            ),
            detail={
                "providers": ",".join(unique_ids),
                "is_local": str(request.is_local).lower(),
            },
        )

    chosen = surviving[0]
    return PlacementDecision(
        issuer_location=chosen,
        provider_specs=tuple(specs),
        holder_slots=SlotRange(start=0, end=request.num_holders),
        calendar_ttl_s=request.calendar_ttl_s,
        active_compute_cap_s=request.active_compute_cap_s,
        target_site=request.target_site,
    )
