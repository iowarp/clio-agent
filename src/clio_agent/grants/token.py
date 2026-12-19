"""Ed25519 chained capability grants: issue, offline attenuate/split, PoP, and verify.

Zero network calls are required to split a parent grant into disjoint child slots
or to verify a grant chain offline. Every link in the chain is verified strictly
for cryptographic signature validity and monotonic attenuation across holder slots,
permissions, budget, lifetime, and delegation depth.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from clio_schemas.grants import (
    GRANT_SCHEMA_VERSION,
    Grant,
    GrantBlock,
    GrantBudget,
    GrantLifetime,
    GrantPermission,
    GrantProofOfPossession,
    SlotRange,
)
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from clio_agent.grants.errors import GrantError

__all__ = [
    "KeyPair",
    "VerifiedGrant",
    "attenuate_grant",
    "format_utc_iso",
    "generate_keypair",
    "issue_root_grant",
    "parse_utc_iso",
    "private_key_from_b64",
    "private_key_to_b64",
    "public_key_from_b64",
    "public_key_to_b64",
    "sign_pop",
    "split_grant_slots",
    "verify_grant",
]

_BLOCK_DOMAIN = b"clio.grant.block.v1\x00"
_POP_DOMAIN = b"clio.grant.pop.v1\x00"


def format_utc_iso(ts: float | None = None) -> str:
    """Format a POSIX timestamp as a canonical ISO-8601 UTC string."""
    epoch_s = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(epoch_s, tz=UTC).isoformat().replace("+00:00", "Z")


def parse_utc_iso(value: str, *, field_name: str = "timestamp") -> float:
    """Parse an ISO-8601 UTC timestamp string into POSIX epoch seconds."""
    if not value or not isinstance(value, str):
        raise GrantError("grant_malformed", f"Missing ISO-8601 timestamp in {field_name}.")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise GrantError(
            "grant_malformed",
            f"Invalid ISO-8601 timestamp in {field_name}: '{value}'.",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


@dataclass(frozen=True)
class KeyPair:
    """Ed25519 keypair for an Issuer root or a Grant holder."""

    private_key: Ed25519PrivateKey
    public_key: Ed25519PublicKey

    @property
    def public_key_b64(self) -> str:
        return public_key_to_b64(self.public_key)

    @property
    def private_key_b64(self) -> str:
        return private_key_to_b64(self.private_key)


@dataclass(frozen=True)
class VerifiedGrant:
    """Result of cryptographic and monotonic-attenuation verification of a Grant."""

    grant_id: str
    accountable: str
    issuer_id: str
    issuer_public_key_b64: str
    target_site: str
    epoch: int
    depth: int
    effective_slots: SlotRange
    effective_permissions: tuple[GrantPermission, ...]
    effective_budget: GrantBudget
    effective_lifetime: GrantLifetime
    calendar_expires_at_s: float
    remaining_delegation_depth: int
    tail_public_key_b64: str
    tail_signature_b64: str


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str, *, field_name: str) -> bytes:
    if not text or not isinstance(text, str):
        raise GrantError("grant_malformed", f"Missing base64url field: {field_name}")
    pad = "=" * ((4 - len(text) % 4) % 4)
    try:
        return base64.urlsafe_b64decode((text + pad).encode("ascii"))
    except Exception as exc:
        raise GrantError(
            "grant_malformed",
            f"Invalid base64url encoding in {field_name}: {exc}",
        ) from exc


def generate_keypair() -> KeyPair:
    """Generate a fresh Ed25519 keypair."""
    priv = Ed25519PrivateKey.generate()
    return KeyPair(private_key=priv, public_key=priv.public_key())


def public_key_to_b64(key: Ed25519PublicKey) -> str:
    """Encode an Ed25519 public key as unpadded base64url raw 32 bytes."""
    return _b64u_encode(key.public_bytes(Encoding.Raw, PublicFormat.Raw))


def private_key_to_b64(key: Ed25519PrivateKey) -> str:
    """Encode an Ed25519 private key as unpadded base64url raw 32 bytes."""
    return _b64u_encode(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()))


def public_key_from_b64(text: str) -> Ed25519PublicKey:
    """Decode an Ed25519 public key from base64url raw 32 bytes."""
    raw = _b64u_decode(text, field_name="public_key_b64")
    if len(raw) != 32:
        raise GrantError(
            "grant_malformed",
            f"Ed25519 public key must be 32 bytes, got {len(raw)}.",
        )
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except Exception as exc:
        raise GrantError("grant_malformed", f"Invalid Ed25519 public key: {exc}") from exc


def private_key_from_b64(text: str) -> Ed25519PrivateKey:
    """Decode an Ed25519 private key from base64url raw 32 bytes."""
    raw = _b64u_decode(text, field_name="private_key_b64")
    if len(raw) != 32:
        raise GrantError(
            "grant_malformed",
            f"Ed25519 private key must be 32 bytes, got {len(raw)}.",
        )
    try:
        return Ed25519PrivateKey.from_private_bytes(raw)
    except Exception as exc:
        raise GrantError("grant_malformed", f"Invalid Ed25519 private key: {exc}") from exc


def _canonical_json(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _block_signing_input(
    *,
    grant_id: str,
    issuer_id: str,
    issuer_public_key_b64: str,
    accountable: str,
    target_site: str,
    block_index: int,
    prev_signature_b64: str,
    holder_slots: SlotRange,
    permissions: Sequence[GrantPermission],
    budget: GrantBudget,
    lifetime: GrantLifetime,
    epoch: int,
    max_delegation_depth: int,
    next_public_key_b64: str,
) -> bytes:
    payload = {
        "schema_version": GRANT_SCHEMA_VERSION,
        "grant_id": grant_id,
        "issuer_id": issuer_id,
        "issuer_public_key_b64": issuer_public_key_b64,
        "accountable": accountable,
        "target_site": target_site,
        "block_index": block_index,
        "prev_signature_b64": prev_signature_b64,
        "holder_slots": holder_slots.model_dump(mode="json"),
        "permissions": [p.model_dump(mode="json") for p in permissions],
        "budget": budget.model_dump(mode="json"),
        "lifetime": lifetime.model_dump(mode="json"),
        "epoch": epoch,
        "max_delegation_depth": max_delegation_depth,
        "next_public_key_b64": next_public_key_b64,
    }
    return _BLOCK_DOMAIN + _canonical_json(payload)


def _pop_signing_input(
    *,
    grant_id: str,
    tail_signature_b64: str,
    resource: str,
    actions: Sequence[str],
    nonce: str,
    timestamp: str,
) -> bytes:
    payload = {
        "grant_id": grant_id,
        "tail_signature_b64": tail_signature_b64,
        "resource": resource,
        "actions": sorted(actions),
        "nonce": nonce,
        "timestamp": timestamp,
    }
    return _POP_DOMAIN + _canonical_json(payload)


def _resource_refines(child_resource: str, parent_resource: str) -> bool:
    """Return True if ``child_resource`` is equal to or strictly narrower than ``parent_resource``.

    Supported patterns (deterministic, no regex):
    - ``*`` covers any resource.
    - ``<prefix>*`` covers any resource starting with ``<prefix>``.
    - Exact equality covers itself.
    - Path/segment refinement: ``parent + "/"`` or ``parent + ":"`` prefix covers
      more specific sub-resources (for example ``globus:col/abc/sub`` refines
      ``globus:col/abc``, and ``model:openai/gpt-4`` refines ``model:openai``).
    """
    if parent_resource == "*":
        return True
    if child_resource == parent_resource:
        return True
    if parent_resource.endswith("*"):
        prefix = parent_resource[:-1]
        if child_resource.startswith(prefix):
            return True
    if child_resource.startswith(parent_resource + "/"):
        return True
    if child_resource.startswith(parent_resource + ":"):
        return True
    return False


def _permission_covered_by(
    child: GrantPermission,
    parent_perms: Sequence[GrantPermission],
) -> bool:
    """Return True iff every (resource, action) in ``child`` is allowed by parents."""
    for action in child.actions:
        allowed = False
        for parent in parent_perms:
            if not _resource_refines(child.resource, parent.resource):
                continue
            if "*" in parent.actions or action in parent.actions:
                allowed = True
                break
        if not allowed:
            return False
    return True


def _check_monotonic_attenuation(
    parent: GrantBlock,
    child: GrantBlock,
    *,
    expected_block_index: int,
) -> None:
    """Verify child block strictly attenuates or equals parent block on every dimension."""
    if child.block_index != expected_block_index:
        raise GrantError(
            "grant_malformed",
            f"Expected block_index {expected_block_index}, got {child.block_index}.",
        )

    # 1. Holder slots must be a valid sub-interval [start, end) of parent.
    if child.holder_slots.start < parent.holder_slots.start or (
        child.holder_slots.end > parent.holder_slots.end
    ):
        raise GrantError(
            "grant_slot_violation",
            (
                f"Child slot range [{child.holder_slots.start}, {child.holder_slots.end}) "
                f"escapes parent [{parent.holder_slots.start}, {parent.holder_slots.end})."
            ),
        )

    # 2. Delegation depth: parent must have remaining hops >= 1, and child must shrink by >= 1.
    if parent.max_delegation_depth < 1:
        raise GrantError(
            "grant_depth_exceeded",
            "Parent grant has max_delegation_depth=0 (leaf) and cannot be attenuated further.",
        )
    if child.max_delegation_depth > parent.max_delegation_depth - 1:
        raise GrantError(
            "grant_attenuation_violation",
            (
                f"Child max_delegation_depth ({child.max_delegation_depth}) must be "
                f"<= parent - 1 ({parent.max_delegation_depth - 1})."
            ),
        )

    # 3. Epoch is monotonically non-decreasing along a chain.
    if child.epoch < parent.epoch:
        raise GrantError(
            "grant_attenuation_violation",
            f"Child epoch ({child.epoch}) cannot be less than parent epoch ({parent.epoch}).",
        )

    # 4. Permissions: every child permission must be covered by parent permissions.
    for perm in child.permissions:
        if not _permission_covered_by(perm, parent.permissions):
            raise GrantError(
                "grant_attenuation_violation",
                (
                    f"Child permission ({perm.resource}, {perm.actions}) "
                    "is not covered by parent grant permissions."
                ),
            )

    # 5. Budget caps: child cannot relax or exceed any parent cap.
    _check_optional_cap(
        "max_tokens",
        parent.budget.max_tokens,
        child.budget.max_tokens,
    )
    _check_optional_cap(
        "max_cost_micro_usd",
        parent.budget.max_cost_micro_usd,
        child.budget.max_cost_micro_usd,
    )
    _check_optional_cap(
        "max_requests",
        parent.budget.max_requests,
        child.budget.max_requests,
    )

    # 6. Lifetime: calendar expiry and active compute cap can only shrink.
    parent_exp = parse_utc_iso(
        parent.lifetime.calendar_expires_at,
        field_name="parent.lifetime.calendar_expires_at",
    )
    child_exp = parse_utc_iso(
        child.lifetime.calendar_expires_at,
        field_name="child.lifetime.calendar_expires_at",
    )
    if child_exp > parent_exp:
        raise GrantError(
            "grant_attenuation_violation",
            (
                f"Child calendar_expires_at ({child.lifetime.calendar_expires_at}) exceeds "
                f"parent ({parent.lifetime.calendar_expires_at})."
            ),
        )
    if child.lifetime.active_compute_cap_s > parent.lifetime.active_compute_cap_s:
        raise GrantError(
            "grant_attenuation_violation",
            (
                f"Child active_compute_cap_s ({child.lifetime.active_compute_cap_s}) exceeds "
                f"parent ({parent.lifetime.active_compute_cap_s})."
            ),
        )


def _check_optional_cap(
    name: str,
    parent_val: int | float | None,
    child_val: int | float | None,
) -> None:
    if parent_val is None:
        return
    if child_val is None:
        raise GrantError(
            "grant_attenuation_violation",
            f"Child cannot drop parent {name} cap ({parent_val}).",
        )
    if child_val > parent_val:
        raise GrantError(
            "grant_attenuation_violation",
            f"Child {name} ({child_val}) exceeds parent cap ({parent_val}).",
        )


def issue_root_grant(
    *,
    issuer_private_key: Ed25519PrivateKey,
    issuer_id: str,
    accountable: str,
    leaf_public_key_b64: str,
    permissions: Sequence[GrantPermission],
    holder_slots: SlotRange | None = None,
    budget: GrantBudget | None = None,
    lifetime: GrantLifetime,
    max_delegation_depth: int = 2,
    epoch: int = 0,
    grant_id: str | None = None,
    approved_by: str | None = None,
    target_site: str = "local",
    now: float | None = None,
) -> Grant:
    """Sign and emit a root (block_index=0) :class:`Grant`."""
    public_key_from_b64(leaf_public_key_b64)
    parse_utc_iso(lifetime.calendar_expires_at, field_name="lifetime.calendar_expires_at")
    if not permissions:
        raise GrantError("grant_malformed", "Root grant must include at least one permission.")

    gid = grant_id or f"grt_{secrets.token_hex(12)}"
    slots = holder_slots or SlotRange(start=0, end=1)
    effective_budget = budget or GrantBudget()
    issuer_pub_b64 = public_key_to_b64(issuer_private_key.public_key())
    issued_iso = format_utc_iso(now)

    signing_bytes = _block_signing_input(
        grant_id=gid,
        issuer_id=issuer_id,
        issuer_public_key_b64=issuer_pub_b64,
        accountable=accountable,
        target_site=target_site,
        block_index=0,
        prev_signature_b64="",
        holder_slots=slots,
        permissions=permissions,
        budget=effective_budget,
        lifetime=lifetime,
        epoch=epoch,
        max_delegation_depth=max_delegation_depth,
        next_public_key_b64=leaf_public_key_b64,
    )
    sig_b64 = _b64u_encode(issuer_private_key.sign(signing_bytes))

    block = GrantBlock(
        block_index=0,
        holder_slots=slots,
        permissions=list(permissions),
        budget=effective_budget,
        lifetime=lifetime,
        epoch=epoch,
        max_delegation_depth=max_delegation_depth,
        next_public_key_b64=leaf_public_key_b64,
        signature_b64=sig_b64,
    )
    return Grant(
        schema_version=GRANT_SCHEMA_VERSION,
        grant_id=gid,
        issuer_id=issuer_id,
        issuer_public_key_b64=issuer_pub_b64,
        accountable=accountable,
        approved_by=approved_by,
        target_site=target_site,
        issued_at=issued_iso,
        blocks=[block],
    )


def attenuate_grant(
    parent: Grant,
    holder_private_key: Ed25519PrivateKey,
    *,
    next_public_key_b64: str,
    holder_slots: SlotRange,
    permissions: Sequence[GrantPermission] | None = None,
    budget: GrantBudget | None = None,
    lifetime: GrantLifetime | None = None,
    epoch: int | None = None,
    max_delegation_depth: int | None = None,
) -> Grant:
    """Append an attenuated Ed25519-signed block offline (zero network calls)."""
    if not parent.blocks:
        raise GrantError("grant_malformed", "Parent grant has no blocks.")

    public_key_from_b64(next_public_key_b64)
    tail = parent.blocks[-1]
    expected_pub_b64 = public_key_to_b64(holder_private_key.public_key())
    if expected_pub_b64 != tail.next_public_key_b64:
        raise GrantError(
            "grant_invalid_signature",
            "Holder private key does not match the parent grant tail public key.",
        )

    child_index = len(parent.blocks)
    child_perms = list(permissions) if permissions is not None else list(tail.permissions)
    if not child_perms:
        raise GrantError("grant_malformed", "Attenuated grant must retain at least one permission.")

    child_budget = budget if budget is not None else tail.budget.model_copy(deep=True)
    child_lifetime = lifetime if lifetime is not None else tail.lifetime.model_copy(deep=True)
    child_epoch = epoch if epoch is not None else tail.epoch
    if tail.max_delegation_depth < 1:
        raise GrantError(
            "grant_depth_exceeded",
            "Parent grant has max_delegation_depth=0 (leaf) and cannot be attenuated further.",
        )
    child_depth = (
        max_delegation_depth if max_delegation_depth is not None else tail.max_delegation_depth - 1
    )

    candidate = GrantBlock(
        block_index=child_index,
        holder_slots=holder_slots,
        permissions=child_perms,
        budget=child_budget,
        lifetime=child_lifetime,
        epoch=child_epoch,
        max_delegation_depth=child_depth,
        next_public_key_b64=next_public_key_b64,
        signature_b64="pending",
    )
    _check_monotonic_attenuation(tail, candidate, expected_block_index=child_index)

    signing_bytes = _block_signing_input(
        grant_id=parent.grant_id,
        issuer_id=parent.issuer_id,
        issuer_public_key_b64=parent.issuer_public_key_b64,
        accountable=parent.accountable,
        target_site=parent.target_site,
        block_index=child_index,
        prev_signature_b64=tail.signature_b64,
        holder_slots=holder_slots,
        permissions=child_perms,
        budget=child_budget,
        lifetime=child_lifetime,
        epoch=child_epoch,
        max_delegation_depth=child_depth,
        next_public_key_b64=next_public_key_b64,
    )
    sig_b64 = _b64u_encode(holder_private_key.sign(signing_bytes))

    signed_block = candidate.model_copy(update={"signature_b64": sig_b64})
    return parent.model_copy(update={"blocks": [*parent.blocks, signed_block]})


def split_grant_slots(
    parent: Grant,
    holder_private_key: Ed25519PrivateKey,
    children: Sequence[tuple[str, SlotRange]],
    *,
    permissions: Sequence[GrantPermission] | None = None,
    budget_per_child: GrantBudget | None = None,
    lifetime: GrantLifetime | None = None,
    epoch: int | None = None,
    max_delegation_depth: int | None = None,
) -> list[Grant]:
    """Split a parent grant offline into pairwise-disjoint child slot sub-ranges."""
    if not children:
        raise GrantError("grant_malformed", "split_grant_slots requires at least one child.")

    ordered = sorted((slots.start, slots.end) for _, slots in children)
    for idx in range(1, len(ordered)):
        prev_start, prev_end = ordered[idx - 1]
        cur_start, _cur_end = ordered[idx]
        if cur_start < prev_end:
            raise GrantError(
                "grant_slot_violation",
                (
                    f"Overlapping child slot ranges: [{prev_start}, {prev_end}) "
                    f"and starting at {cur_start}."
                ),
            )

    return [
        attenuate_grant(
            parent,
            holder_private_key,
            next_public_key_b64=child_pub_b64,
            holder_slots=slots,
            permissions=permissions,
            budget=budget_per_child,
            lifetime=lifetime,
            epoch=epoch,
            max_delegation_depth=max_delegation_depth,
        )
        for child_pub_b64, slots in children
    ]


def sign_pop(
    grant: Grant,
    holder_private_key: Ed25519PrivateKey,
    *,
    resource: str,
    actions: Sequence[str],
    nonce: str | None = None,
    now: float | None = None,
) -> GrantProofOfPossession:
    """Create a per-request Ed25519 Proof-of-Possession binding request to grant tail."""
    if not grant.blocks:
        raise GrantError("grant_malformed", "Cannot sign PoP for grant with no blocks.")
    if not actions:
        raise GrantError("grant_malformed", "PoP requires at least one action.")
    tail = grant.blocks[-1]
    pop_nonce = nonce or secrets.token_urlsafe(16)
    ts_iso = format_utc_iso(now)
    signing_bytes = _pop_signing_input(
        grant_id=grant.grant_id,
        tail_signature_b64=tail.signature_b64,
        resource=resource,
        actions=actions,
        nonce=pop_nonce,
        timestamp=ts_iso,
    )
    sig_b64 = _b64u_encode(holder_private_key.sign(signing_bytes))
    return GrantProofOfPossession(
        nonce=pop_nonce,
        timestamp=ts_iso,
        signature_b64=sig_b64,
    )


def verify_grant(
    grant: Grant,
    *,
    root_public_key: Ed25519PublicKey,
    now: float | None = None,
    min_epoch: int | None = None,
    proof: GrantProofOfPossession | None = None,
    required_resource: str | None = None,
    required_actions: Sequence[str] | None = None,
    active_compute_used_s: float = 0.0,
    pop_max_skew_s: float = 300.0,
) -> VerifiedGrant:
    """Verify every Ed25519 signature, attenuation invariant, lifetime, epoch, and optional PoP.

    Runs completely offline in under 1 ms with zero network calls.
    """
    if not grant.blocks:
        raise GrantError("grant_malformed", "Grant has no blocks.")

    check_now = float(time.time() if now is None else now)
    expected_root_b64 = public_key_to_b64(root_public_key)
    if grant.issuer_public_key_b64 != expected_root_b64:
        raise GrantError(
            "grant_invalid_signature",
            "Grant issuer_public_key_b64 does not match the trusted Issuer root key.",
            detail={"grant_id": grant.grant_id},
        )

    current_verify_key = root_public_key
    prev_sig = ""
    prev_block: GrantBlock | None = None

    for idx, block in enumerate(grant.blocks):
        if block.block_index != idx:
            raise GrantError(
                "grant_malformed",
                f"Block at position {idx} declares block_index={block.block_index}.",
                detail={"grant_id": grant.grant_id},
            )

        signing_bytes = _block_signing_input(
            grant_id=grant.grant_id,
            issuer_id=grant.issuer_id,
            issuer_public_key_b64=grant.issuer_public_key_b64,
            accountable=grant.accountable,
            target_site=grant.target_site,
            block_index=idx,
            prev_signature_b64=prev_sig,
            holder_slots=block.holder_slots,
            permissions=block.permissions,
            budget=block.budget,
            lifetime=block.lifetime,
            epoch=block.epoch,
            max_delegation_depth=block.max_delegation_depth,
            next_public_key_b64=block.next_public_key_b64,
        )
        sig_bytes = _b64u_decode(block.signature_b64, field_name=f"blocks[{idx}].signature_b64")
        try:
            current_verify_key.verify(sig_bytes, signing_bytes)
        except InvalidSignature as exc:
            raise GrantError(
                "grant_invalid_signature",
                f"Block {idx} Ed25519 signature verification failed.",
                detail={"grant_id": grant.grant_id, "block_index": str(idx)},
            ) from exc

        if prev_block is not None:
            _check_monotonic_attenuation(prev_block, block, expected_block_index=idx)

        current_verify_key = public_key_from_b64(block.next_public_key_b64)
        prev_sig = block.signature_b64
        prev_block = block

    tail = grant.blocks[-1]

    if min_epoch is not None and tail.epoch < min_epoch:
        raise GrantError(
            "grant_epoch_superseded",
            f"Grant epoch {tail.epoch} is older than active issuer epoch {min_epoch}.",
            detail={"grant_id": grant.grant_id},
        )

    cal_exp_s = parse_utc_iso(
        tail.lifetime.calendar_expires_at,
        field_name="lifetime.calendar_expires_at",
    )
    if check_now >= cal_exp_s:
        raise GrantError(
            "grant_expired",
            f"Grant {grant.grant_id} expired at {tail.lifetime.calendar_expires_at}.",
            detail={"grant_id": grant.grant_id},
        )
    if active_compute_used_s >= tail.lifetime.active_compute_cap_s:
        raise GrantError(
            "grant_expired",
            (
                f"Grant {grant.grant_id} exceeded active_compute_cap_s "
                f"({active_compute_used_s:.1f}s >= {tail.lifetime.active_compute_cap_s}s)."
            ),
            detail={"grant_id": grant.grant_id},
        )

    if proof is not None:
        if required_resource is None or not required_actions:
            raise GrantError(
                "grant_malformed",
                "Verifying GrantProofOfPossession requires required_resource and required_actions.",
            )
        pop_ts = parse_utc_iso(proof.timestamp, field_name="proof.timestamp")
        if abs(check_now - pop_ts) > pop_max_skew_s:
            raise GrantError(
                "grant_expired",
                f"Proof-of-possession timestamp skew exceeds {pop_max_skew_s:.0f}s.",
                detail={"grant_id": grant.grant_id},
            )
        pop_bytes = _pop_signing_input(
            grant_id=grant.grant_id,
            tail_signature_b64=tail.signature_b64,
            resource=required_resource,
            actions=required_actions,
            nonce=proof.nonce,
            timestamp=proof.timestamp,
        )
        pop_sig = _b64u_decode(proof.signature_b64, field_name="proof.signature_b64")
        try:
            current_verify_key.verify(pop_sig, pop_bytes)
        except InvalidSignature as exc:
            raise GrantError(
                "grant_invalid_signature",
                "Proof-of-possession Ed25519 signature verification failed.",
                detail={"grant_id": grant.grant_id},
            ) from exc

    if required_resource is not None and required_actions:
        requested = GrantPermission(
            resource=required_resource,
            actions=list(required_actions),
        )
        if not _permission_covered_by(requested, tail.permissions):
            raise GrantError(
                "grant_permission_denied",
                (
                    f"Grant {grant.grant_id} does not permit "
                    f"({required_resource}, {list(required_actions)})."
                ),
                detail={"grant_id": grant.grant_id, "resource": required_resource},
            )

    return VerifiedGrant(
        grant_id=grant.grant_id,
        accountable=grant.accountable,
        issuer_id=grant.issuer_id,
        issuer_public_key_b64=grant.issuer_public_key_b64,
        target_site=grant.target_site,
        epoch=tail.epoch,
        depth=len(grant.blocks) - 1,
        effective_slots=tail.holder_slots,
        effective_permissions=tuple(tail.permissions),
        effective_budget=tail.budget,
        effective_lifetime=tail.lifetime,
        calendar_expires_at_s=cal_exp_s,
        remaining_delegation_depth=tail.max_delegation_depth,
        tail_public_key_b64=tail.next_public_key_b64,
        tail_signature_b64=tail.signature_b64,
    )
