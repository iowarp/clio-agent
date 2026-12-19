"""GACT HTTP and WebSocket routes for capability grants and the ``clio.issuer.v1`` stream.

Exposes the workstation Grant management surface for ``gact-tui`` and the
bidirectional ``clio.issuer.v1`` WebSocket stream for ``clio-relay``:

- ``GET  /v1/auth/grants``
- ``POST /v1/auth/grants/plan``
- ``POST /v1/auth/grants/approve``
- ``POST /v1/auth/grants/{grant_id}/revoke``
- ``POST /v1/auth/grants/issuer/rpc``
- ``GET  /v1/auth/grants/issuer/events``
- ``WS   /v1/auth/grants/issuer/stream?target_site=<site_id>``
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any, NoReturn

from clio_schemas.grants import (
    GrantBudget,
    GrantLifetime,
    GrantPermission,
    GrantStatus,
    IssueGrantRequest,
    RevokeGrantRequest,
    SlotRange,
)
from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketDisconnect

from clio_agent.gact.auth import (
    has_valid_bearer,
    is_loopback_address,
    peer_address_from_scope,
)
from clio_agent.gact.grant_material_resolvers import (
    ensure_workstation_grant_resolvers_registered,
)
from clio_agent.gact.peer_user import loopback_peer_is_server_user
from clio_agent.grants import (
    GrantError,
    PlacementRequest,
    enforce_remote_forwarding_policy,
    format_utc_iso,
    generate_keypair,
    get_issuer_stream_hub,
    get_local_issuer,
    plan_issuer_placement,
)

logger = logging.getLogger(__name__)


class _PlanGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_site: str = Field(default="local", min_length=1)
    providers: list[str] = Field(min_length=1)
    holders: int = Field(default=1, ge=1)
    calendar_horizon_s: int = Field(default=3600, ge=60)
    active_compute_cap_s: int = Field(default=3600, ge=60)
    local_host: bool | None = None
    relay_connected: bool | None = None
    org_hub_reachable: bool = False


class _ApproveGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_site: str = Field(default="local", min_length=1)
    accountable: str = Field(default="person:local", min_length=1)
    approved_by: str | None = Field(default="person:local")
    providers: list[str] = Field(default_factory=list)
    permissions: list[GrantPermission] = Field(default_factory=list)
    holder_slots: SlotRange = Field(default_factory=lambda: SlotRange(start=0, end=1))
    budget: GrantBudget = Field(default_factory=GrantBudget)
    calendar_ttl_s: int = Field(default=14400, ge=60)
    active_compute_cap_s: int = Field(default=3600, ge=60)
    max_delegation_depth: int = Field(default=0, ge=0)
    leaf_public_key_b64: str | None = None
    grant_id: str | None = None


class _RevokeGrantBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="user_revoked")
    revoke_upstream: bool = Field(default=True)


def _http_status_for_grant_error(exc: GrantError) -> int:
    if exc.code in {
        "grant_malformed",
        "grant_slot_violation",
        "grant_attenuation_violation",
        "grant_depth_exceeded",
    }:
        return 400
    if exc.code in {
        "issuer_policy_denied",
        "provider_disallowed",
        "provider_not_supported",
        "provider_holder_limit_exceeded",
        "issuer_placement_unavailable",
        "vault_policy_blocked",
        "grant_invalid_signature",
        "grant_permission_denied",
    }:
        return 403
    if exc.code in {"provider_credential_unavailable", "grant_not_found"}:
        return 404
    if exc.code == "transport_unavailable":
        return 503
    return 409


def _raise_grant_http_error(exc: GrantError) -> NoReturn:
    raise HTTPException(
        status_code=_http_status_for_grant_error(exc),
        detail={"error": exc.to_issuer_error().model_dump(mode="json")},
    ) from exc


def _ws_admission_refusal(websocket: WebSocket, app: FastAPI) -> tuple[int, str] | None:
    """Apply the same bearer / same-user loopback admission rule as HTTP routes."""
    expected: str | None = getattr(app.state, "bearer_token", None)
    if expected is not None and has_valid_bearer(websocket.scope, expected):
        return None

    getter = getattr(app.state, "peer_address_getter", peer_address_from_scope)
    loopback = is_loopback_address(getter(websocket.scope))
    if loopback and not getattr(app.state, "loopback_requires_token", False):
        same_user = getattr(app.state, "peer_user_check", loopback_peer_is_server_user)
        if same_user(websocket.scope):
            return None
        return (4401, "Bearer token required for cross-account loopback connection")

    if expected is None:
        return None
    return (4401, "Valid Authorization: Bearer token required")


def register_auth_grants_routes(app: FastAPI) -> None:
    """Register ``/v1/auth/grants*`` management and ``clio.issuer.v1`` stream routes."""
    ensure_workstation_grant_resolvers_registered(get_local_issuer())

    @app.get("/v1/auth/grants")
    async def list_grants(
        include_implicit: bool = False,
        target_site: str | None = None,
        status: GrantStatus | None = None,
    ) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        issuer = hub.local_issuer
        ensure_workstation_grant_resolvers_registered(issuer)
        policy = issuer.store.policy
        summaries = issuer.list_grants(include_implicit=include_implicit)
        if target_site:
            summaries = [s for s in summaries if s.target_site == target_site]
        if status:
            summaries = [s for s in summaries if s.status == status]
        return {
            "issuer_id": issuer.issuer_id,
            "issuer_public_key_b64": issuer.root_public_key_b64,
            "epoch": issuer.epoch,
            "connected_sites": hub.connected_sites(),
            "pending_approvals": hub.list_pending_approvals(),
            "policy": {
                "allow_remote_grant_forwarding": policy.allow_remote_grant_forwarding,
                "allowed_issuer_locations": list(policy.allowed_issuer_locations),
                "max_remote_grant_ttl_s": policy.max_remote_grant_ttl_s,
                "policy_locked": issuer.store.posture().policy_locked,
            },
            "grants": [s.model_dump(mode="json") for s in summaries],
        }

    @app.get("/v1/auth/grants/pending")
    async def list_pending_grant_approvals() -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        return {"pending_approvals": hub.list_pending_approvals()}

    @app.post("/v1/auth/grants/pending/{request_id}/deny")
    async def deny_pending_grant_approval(request_id: str) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        ok = hub.resolve_pending_approval(request_id, status="denied")
        if not ok:
            raise HTTPException(status_code=404, detail="Pending grant approval not found.")
        return {"request_id": request_id, "status": "denied"}

    @app.post("/v1/auth/grants/plan")
    async def plan_grant(body: _PlanGrantRequest) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        issuer = hub.local_issuer
        is_local = body.local_host if body.local_host is not None else (body.target_site == "local")
        relay_ok = (
            body.relay_connected
            if body.relay_connected is not None
            else (not is_local and (body.target_site in hub.connected_sites() or True))
        )
        available: list[Any] = []
        if is_local:
            available.append("in_process_local")
        else:
            if relay_ok:
                available.append("laptop_relay")
            if body.org_hub_reachable:
                available.append("org_hub")
        req = PlacementRequest(
            providers=tuple(body.providers),
            is_local=is_local,
            num_holders=body.holders,
            calendar_ttl_s=body.calendar_horizon_s,
            active_compute_cap_s=body.active_compute_cap_s,
            available_locations=tuple(available),
            policy=issuer.store.policy,
            target_site=body.target_site,
        )
        provider_rows = []
        for pid in body.providers:
            try:
                spec = issuer.catalog.get(pid)
                provider_rows.append(spec.model_dump(mode="json"))
            except GrantError:
                pass
        try:
            decision = plan_issuer_placement(req, catalog=issuer.catalog)
        except GrantError as exc:
            return {
                "allowed": False,
                "issuer_location": None,
                "target_site": body.target_site,
                "providers": provider_rows,
                "error": exc.to_issuer_error().model_dump(mode="json"),
            }
        return {
            "allowed": True,
            "issuer_location": decision.issuer_location,
            "target_site": body.target_site,
            "providers": [s.model_dump(mode="json") for s in decision.provider_specs],
            "error": None,
        }

    @app.post("/v1/auth/grants/approve", status_code=201)
    async def approve_grant(body: _ApproveGrantRequest) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        issuer = hub.local_issuer
        permissions = list(body.permissions)
        if not permissions:
            if not body.providers:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "error": {
                            "code": "grant_malformed",
                            "message": "Provide at least one provider or explicit permission.",
                            "retryable": False,
                            "detail": {},
                        }
                    },
                )
            seen_canonical: set[str] = set()
            for pid in body.providers:
                norm = issuer.catalog.canonical_id(pid)
                if norm and norm not in seen_canonical:
                    seen_canonical.add(norm)
                    permissions.append(
                        GrantPermission(resource=f"{norm}:*", actions=["read", "write"])
                    )

        generated_leaf_priv: str | None = None
        leaf_pub = (body.leaf_public_key_b64 or "").strip()
        if not leaf_pub:
            kp = generate_keypair()
            leaf_pub = kp.public_key_b64
            generated_leaf_priv = kp.private_key_b64

        now = time.time()
        lifetime = GrantLifetime(
            active_compute_cap_s=body.active_compute_cap_s,
            calendar_expires_at=format_utc_iso(now + float(body.calendar_ttl_s)),
        )
        issue_req = IssueGrantRequest(
            accountable=body.accountable,
            approved_by=body.approved_by,
            target_site=body.target_site,
            permissions=permissions,
            holder_slots=body.holder_slots,
            budget=body.budget,
            lifetime=lifetime,
            epoch=issuer.epoch,
            max_delegation_depth=body.max_delegation_depth,
            leaf_public_key_b64=leaf_pub,
            grant_id=body.grant_id,
        )
        try:
            if body.target_site != "local":
                enforce_remote_forwarding_policy(issuer.store.policy)
            resp = issuer.issue(
                issue_req,
                explicit_providers=tuple(body.providers) if body.providers else None,
            )
        except GrantError as exc:
            _raise_grant_http_error(exc)

        out: dict[str, Any] = resp.model_dump(mode="json")
        if generated_leaf_priv is not None:
            out["leaf_private_key_b64"] = generated_leaf_priv
            if body.target_site != "local":
                hub.cache_approved_bundle(
                    resp.grant.grant_id,
                    grant=resp.grant,
                    leaf_private_key_b64=generated_leaf_priv,
                    target_site=body.target_site,
                )
        approved_providers = list(resp.summary.providers) if resp.summary else list(body.providers)
        hub.resolve_matching_pending_approval(
            target_site=body.target_site,
            providers=approved_providers,
            grant_id=resp.grant.grant_id,
        )
        return out

    @app.post("/v1/auth/grants/{grant_id}/bootstrap")
    async def bootstrap_grant(grant_id: str, ttl_s: float = 300.0) -> dict[str, Any]:
        """Convert a cached approved remote grant bundle into a single-use RAM bootstrap token.

        Keeps the ephemeral Ed25519 leaf key strictly in workstation RAM until a remote job
        or agent redeems ``claim_bootstrap`` once over ``clio-relay``'s ``0600`` Unix socket.
        """
        hub = get_issuer_stream_hub()
        bundle = hub.pop_approved_bundle(grant_id)
        if bundle is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "bootstrap_unavailable",
                    "message": (f"No unconsumed remote grant bundle is available for {grant_id}."),
                },
            )
        target_site = str(bundle.get("target_site") or "")
        bounded_ttl = max(30.0, min(float(ttl_s), 900.0))
        token = hub.register_bootstrap_bundle(
            target_site=target_site,
            bundle=bundle,
            ttl_s=bounded_ttl,
        )
        return {
            "grant_id": grant_id,
            "target_site": target_site,
            "bootstrap_token": token,
            "ttl_s": bounded_ttl,
        }

    @app.post("/v1/auth/grants/{grant_id}/revoke")
    async def revoke_grant(
        grant_id: str,
        body: _RevokeGrantBody | None = None,
    ) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        issuer = hub.local_issuer
        payload = body or _RevokeGrantBody()
        resp = issuer.revoke(
            RevokeGrantRequest(
                grant_id=grant_id,
                reason=payload.reason,
                revoke_upstream=payload.revoke_upstream,
            )
        )
        summary = issuer.get_grant_summary(grant_id)
        out = resp.model_dump(mode="json")
        out["summary"] = summary.model_dump(mode="json") if summary is not None else None
        out["notified_sites"] = hub.connected_sites()
        return out

    @app.post("/v1/auth/grants/issuer/rpc")
    async def issuer_rpc(
        frame: dict[str, Any],
        target_site: str | None = None,
    ) -> dict[str, Any]:
        hub = get_issuer_stream_hub()
        ensure_workstation_grant_resolvers_registered(hub.local_issuer)
        return await asyncio.to_thread(
            hub.relay_issuer.handle_raw_frame,
            frame,
            target_site=target_site,
        )

    @app.get("/v1/auth/grants/issuer/events")
    async def issuer_events(
        target_site: str | None = None,
    ) -> StreamingResponse:
        hub = get_issuer_stream_hub()
        loop = asyncio.get_running_loop()
        sub_id, queue = hub.register_async_stream(
            target_site=target_site or "",
            loop=loop,
        )

        async def _stream() -> AsyncIterator[str]:
            try:
                yield f"event: ready\ndata: {json.dumps({'connected_sites': hub.connected_sites()})}\n\n"
                while True:
                    try:
                        frame = await asyncio.wait_for(queue.get(), timeout=20.0)
                        yield f"event: {frame.push_kind or 'push'}\ndata: {frame.model_dump_json()}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                hub.unregister_async_stream(sub_id)

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @app.websocket("/v1/auth/grants/issuer/stream")
    async def issuer_stream(
        websocket: WebSocket,
        target_site: str = "",
    ) -> None:
        refusal = _ws_admission_refusal(websocket, app)
        if refusal is not None:
            await websocket.close(code=refusal[0], reason=refusal[1])
            return

        site = target_site.strip()
        if not site:
            await websocket.close(code=4400, reason="target_site query parameter is required")
            return

        await websocket.accept()
        issuer = get_local_issuer()
        ensure_workstation_grant_resolvers_registered(issuer)
        hub = get_issuer_stream_hub(issuer)
        loop = asyncio.get_running_loop()
        sub_id, push_queue = hub.register_async_stream(target_site=site, loop=loop)
        send_lock = asyncio.Lock()

        async def _send_text(text: str) -> None:
            async with send_lock:
                await websocket.send_text(text)

        async def _push_writer() -> None:
            while True:
                push_frame = await push_queue.get()
                await _send_text(push_frame.model_dump_json())

        writer_task = asyncio.create_task(_push_writer())
        try:
            while True:
                raw_msg = await websocket.receive_text()
                for raw_line in raw_msg.splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    resp_obj = await asyncio.to_thread(
                        hub.relay_issuer.handle_raw_frame,
                        line,
                        target_site=site,
                    )
                    await _send_text(json.dumps(resp_obj, separators=(",", ":")))
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "issuer_stream_closed site=%s error=%s: %s", site, type(exc).__name__, exc
            )
        finally:
            writer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await writer_task
            hub.unregister_async_stream(sub_id)
