"""Local Grant Issuer backed by :class:`clio_agent.secrets.SecretStore`.

Implements the three canonical Issuer RPC methods (``issue``,
``acquire_credential``, ``revoke``), non-secret grant tracking, revocation
push subscriptions, replay-resistant PoP verification, budget/epoch checks,
``mint_coalescing``, and an implicit ``[0, 1)`` local grant path for single
in-process CLIO runs.

Zero imports from ``gact``, ``providers``, ``tools``, or ``arc``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from clio_schemas.grants import (
    AcquireCredentialRequest,
    AcquireCredentialResponse,
    CredentialMaterialType,
    Grant,
    GrantBudget,
    GrantLifetime,
    GrantPermission,
    GrantRevokedPush,
    GrantStatus,
    GrantSummary,
    IssueGrantRequest,
    IssueGrantResponse,
    IssuerLocation,
    ProviderAuthSpec,
    RevokeGrantRequest,
    RevokeGrantResponse,
    SlotRange,
)
from clio_schemas.secret_storage import SecretStoragePolicy

from clio_agent.grants.errors import GrantError
from clio_agent.grants.gateway_proxy import WorkstationGatewayProxy
from clio_agent.grants.planner import PlacementRequest, plan_issuer_placement
from clio_agent.grants.provider_catalog import ProviderCatalog, default_provider_catalog
from clio_agent.grants.token import (
    KeyPair,
    format_utc_iso,
    generate_keypair,
    issue_root_grant,
    parse_utc_iso,
    private_key_from_b64,
    sign_pop,
    verify_grant,
)
from clio_agent.secrets import (
    EntryMetadata,
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultLockedError,
    ensure_private_dir,
    get_secret_store,
    read_private_text,
    write_private_text,
)

logger = logging.getLogger(__name__)

__all__ = [
    "IssuerProtocol",
    "LocalIssuer",
    "MaterialResolution",
    "MaterialResolveContext",
    "MaterialResolver",
    "RevocationListener",
    "get_local_issuer",
    "reload_local_issuer_policy",
    "reset_local_issuer",
]

_ROOT_KEY_SECRET_KEY = "grants/issuer_root_key"
_STATE_FILENAME = "grants_state.json"
_MAX_NONCE_CACHE = 4096
_DEFAULT_COALESCE_MARGIN_S = 15.0


class IssuerProtocol(Protocol):
    """Canonical three-method Grant Issuer interface."""

    def issue(self, request: IssueGrantRequest) -> IssueGrantResponse: ...

    def acquire_credential(
        self,
        request: AcquireCredentialRequest,
    ) -> AcquireCredentialResponse: ...

    def revoke(self, request: RevokeGrantRequest) -> RevokeGrantResponse: ...


@dataclass(frozen=True)
class MaterialResolveContext:
    """Inputs passed to a registered provider material resolver."""

    store: SecretStore
    spec: ProviderAuthSpec
    provider_id: str
    resource: str
    actions: tuple[str, ...]
    issuer_location: IssuerLocation
    min_ttl_s: int = 0
    resource_server: str | None = None
    secret_key: str | None = None
    metadata: EntryMetadata | None = None


@dataclass(frozen=True)
class MaterialResolution:
    """Short-lived credential material returned by a resolver."""

    credential: str
    credential_type: CredentialMaterialType
    expires_at_s: float
    endpoint: str = ""
    headers: dict[str, str] = field(default_factory=dict)


MaterialResolver = Callable[[MaterialResolveContext], MaterialResolution | None]
RevocationListener = Callable[[GrantRevokedPush], None]


@dataclass
class _GrantRecord:
    summary: GrantSummary
    requests_used: int = 0
    active_compute_used_s: float = 0.0
    revoked_at: str | None = None
    revocation_reason: str = ""


@dataclass(frozen=True)
class _CoalescedMint:
    credential: str
    credential_type: CredentialMaterialType
    expires_at_s: float
    endpoint: str
    headers: dict[str, str]


@dataclass
class _ImplicitLocalHolder:
    grant: Grant
    keypair: KeyPair
    expires_at_s: float


class LocalIssuer:
    """In-process and laptop-relay Grant Issuer over a :class:`SecretStore`."""

    def __init__(
        self,
        store: SecretStore,
        *,
        catalog: ProviderCatalog | None = None,
        issuer_id: str | None = None,
        state_dir: Path | None = None,
        persist_root_key: bool = True,
        policy_resolver: Callable[[], SecretStoragePolicy] | None = None,
    ) -> None:
        self._store = store
        self._catalog = catalog or default_provider_catalog()
        self._issuer_id = issuer_id or f"issuer:{store.home_scope.home_scope}"
        self._state_dir = state_dir or (store.secret_dir / "grants")
        self._policy_resolver = policy_resolver or (lambda: self._store.policy)
        self._lock = threading.RLock()
        self._records: dict[str, _GrantRecord] = {}
        self._revoked_ids: set[str] = set()
        self._epoch: int = 0
        self._seen_nonces: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._mint_cache: dict[tuple[str, str, str, tuple[str, ...], str], _CoalescedMint] = {}
        self._mint_locks: dict[tuple[str, str, str, tuple[str, ...], str], threading.Lock] = {}
        self._resolvers: dict[str, MaterialResolver] = {}
        self._fallback_resolver: MaterialResolver | None = None
        self._revocation_listeners: list[RevocationListener] = []
        self._implicit_holders: dict[str, _ImplicitLocalHolder] = {}
        self._gateway_proxy = WorkstationGatewayProxy()
        self._keypair: KeyPair = self._load_or_create_root_key(persist=persist_root_key)
        self._load_state()

    @property
    def store(self) -> SecretStore:
        return self._store

    @property
    def catalog(self) -> ProviderCatalog:
        return self._catalog

    @property
    def gateway_proxy(self) -> WorkstationGatewayProxy:
        return self._gateway_proxy

    @property
    def issuer_id(self) -> str:
        return self._issuer_id

    @property
    def root_public_key_b64(self) -> str:
        return self._keypair.public_key_b64

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def is_grant_revoked(self, grant_id: str) -> bool:
        with self._lock:
            return grant_id in self._revoked_ids

    def register_material_resolver(self, provider_id: str, resolver: MaterialResolver) -> None:
        """Register an optional thin callback to mint/refresh short-lived material."""
        with self._lock:
            self._resolvers[provider_id.strip().lower()] = resolver

    def register_fallback_material_resolver(self, resolver: MaterialResolver | None) -> None:
        """Register an optional fallback resolver invoked only when SecretStore has no entry."""
        with self._lock:
            self._fallback_resolver = resolver

    def unregister_material_resolver(self, provider_id: str) -> None:
        with self._lock:
            self._resolvers.pop(provider_id.strip().lower(), None)

    def subscribe_revocations(self, listener: RevocationListener) -> Callable[[], None]:
        """Subscribe to real-time :class:`GrantRevokedPush` events."""
        with self._lock:
            self._revocation_listeners.append(listener)

        def _unsubscribe() -> None:
            with self._lock:
                try:
                    self._revocation_listeners.remove(listener)
                except ValueError:
                    pass

        return _unsubscribe

    def issue(
        self,
        request: IssueGrantRequest,
        *,
        explicit_providers: tuple[str, ...] | None = None,
    ) -> IssueGrantResponse:
        """Validate placement/policy and issue a signed root :class:`Grant`."""
        now = time.time()
        policy = self._policy_resolver()
        if not request.permissions:
            raise GrantError(
                "grant_malformed",
                "IssueGrantRequest requires at least one permission.",
            )

        cal_exp_s = parse_utc_iso(
            request.lifetime.calendar_expires_at,
            field_name="lifetime.calendar_expires_at",
        )
        remaining_ttl_s = int(cal_exp_s - now)
        if remaining_ttl_s < 1:
            raise GrantError(
                "grant_expired",
                f"Requested calendar_expires_at ({request.lifetime.calendar_expires_at}) is in the past.",
            )

        if explicit_providers:
            providers = tuple(
                dict.fromkeys(p.strip().lower() for p in explicit_providers if p.strip())
            )
        else:
            providers = tuple(
                dict.fromkeys(
                    self._catalog.resolve_for_resource(p.resource).provider_id
                    for p in request.permissions
                )
            )

        is_local = request.target_site.strip().lower() == "local"
        available: tuple[IssuerLocation, ...] = (
            ("in_process_local",) if is_local else ("laptop_relay",)
        )
        decision = plan_issuer_placement(
            PlacementRequest(
                providers=providers,
                is_local=is_local,
                num_holders=request.holder_slots.width,
                calendar_ttl_s=remaining_ttl_s,
                active_compute_cap_s=request.lifetime.active_compute_cap_s,
                available_locations=available,
                policy=policy,
                target_site=request.target_site,
            ),
            catalog=self._catalog,
        )

        with self._lock:
            effective_epoch = max(self._epoch, request.epoch)
            grant = issue_root_grant(
                issuer_private_key=self._keypair.private_key,
                issuer_id=self._issuer_id,
                accountable=request.accountable,
                leaf_public_key_b64=request.leaf_public_key_b64,
                permissions=request.permissions,
                holder_slots=request.holder_slots,
                budget=request.budget,
                lifetime=request.lifetime,
                max_delegation_depth=request.max_delegation_depth,
                epoch=effective_epoch,
                grant_id=request.grant_id,
                approved_by=request.approved_by,
                target_site=request.target_site,
                now=now,
            )
            summary = GrantSummary(
                grant_id=grant.grant_id,
                status="active",
                accountable=grant.accountable,
                approved_by=grant.approved_by,
                issuer_location=decision.issuer_location,
                target_site=grant.target_site,
                providers=list(providers),
                permissions=list(request.permissions),
                holder_slots=request.holder_slots,
                budget=request.budget,
                lifetime=request.lifetime,
                epoch=effective_epoch,
                max_delegation_depth=request.max_delegation_depth,
                issued_at=grant.issued_at,
                requests_used=0,
            )
            self._records[grant.grant_id] = _GrantRecord(summary=summary)
            self._save_state()

        return IssueGrantResponse(
            grant=grant,
            issuer_location=decision.issuer_location,
            summary=summary,
        )

    def acquire_credential(
        self,
        request: AcquireCredentialRequest,
    ) -> AcquireCredentialResponse:
        """Verify Grant chain + PoP + revocation/epoch/budget and return short-lived material."""
        return self._acquire_internal(request, secret_key=None)

    def _acquire_internal(
        self,
        request: AcquireCredentialRequest,
        *,
        secret_key: str | None,
        allow_fallback: bool = True,
    ) -> AcquireCredentialResponse:
        now = time.time()
        policy = self._policy_resolver()
        grant = request.grant
        spec = self._catalog.resolve_for_resource(
            request.resource,
            provider_id=request.provider_id,
        )
        provider_id = spec.provider_id

        with self._lock:
            record = self._records.get(grant.grant_id)
            issuer_location: IssuerLocation = (
                record.summary.issuer_location
                if record is not None
                else ("in_process_local" if grant.target_site == "local" else "laptop_relay")
            )

        # Remote forwarding policy is re-checked on every acquire (live policy locks take effect).
        if issuer_location != "in_process_local":
            if not policy.allow_remote_grant_forwarding:
                raise GrantError(
                    "issuer_policy_denied",
                    "Remote credential grant forwarding is disabled by SecretStoragePolicy.",
                    detail={"policy_key": "secrets.allow_remote_grant_forwarding"},
                )
            if issuer_location not in policy.allowed_issuer_locations:
                raise GrantError(
                    "issuer_policy_denied",
                    f"Issuer location '{issuer_location}' is blocked by SecretStoragePolicy.",
                    detail={"issuer_location": issuer_location},
                )

        with self._lock:
            if grant.grant_id in self._revoked_ids:
                raise GrantError(
                    "grant_revoked",
                    f"Grant {grant.grant_id} has been revoked.",
                    detail={"grant_id": grant.grant_id},
                )
            min_epoch = self._epoch
            record = self._records.get(grant.grant_id)
            active_used_s = record.active_compute_used_s if record is not None else 0.0

        verified = verify_grant(
            grant,
            root_public_key=self._keypair.public_key,
            now=now,
            min_epoch=min_epoch,
            proof=request.proof,
            required_resource=request.resource,
            required_actions=request.actions,
            active_compute_used_s=active_used_s,
        )

        # Verify nonce uniqueness and budget caps atomically.
        with self._lock:
            if grant.grant_id in self._revoked_ids:
                raise GrantError(
                    "grant_revoked",
                    f"Grant {grant.grant_id} has been revoked.",
                    detail={"grant_id": grant.grant_id},
                )
            nonce_key = (grant.grant_id, request.proof.nonce)
            if nonce_key in self._seen_nonces:
                raise GrantError(
                    "grant_invalid_signature",
                    "Proof-of-possession nonce replay detected.",
                    detail={"grant_id": grant.grant_id},
                )
            self._seen_nonces[nonce_key] = now
            while len(self._seen_nonces) > _MAX_NONCE_CACHE:
                self._seen_nonces.popitem(last=False)

            record = self._records.get(grant.grant_id)
            if record is not None:
                max_requests = verified.effective_budget.max_requests
                if max_requests is not None and record.requests_used >= max_requests:
                    raise GrantError(
                        "grant_budget_exhausted",
                        f"Grant {grant.grant_id} reached max_requests ({max_requests}).",
                        detail={"grant_id": grant.grant_id, "max_requests": str(max_requests)},
                    )

        actions_key = tuple(sorted(request.actions))
        cache_key = (
            grant.grant_id,
            provider_id,
            request.resource,
            actions_key,
            request.resource_server or "",
        )
        use_coalescing = (
            spec.mint_coalescing == "per_grant_scope"
            and secret_key is None
            and issuer_location != "in_process_local"
        )
        coalesce_lock = self._get_mint_lock(cache_key) if use_coalescing else None

        if coalesce_lock is not None:
            with coalesce_lock:
                cached = self._lookup_coalesced(cache_key, now=now, min_ttl_s=request.min_ttl_s)
                if cached is not None:
                    self._record_request(grant.grant_id, now=now)
                    exp_s = min(cached.expires_at_s, verified.calendar_expires_at_s)
                    return AcquireCredentialResponse(
                        provider_id=provider_id,
                        mode=spec.mode,
                        endpoint=cached.endpoint,
                        credential=cached.credential,
                        credential_type=cached.credential_type,
                        expires_at=format_utc_iso(exp_s),
                        grant_id=grant.grant_id,
                        epoch=verified.epoch,
                        headers=dict(cached.headers),
                    )
                resolved = self._resolve_material(
                    spec=spec,
                    request=request,
                    issuer_location=issuer_location,
                    grant_expires_at_s=verified.calendar_expires_at_s,
                    secret_key=secret_key,
                    now=now,
                    allow_fallback=allow_fallback,
                )
                with self._lock:
                    self._mint_cache[cache_key] = _CoalescedMint(
                        credential=resolved.credential,
                        credential_type=resolved.credential_type,
                        expires_at_s=resolved.expires_at_s,
                        endpoint=resolved.endpoint,
                        headers=dict(resolved.headers),
                    )
                self._record_request(grant.grant_id, now=now)
                return AcquireCredentialResponse(
                    provider_id=provider_id,
                    mode=spec.mode,
                    endpoint=resolved.endpoint,
                    credential=resolved.credential,
                    credential_type=resolved.credential_type,
                    expires_at=format_utc_iso(resolved.expires_at_s),
                    grant_id=grant.grant_id,
                    epoch=verified.epoch,
                    headers=dict(resolved.headers),
                )

        resolved = self._resolve_material(
            spec=spec,
            request=request,
            issuer_location=issuer_location,
            grant_expires_at_s=verified.calendar_expires_at_s,
            secret_key=secret_key,
            now=now,
            allow_fallback=allow_fallback,
        )
        self._record_request(grant.grant_id, now=now)
        return AcquireCredentialResponse(
            provider_id=provider_id,
            mode=spec.mode,
            endpoint=resolved.endpoint,
            credential=resolved.credential,
            credential_type=resolved.credential_type,
            expires_at=format_utc_iso(resolved.expires_at_s),
            grant_id=grant.grant_id,
            epoch=verified.epoch,
            headers=dict(resolved.headers),
        )

    def revoke(self, request: RevokeGrantRequest) -> RevokeGrantResponse:
        """Revoke a grant by ID, purge coalesced mints, and notify push listeners."""
        now_iso = format_utc_iso()
        revoked_now = False
        target_site = ""
        with self._lock:
            if request.grant_id not in self._revoked_ids:
                self._revoked_ids.add(request.grant_id)
                revoked_now = True
            record = self._records.get(request.grant_id)
            if record is not None:
                target_site = record.summary.target_site
                record.revoked_at = now_iso
                record.revocation_reason = request.reason
                record.summary = record.summary.model_copy(
                    update={
                        "status": "revoked",
                        "revoked_at": now_iso,
                        "revocation_reason": request.reason,
                    }
                )
            self._purge_mint_cache_for_grant(request.grant_id)
            self._invalidate_implicit_for_grant(request.grant_id)
            self._gateway_proxy.revoke_grant(request.grant_id, reason=request.reason)
            self._save_state()
            listeners = list(self._revocation_listeners)
            push = GrantRevokedPush(
                grant_id=request.grant_id,
                revoked_at=now_iso,
                reason=request.reason,
                target_site=target_site,
            )

        for listener in listeners:
            try:
                listener(push)
            except Exception:
                logger.debug("Grant revocation listener raised", exc_info=True)

        return RevokeGrantResponse(
            grant_id=request.grant_id,
            revoked=revoked_now,
            revoked_at=now_iso,
            upstream_revoked=0,
            detail=request.reason,
        )

    def revoke_all_for_provider(
        self,
        provider_id: str,
        *,
        reason: str = "provider_sign_out",
    ) -> list[RevokeGrantResponse]:
        """Revoke every active grant whose provider list includes ``provider_id``."""
        norm = provider_id.strip().lower()
        with self._lock:
            target_ids = [
                gid
                for gid, rec in self._records.items()
                if gid not in self._revoked_ids
                and norm in {p.strip().lower() for p in rec.summary.providers}
            ]
        return [self.revoke(RevokeGrantRequest(grant_id=gid, reason=reason)) for gid in target_ids]

    def revoke_all(self, *, reason: str = "issuer_lock") -> int:
        """Bump epoch and revoke every active grant (called on vault lock / sign-out all)."""
        with self._lock:
            self._epoch += 1
            active_ids = [gid for gid in self._records if gid not in self._revoked_ids]
            self._mint_cache.clear()
            self._implicit_holders.clear()
            self._gateway_proxy.revoke_all(reason=reason)
            self._save_state()
        for gid in active_ids:
            self.revoke(RevokeGrantRequest(grant_id=gid, reason=reason))
        return len(active_ids)

    def rebind_store(self, store: SecretStore) -> None:
        """Rebind the underlying :class:`SecretStore` in place without discarding listeners."""
        with self._lock:
            self._store = store
            self._mint_cache.clear()

    def enforce_policy(self, policy: SecretStoragePolicy | None = None) -> list[str]:
        """Re-check active grants against ``policy`` and revoke only those now forbidden."""
        active_policy = policy if policy is not None else self._policy_resolver()
        now = time.time()
        to_revoke: list[str] = []
        with self._lock:
            for gid, rec in self._records.items():
                if gid in self._revoked_ids:
                    continue
                if rec.summary.approved_by == "implicit_local":
                    continue
                if self._live_status(gid, rec, now=now) != "active":
                    continue
                loc = rec.summary.issuer_location
                if loc not in active_policy.allowed_issuer_locations:
                    to_revoke.append(gid)
                    continue
                if loc != "in_process_local":
                    if not active_policy.allow_remote_grant_forwarding:
                        to_revoke.append(gid)
                        continue
                    max_ttl = active_policy.max_remote_grant_ttl_s
                    if max_ttl is not None:
                        try:
                            cal_exp_s = parse_utc_iso(
                                rec.summary.lifetime.calendar_expires_at,
                                field_name="lifetime.calendar_expires_at",
                            )
                            issued_s = parse_utc_iso(
                                rec.summary.issued_at,
                                field_name="issued_at",
                            )
                        except GrantError:
                            to_revoke.append(gid)
                            continue
                        if (cal_exp_s - now) > float(max_ttl) or (cal_exp_s - issued_s) > float(
                            max_ttl
                        ):
                            to_revoke.append(gid)
                            continue
        for gid in to_revoke:
            self.revoke(RevokeGrantRequest(grant_id=gid, reason="issuer_policy_denied"))
        return to_revoke

    def bump_epoch(self, *, reason: str = "policy_change") -> int:
        """Increment the issuer epoch, superseding all previously issued grants."""
        with self._lock:
            self._epoch += 1
            self._mint_cache.clear()
            self._implicit_holders.clear()
            new_epoch = self._epoch
            self._save_state()
        logger.info("LocalIssuer bumped epoch to %d (%s)", new_epoch, reason)
        return new_epoch

    def list_grants(self, *, include_implicit: bool = False) -> list[GrantSummary]:
        """Return non-secret summaries of tracked grants, with live expiry status."""
        now = time.time()
        with self._lock:
            result: list[GrantSummary] = []
            for gid, rec in self._records.items():
                if not include_implicit and rec.summary.approved_by == "implicit_local":
                    continue
                status = self._live_status(gid, rec, now=now)
                result.append(
                    rec.summary.model_copy(
                        update={"status": status, "requests_used": rec.requests_used}
                    )
                )
        result.sort(key=lambda s: s.issued_at, reverse=True)
        return result

    def get_grant_summary(self, grant_id: str) -> GrantSummary | None:
        now = time.time()
        with self._lock:
            rec = self._records.get(grant_id)
            if rec is None:
                return None
            status = self._live_status(grant_id, rec, now=now)
            return rec.summary.model_copy(
                update={"status": status, "requests_used": rec.requests_used}
            )

    def _live_status(self, grant_id: str, rec: _GrantRecord, *, now: float) -> GrantStatus:
        if grant_id in self._revoked_ids:
            return "revoked"
        try:
            exp_s = parse_utc_iso(rec.summary.lifetime.calendar_expires_at)
        except GrantError:
            return rec.summary.status
        if now >= exp_s:
            return "expired"
        return rec.summary.status

    def record_active_compute(self, grant_id: str, delta_s: float) -> float:
        """Add active compute seconds billed to ``grant_id`` (excluding queue wait)."""
        if delta_s <= 0:
            return 0.0
        with self._lock:
            rec = self._records.get(grant_id)
            if rec is None:
                return 0.0
            rec.active_compute_used_s += float(delta_s)
            return rec.active_compute_used_s

    def acquire_local_secret(
        self,
        provider_id: str,
        *,
        secret_key: str,
        resource: str | None = None,
        action: str = "read",
        min_ttl_s: int = 0,
        resource_server: str | None = None,
    ) -> str | None:
        """Route a local in-process credential read through an implicit ``[0, 1)`` Grant.

        Preserves ``SecretStore.get_secret`` semantics for missing credentials
        (returns ``None`` on ``provider_credential_unavailable``) while enforcing
        real Ed25519 grant verification, provider catalog membership, and vault
        lock/policy errors.
        """
        norm_provider = provider_id.strip().lower()
        effective_resource = resource or f"{norm_provider}:{secret_key}"
        actions = [action]

        def _try_once() -> str | None:
            holder = self._get_or_create_implicit_local_holder(norm_provider)
            proof = sign_pop(
                holder.grant,
                holder.keypair.private_key,
                resource=effective_resource,
                actions=actions,
            )
            resp = self._acquire_internal(
                AcquireCredentialRequest(
                    grant=holder.grant,
                    proof=proof,
                    resource=effective_resource,
                    actions=actions,
                    min_ttl_s=min_ttl_s,
                    provider_id=norm_provider,
                    resource_server=resource_server,
                ),
                secret_key=secret_key,
                allow_fallback=False,
            )
            return resp.credential

        try:
            return _try_once()
        except GrantError as exc:
            if exc.code == "provider_credential_unavailable":
                return None
            if exc.code == "vault_locked":
                raise SecretVaultLockedError(exc.message) from exc
            if exc.code == "vault_policy_blocked":
                raise SecretStoreBlockedError(exc.message) from exc
            if exc.code in {"grant_expired", "grant_epoch_superseded"}:
                with self._lock:
                    self._implicit_holders.pop(norm_provider, None)
                try:
                    return _try_once()
                except GrantError as retry_exc:
                    if retry_exc.code == "provider_credential_unavailable":
                        return None
                    if retry_exc.code == "vault_locked":
                        raise SecretVaultLockedError(retry_exc.message) from retry_exc
                    if retry_exc.code == "vault_policy_blocked":
                        raise SecretStoreBlockedError(retry_exc.message) from retry_exc
                    raise
            raise

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _get_or_create_implicit_local_holder(self, provider_id: str) -> _ImplicitLocalHolder:
        now = time.time()
        with self._lock:
            existing = self._implicit_holders.get(provider_id)
            if (
                existing is not None
                and existing.grant.blocks[-1].epoch == self._epoch
                and existing.grant.grant_id not in self._revoked_ids
                and existing.expires_at_s - now > 60.0
            ):
                return existing

        kp = generate_keypair()
        ttl_s = 3600
        exp_s = now + float(ttl_s)
        issued = self.issue(
            IssueGrantRequest(
                accountable="local:in_process",
                approved_by="implicit_local",
                target_site="local",
                permissions=[
                    GrantPermission(
                        resource="*",
                        actions=["*"],
                    )
                ],
                holder_slots=SlotRange(start=0, end=1),
                budget=GrantBudget(),
                lifetime=GrantLifetime(
                    active_compute_cap_s=ttl_s,
                    calendar_expires_at=format_utc_iso(exp_s),
                ),
                epoch=self.epoch,
                max_delegation_depth=0,
                leaf_public_key_b64=kp.public_key_b64,
            ),
            explicit_providers=(provider_id,),
        )
        holder = _ImplicitLocalHolder(
            grant=issued.grant,
            keypair=kp,
            expires_at_s=exp_s,
        )
        with self._lock:
            self._implicit_holders[provider_id] = holder
        return holder

    def _mint_gateway_ticket_resolution(
        self,
        *,
        spec: ProviderAuthSpec,
        request: AcquireCredentialRequest,
        expires_at_s: float,
        secret_loader: Callable[[], str | None],
        now: float,
    ) -> MaterialResolution:
        bounded = min(expires_at_s, now + float(spec.max_ttl_s))
        ticket = self._gateway_proxy.mint_ticket(
            grant_id=request.grant.grant_id,
            provider_id=spec.provider_id,
            target_site=request.grant.target_site,
            expires_at_s=bounded,
            secret_loader=secret_loader,
        )
        return MaterialResolution(
            credential=ticket,
            credential_type="gateway_ticket",
            expires_at_s=bounded,
            endpoint=f"gateway://{spec.provider_id}",
        )

    def _resolve_material(
        self,
        *,
        spec: ProviderAuthSpec,
        request: AcquireCredentialRequest,
        issuer_location: IssuerLocation,
        grant_expires_at_s: float,
        secret_key: str | None,
        now: float,
        allow_fallback: bool = True,
    ) -> MaterialResolution:
        provider_id = spec.provider_id
        with self._lock:
            resolver = self._resolvers.get(provider_id)
            fallback_resolver = self._fallback_resolver

        meta = self._find_entry_metadata(spec, secret_key)
        ctx = MaterialResolveContext(
            store=self._store,
            spec=spec,
            provider_id=provider_id,
            resource=request.resource,
            actions=tuple(request.actions),
            issuer_location=issuer_location,
            min_ttl_s=request.min_ttl_s,
            resource_server=request.resource_server,
            secret_key=secret_key or (meta.key if meta is not None else None),
            metadata=meta,
        )

        if resolver is not None:
            custom = resolver(ctx)
            if custom is not None:
                bounded_exp = min(
                    custom.expires_at_s,
                    grant_expires_at_s,
                    now + float(spec.max_ttl_s),
                )
                if (
                    issuer_location != "in_process_local"
                    and spec.mode == "gateway_proxy"
                    and custom.credential_type != "gateway_ticket"
                ):
                    raw_val = custom.credential
                    bound_resolver = resolver
                    bound_ctx = ctx

                    def _load_custom_secret() -> str | None:
                        res = bound_resolver(bound_ctx)
                        return res.credential if res is not None else raw_val

                    return self._mint_gateway_ticket_resolution(
                        spec=spec,
                        request=request,
                        expires_at_s=bounded_exp,
                        secret_loader=_load_custom_secret,
                        now=now,
                    )
                return MaterialResolution(
                    credential=custom.credential,
                    credential_type=custom.credential_type,
                    expires_at_s=bounded_exp,
                    endpoint=custom.endpoint,
                    headers=dict(custom.headers),
                )

        # Default SecretStore-backed resolution (zero per-provider if/else).
        target_key = secret_key or (meta.key if meta is not None else "")
        raw: str | None = None
        if target_key:
            if meta is None:
                meta = self._store.list_metadata(prefix=target_key).get(target_key)

            if (
                issuer_location != "in_process_local"
                and meta is not None
                and spec.mode != "gateway_proxy"
            ):
                if meta.export_class == "never":
                    raise GrantError(
                        "issuer_policy_denied",
                        (
                            f"Credential '{target_key}' has export_class='never' "
                            "and cannot be forwarded to remote agents."
                        ),
                        detail={"provider_id": provider_id, "export_class": "never"},
                    )

            try:
                raw = self._store.get_secret(
                    target_key,
                    min_ttl_s=request.min_ttl_s,
                    resource_server=request.resource_server,
                )
            except SecretVaultLockedError as exc:
                raise GrantError(
                    "vault_locked",
                    str(exc),
                    detail={"provider_id": provider_id},
                ) from exc
            except SecretStoreBlockedError as exc:
                raise GrantError(
                    "vault_policy_blocked",
                    str(exc),
                    detail={"provider_id": provider_id},
                ) from exc

        if (raw is None or not raw) and allow_fallback and fallback_resolver is not None:
            fallback = fallback_resolver(ctx)
            if fallback is not None and fallback.credential:
                bounded_exp = min(
                    fallback.expires_at_s,
                    grant_expires_at_s,
                    now + float(spec.max_ttl_s),
                )
                if (
                    issuer_location != "in_process_local"
                    and spec.mode == "gateway_proxy"
                    and fallback.credential_type != "gateway_ticket"
                ):
                    raw_val = fallback.credential
                    bound_fallback = fallback_resolver
                    bound_ctx_fb = ctx

                    def _load_fallback_secret() -> str | None:
                        res = bound_fallback(bound_ctx_fb)
                        return res.credential if res is not None else raw_val

                    return self._mint_gateway_ticket_resolution(
                        spec=spec,
                        request=request,
                        expires_at_s=bounded_exp,
                        secret_loader=_load_fallback_secret,
                        now=now,
                    )
                return MaterialResolution(
                    credential=fallback.credential,
                    credential_type=fallback.credential_type,
                    expires_at_s=bounded_exp,
                    endpoint=fallback.endpoint,
                    headers=dict(fallback.headers),
                )

        if not target_key:
            raise GrantError(
                "provider_credential_unavailable",
                f"No stored credential found for provider '{provider_id}'.",
                detail={"provider_id": provider_id},
            )

        if raw is None or not raw:
            raise GrantError(
                "provider_credential_unavailable",
                f"Credential '{target_key}' for provider '{provider_id}' is not present.",
                detail={"provider_id": provider_id},
            )

        default_exp = min(now + float(spec.default_ttl_s), grant_expires_at_s)
        if meta is not None and meta.expires_at is not None and meta.expires_at > now:
            default_exp = min(meta.expires_at, default_exp)

        if issuer_location == "in_process_local":
            cred_type: CredentialMaterialType = (
                "api_key" if spec.mode == "gateway_proxy" else "bearer"
            )
            return MaterialResolution(
                credential=raw,
                credential_type=cred_type,
                expires_at_s=default_exp,
            )

        # Remote placement: gateway_proxy keeps the raw secret strictly on the
        # workstation and exports only an opaque gateway_ticket; delegated_token
        # providers enforce export_class strictly so refresh tokens and non-exportable
        # static secrets never leave the machine.
        if spec.mode == "gateway_proxy":
            bound_key = target_key

            def _load_store_secret() -> str | None:
                return self._store.get_secret(bound_key)

            return self._mint_gateway_ticket_resolution(
                spec=spec,
                request=request,
                expires_at_s=default_exp,
                secret_loader=_load_store_secret,
                now=now,
            )

        export_class = meta.export_class if meta is not None else "never"
        if export_class == "never":
            raise GrantError(
                "issuer_policy_denied",
                (
                    f"Credential '{target_key}' has export_class='never' "
                    "and cannot be forwarded to remote agents."
                ),
                detail={"provider_id": provider_id, "export_class": "never"},
            )
        if export_class == "access_token_only":
            token, token_exp = _extract_access_token_only(
                raw,
                resource_server=request.resource_server,
                fallback_exp=default_exp,
            )
            bounded = min(token_exp, grant_expires_at_s, now + float(spec.max_ttl_s))
            needs_refresh = (
                not token
                or bounded <= now
                or (request.min_ttl_s > 0 and (bounded - now) < float(request.min_ttl_s))
            )
            if needs_refresh and allow_fallback and fallback_resolver is not None:
                refreshed = fallback_resolver(ctx)
                if refreshed is not None and refreshed.credential:
                    refreshed_exp = min(
                        refreshed.expires_at_s,
                        grant_expires_at_s,
                        now + float(spec.max_ttl_s),
                    )
                    if refreshed_exp > now:
                        return MaterialResolution(
                            credential=refreshed.credential,
                            credential_type=refreshed.credential_type,
                            expires_at_s=refreshed_exp,
                            endpoint=refreshed.endpoint,
                            headers=dict(refreshed.headers),
                        )
            if not token:
                raise GrantError(
                    "provider_credential_unavailable",
                    (
                        f"No short-lived access token available for provider '{provider_id}'"
                        + (
                            f" (resource_server={request.resource_server})"
                            if request.resource_server
                            else ""
                        )
                        + "."
                    ),
                    detail={"provider_id": provider_id},
                )
            if bounded <= now:
                raise GrantError(
                    "provider_credential_unavailable",
                    f"Access token for '{provider_id}' is expired.",
                    retryable=True,
                    detail={"provider_id": provider_id},
                )
            extra_headers = _extract_non_secret_headers(raw)
            headers = {"Authorization": f"Bearer {token}", **extra_headers}
            return MaterialResolution(
                credential=token,
                credential_type="bearer",
                expires_at_s=bounded,
                headers=headers,
            )

        # static_secret (non-gateway_proxy providers such as S3/NDP scoped static credentials)
        return MaterialResolution(
            credential=raw,
            credential_type="api_key",
            expires_at_s=default_exp,
        )

    def _find_entry_metadata(
        self,
        spec: ProviderAuthSpec,
        secret_key: str | None,
    ) -> EntryMetadata | None:
        if secret_key:
            return self._store.list_metadata(prefix=secret_key).get(secret_key)
        prefix = spec.secret_store_prefix
        if prefix:
            by_prefix = self._store.list_metadata(prefix=prefix)
            direct = by_prefix.get(prefix)
            if direct is not None and not direct.extra.get("invalid"):
                return direct
            valid_keys = [k for k in sorted(by_prefix) if not by_prefix[k].extra.get("invalid")]
            if valid_keys:
                return by_prefix[valid_keys[-1]]
            if by_prefix:
                return by_prefix[sorted(by_prefix)[-1]]
        # Fallback: match by metadata.provider field across non-secret index.
        all_meta = self._store.list_metadata()
        valid_fallback: EntryMetadata | None = None
        any_fallback: EntryMetadata | None = None
        for key in sorted(all_meta):
            entry = all_meta[key]
            if entry.provider.strip().lower() == spec.provider_id:
                any_fallback = entry
                if not entry.extra.get("invalid"):
                    valid_fallback = entry
        return valid_fallback or any_fallback

    def _get_mint_lock(
        self,
        key: tuple[str, str, str, tuple[str, ...], str],
    ) -> threading.Lock:
        with self._lock:
            lock = self._mint_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._mint_locks[key] = lock
            return lock

    def _lookup_coalesced(
        self,
        key: tuple[str, str, str, tuple[str, ...], str],
        *,
        now: float,
        min_ttl_s: int,
    ) -> _CoalescedMint | None:
        margin = max(float(min_ttl_s), _DEFAULT_COALESCE_MARGIN_S)
        with self._lock:
            cached = self._mint_cache.get(key)
            if cached is None:
                return None
            if cached.expires_at_s - now >= margin:
                return cached
            self._mint_cache.pop(key, None)
            return None

    def _record_request(self, grant_id: str, *, now: float) -> None:
        now_iso = format_utc_iso(now)
        with self._lock:
            rec = self._records.get(grant_id)
            if rec is not None:
                rec.requests_used += 1
                rec.summary = rec.summary.model_copy(
                    update={"requests_used": rec.requests_used, "last_used_at": now_iso}
                )

    def _purge_mint_cache_for_grant(self, grant_id: str) -> None:
        stale = [k for k in self._mint_cache if k[0] == grant_id]
        for k in stale:
            self._mint_cache.pop(k, None)

    def _invalidate_implicit_for_grant(self, grant_id: str) -> None:
        stale = [p for p, h in self._implicit_holders.items() if h.grant.grant_id == grant_id]
        for p in stale:
            self._implicit_holders.pop(p, None)

    def _load_or_create_root_key(self, *, persist: bool) -> KeyPair:
        if persist:
            try:
                existing = self._store.get_secret(_ROOT_KEY_SECRET_KEY)
                if existing:
                    priv = private_key_from_b64(existing.strip())
                    return KeyPair(private_key=priv, public_key=priv.public_key())
            except (SecretVaultLockedError, SecretStoreBlockedError, GrantError):
                pass
            kp = generate_keypair()
            try:
                self._store.set_secret(
                    _ROOT_KEY_SECRET_KEY,
                    kp.private_key_b64,
                    metadata={
                        "label": "Grant Issuer Root Ed25519 Key",
                        "provider": "clio_grants",
                        "export_class": "never",
                    },
                )
            except (SecretVaultLockedError, SecretStoreBlockedError):
                logger.debug("Using ephemeral in-memory issuer root key (vault locked/blocked)")
            return kp
        return generate_keypair()

    def _state_path(self) -> Path:
        return self._state_dir / _STATE_FILENAME

    def _load_state(self) -> None:
        path = self._state_path()
        if not path.exists():
            return
        try:
            raw = read_private_text(path)
            data = json.loads(raw)
            if not isinstance(data, Mapping):
                return
            epoch = data.get("epoch")
            if isinstance(epoch, int) and epoch >= 0:
                self._epoch = epoch
            revoked = data.get("revoked_ids")
            if isinstance(revoked, list):
                self._revoked_ids = {str(x) for x in revoked if isinstance(x, str) and x}
            grants_raw = data.get("grants")
            if isinstance(grants_raw, list):
                for item in grants_raw:
                    if not isinstance(item, Mapping):
                        continue
                    try:
                        summary = GrantSummary.model_validate(item)
                        self._records[summary.grant_id] = _GrantRecord(
                            summary=summary,
                            requests_used=summary.requests_used,
                            revoked_at=summary.revoked_at,
                            revocation_reason=summary.revocation_reason,
                        )
                    except Exception:
                        continue
        except Exception:
            logger.debug("Could not load non-secret grant state from %s", path, exc_info=True)

    def _save_state(self) -> None:
        try:
            ensure_private_dir(self._state_dir)
            non_implicit = [
                rec.summary.model_dump(mode="json")
                for rec in self._records.values()
                if rec.summary.approved_by != "implicit_local"
            ]
            payload = {
                "schema": "clio.grants_state/v1",
                "issuer_id": self._issuer_id,
                "epoch": self._epoch,
                "revoked_ids": sorted(self._revoked_ids),
                "grants": non_implicit,
            }
            write_private_text(
                self._state_path(),
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
            )
        except Exception:
            logger.debug("Could not persist non-secret grant state", exc_info=True)


def _extract_access_token_only(
    raw: str,
    *,
    resource_server: str | None,
    fallback_exp: float,
) -> tuple[str | None, float]:
    """Extract ONLY a short-lived access token from a stored payload (never refresh_token)."""
    stripped = raw.strip()
    if not stripped:
        return None, fallback_exp
    if not stripped.startswith("{"):
        return stripped, fallback_exp
    try:
        obj: Any = json.loads(stripped)
    except Exception:
        return None, fallback_exp
    if not isinstance(obj, Mapping):
        return None, fallback_exp

    def _exp_from(mapping: Mapping[str, Any]) -> float:
        for field_name in ("expires_at", "expires_at_seconds"):
            val = mapping.get(field_name)
            if isinstance(val, (int, float)) and val > 0:
                return float(val)
        val_ms = mapping.get("expires_at_ms")
        if isinstance(val_ms, (int, float)) and val_ms > 0:
            return float(val_ms) / 1000.0
        return fallback_exp

    # Unwrap StorageAuth-style {"tokens": {"access_token": ..., "collection_tokens": ...}}
    # envelopes without ever reading refresh_token.
    candidate_roots: list[Mapping[str, Any]] = [obj]
    tokens_obj = obj.get("tokens")
    if isinstance(tokens_obj, Mapping):
        candidate_roots.insert(0, tokens_obj)

    # Resource-server scoped bundles (e.g., Globus by_resource_server / collection_tokens / scope_tokens).
    if resource_server:
        for root in candidate_roots:
            direct_rs = root.get(resource_server)
            if isinstance(direct_rs, Mapping):
                tok = direct_rs.get("access_token") or direct_rs.get("token")
                if isinstance(tok, str) and tok.strip():
                    return tok.strip(), _exp_from(direct_rs)
            for container_key in (
                "by_resource_server",
                "collection_tokens",
                "scope_tokens",
                "tokens",
            ):
                nested = root.get(container_key)
                if isinstance(nested, Mapping):
                    entry = nested.get(resource_server)
                    if isinstance(entry, str) and entry.strip():
                        return entry.strip(), fallback_exp
                    if isinstance(entry, Mapping):
                        tok = entry.get("access_token") or entry.get("token")
                        if isinstance(tok, str) and tok.strip():
                            return tok.strip(), _exp_from(entry)
        # Only fall back to the top-level token when it explicitly matches the requested
        # resource_server (or Globus's default Transfer API server, which StorageAuth stores
        # at the top level). Never hand the Transfer API token to a collection HTTPS server.
        for root in candidate_roots:
            declared_rs = root.get("resource_server")
            if declared_rs == resource_server or (
                declared_rs is None and resource_server == "transfer.api.globus.org"
            ):
                for key in ("access_token", "token", "oauth_token", "bearer_token"):
                    val = root.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip(), _exp_from(root)
        return None, fallback_exp

    # Direct access token fields (strictly excluding refresh_token).
    for root in candidate_roots:
        for key in ("access_token", "token", "oauth_token", "bearer_token"):
            val = root.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip(), _exp_from(root)

    # Nested resource-server maps (e.g., Argonne/Globus token maps) when resource_server is omitted.
    # Prefer service resource servers over identity-only "auth.globus.org".
    def _iter_rs_entries(mapping: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        primary: list[Mapping[str, Any]] = []
        secondary: list[Mapping[str, Any]] = []
        for k, entry in mapping.items():
            if not isinstance(entry, Mapping):
                continue
            if str(k).strip().lower() == "auth.globus.org":
                secondary.append(entry)
            else:
                primary.append(entry)
        return primary + secondary

    for root in candidate_roots:
        for container_key in ("by_resource_server", "scope_tokens", "collection_tokens", "tokens"):
            nested = root.get(container_key)
            if isinstance(nested, Mapping):
                for entry in _iter_rs_entries(nested):
                    tok = entry.get("access_token") or entry.get("token")
                    if isinstance(tok, str) and tok.strip():
                        return tok.strip(), _exp_from(entry)
        for entry in _iter_rs_entries(root):
            tok = entry.get("access_token") or entry.get("token")
            if isinstance(tok, str) and tok.strip():
                return tok.strip(), _exp_from(entry)

    return None, fallback_exp


def _extract_non_secret_headers(raw: str) -> dict[str, str]:
    """Extract non-secret routing headers (such as Codex ``account_id``) from a JSON payload."""
    stripped = raw.strip()
    if not stripped.startswith("{"):
        return {}
    try:
        obj: Any = json.loads(stripped)
    except Exception:
        return {}
    if not isinstance(obj, Mapping):
        return {}
    roots: list[Mapping[str, Any]] = [obj]
    tokens_obj = obj.get("tokens")
    if isinstance(tokens_obj, Mapping):
        roots.insert(0, tokens_obj)
    headers: dict[str, str] = {}
    for root in roots:
        acct = root.get("account_id") or root.get("chatgpt_account_id")
        if isinstance(acct, str) and acct.strip():
            headers["chatgpt-account-id"] = acct.strip()
            break
    return headers


_ISSUER_LOCK = threading.Lock()
_DEFAULT_ISSUER: LocalIssuer | None = None
_DEFAULT_ISSUER_STORE_ID: int | None = None


def _store_dir_key(store: SecretStore) -> Path | None:
    raw = getattr(store, "base_dir", None)
    if isinstance(raw, Path):
        return raw.resolve()
    if isinstance(raw, str) and raw:
        return Path(raw).resolve()
    return None


def get_local_issuer(store: SecretStore | None = None) -> LocalIssuer:
    """Return the process-wide :class:`LocalIssuer` bound to the active :class:`SecretStore`."""
    global _DEFAULT_ISSUER, _DEFAULT_ISSUER_STORE_ID
    resolved_store = store or get_secret_store()
    store_ident = id(resolved_store)
    with _ISSUER_LOCK:
        if _DEFAULT_ISSUER is None:
            _DEFAULT_ISSUER = LocalIssuer(resolved_store)
            _DEFAULT_ISSUER_STORE_ID = store_ident
            return _DEFAULT_ISSUER
        if _DEFAULT_ISSUER_STORE_ID != store_ident:
            prev_dir = _store_dir_key(_DEFAULT_ISSUER.store)
            next_dir = _store_dir_key(resolved_store)
            if prev_dir is not None and prev_dir == next_dir:
                _DEFAULT_ISSUER.rebind_store(resolved_store)
                _DEFAULT_ISSUER_STORE_ID = store_ident
            else:
                _DEFAULT_ISSUER = LocalIssuer(resolved_store)
                _DEFAULT_ISSUER_STORE_ID = store_ident
        return _DEFAULT_ISSUER


def reload_local_issuer_policy() -> list[str]:
    """Rebind the cached :class:`LocalIssuer` to the refreshed store and enforce policy in place.

    Preserves the :class:`LocalIssuer` instance (and therefore any live
    :class:`IssuerStreamHub` and connected relay streams) while revoking only
    active grants forbidden by the updated :class:`SecretStoragePolicy`.
    """
    global _DEFAULT_ISSUER_STORE_ID
    with _ISSUER_LOCK:
        issuer = _DEFAULT_ISSUER
        if issuer is None:
            return []
        refreshed_store = get_secret_store()
        issuer.rebind_store(refreshed_store)
        _DEFAULT_ISSUER_STORE_ID = id(refreshed_store)
    return issuer.enforce_policy()


def reset_local_issuer() -> None:
    """Clear the cached process-wide :class:`LocalIssuer` (used on home switch/tests)."""
    global _DEFAULT_ISSUER, _DEFAULT_ISSUER_STORE_ID
    with _ISSUER_LOCK:
        _DEFAULT_ISSUER = None
        _DEFAULT_ISSUER_STORE_ID = None
