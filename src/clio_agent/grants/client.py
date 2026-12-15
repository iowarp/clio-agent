"""``CredentialClient`` — single agent-side handle for acquiring short-lived credentials.

An agent holds a signed :class:`Grant`, its holder Ed25519 private key, its
assigned ``holder_slot`` inside ``grant.blocks[-1].holder_slots``, and an
:class:`IssuerProtocol` transport (``LocalIssuer`` in-process or a remote broker
client over Unix socket). It never holds a root secret or refresh token.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass

from clio_schemas.grants import (
    AcquireCredentialRequest,
    AcquireCredentialResponse,
    Grant,
    GrantBudget,
    GrantLifetime,
    GrantPermission,
    SlotRange,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from clio_agent.grants.errors import GrantError
from clio_agent.grants.local_issuer import IssuerProtocol
from clio_agent.grants.token import attenuate_grant, parse_utc_iso, sign_pop, split_grant_slots

__all__ = ["CredentialClient"]

_DEFAULT_CACHE_MARGIN_S = 15.0


@dataclass(frozen=True)
class _CachedLease:
    response: AcquireCredentialResponse
    expires_at_s: float


class CredentialClient:
    """Agent-side client for PoP-authenticated short-lived credential acquisition."""

    def __init__(
        self,
        *,
        grant: Grant,
        holder_private_key: Ed25519PrivateKey,
        issuer: IssuerProtocol,
        holder_slot: int | None = None,
    ) -> None:
        if not grant.blocks:
            raise GrantError("grant_malformed", "CredentialClient requires a non-empty Grant.")
        tail = grant.blocks[-1]
        slot = tail.holder_slots.start if holder_slot is None else holder_slot
        if not (tail.holder_slots.start <= slot < tail.holder_slots.end):
            raise GrantError(
                "grant_slot_violation",
                (
                    f"holder_slot {slot} is outside grant range "
                    f"[{tail.holder_slots.start}, {tail.holder_slots.end})."
                ),
            )
        self._grant = grant
        self._private_key = holder_private_key
        self._issuer = issuer
        self._holder_slot = slot
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str, tuple[str, ...], str], _CachedLease] = {}
        self._revoked = False

    @property
    def grant(self) -> Grant:
        return self._grant

    @property
    def grant_id(self) -> str:
        return self._grant.grant_id

    @property
    def holder_slot(self) -> int:
        return self._holder_slot

    def acquire(
        self,
        resource: str,
        actions: Sequence[str] | str = ("read",),
        *,
        provider_id: str | None = None,
        min_ttl_s: int = 0,
        resource_server: str | None = None,
        bypass_cache: bool = False,
    ) -> AcquireCredentialResponse:
        """Acquire a short-lived credential for ``(resource, actions)``."""
        now = time.time()
        action_list = [actions] if isinstance(actions, str) else list(actions)
        if not action_list:
            raise GrantError("grant_malformed", "acquire requires at least one action.")
        norm_provider = provider_id.strip().lower() if provider_id else ""
        cache_key = (
            norm_provider,
            resource,
            tuple(sorted(action_list)),
            resource_server or "",
        )
        margin = max(float(min_ttl_s), _DEFAULT_CACHE_MARGIN_S)

        with self._lock:
            if self._revoked:
                raise GrantError(
                    "grant_revoked",
                    f"Grant {self._grant.grant_id} has been revoked.",
                    detail={"grant_id": self._grant.grant_id},
                )
            if not bypass_cache:
                cached = self._cache.get(cache_key)
                if cached is not None and cached.expires_at_s - now >= margin:
                    return cached.response

        proof = sign_pop(
            self._grant,
            self._private_key,
            resource=resource,
            actions=action_list,
            now=now,
        )
        req = AcquireCredentialRequest(
            grant=self._grant,
            proof=proof,
            resource=resource,
            actions=action_list,
            min_ttl_s=min_ttl_s,
            provider_id=norm_provider or None,
            resource_server=resource_server,
        )
        try:
            resp = self._issuer.acquire_credential(req)
        except GrantError as exc:
            if exc.code in {"grant_revoked", "grant_epoch_superseded"}:
                self.mark_revoked()
            raise

        exp_s = parse_utc_iso(resp.expires_at, field_name="response.expires_at")
        with self._lock:
            if self._revoked:
                raise GrantError(
                    "grant_revoked",
                    f"Grant {self._grant.grant_id} was revoked during acquisition.",
                    detail={"grant_id": self._grant.grant_id},
                )
            self._cache[cache_key] = _CachedLease(response=resp, expires_at_s=exp_s)
        return resp

    def delegate(
        self,
        *,
        next_public_key_b64: str,
        holder_slots: SlotRange,
        permissions: Sequence[GrantPermission] | None = None,
        budget: GrantBudget | None = None,
        lifetime: GrantLifetime | None = None,
        epoch: int | None = None,
        max_delegation_depth: int | None = None,
    ) -> Grant:
        """Offline attenuate this holder's grant for a child agent (zero network calls)."""
        return attenuate_grant(
            self._grant,
            self._private_key,
            next_public_key_b64=next_public_key_b64,
            holder_slots=holder_slots,
            permissions=permissions,
            budget=budget,
            lifetime=lifetime,
            epoch=epoch,
            max_delegation_depth=max_delegation_depth,
        )

    def split(
        self,
        children: Sequence[tuple[str, SlotRange]],
        *,
        permissions: Sequence[GrantPermission] | None = None,
        budget_per_child: GrantBudget | None = None,
        lifetime: GrantLifetime | None = None,
        epoch: int | None = None,
        max_delegation_depth: int | None = None,
    ) -> list[Grant]:
        """Offline split this holder's slot range across pairwise-disjoint children."""
        return split_grant_slots(
            self._grant,
            self._private_key,
            children,
            permissions=permissions,
            budget_per_child=budget_per_child,
            lifetime=lifetime,
            epoch=epoch,
            max_delegation_depth=max_delegation_depth,
        )

    def mark_revoked(self) -> None:
        """Immediately mark this client's grant revoked and scrub cached leases."""
        with self._lock:
            self._revoked = True
            self._cache.clear()

    def invalidate_cache(self) -> None:
        """Scrub all cached short-lived leases from memory."""
        with self._lock:
            self._cache.clear()
