"""Shared live model-catalog probe helper used by all model provider adapters."""

from __future__ import annotations

import logging
from typing import Any

from clio_agent.auth.types import (
    ProbeAuthRejected,
    ProbeExpired,
    ProbeFailed,
    ProbeOutcome,
    ProbeReady,
)
from clio_agent.gact.provider_catalog_snapshot import publish as publish_catalog
from clio_agent.gact.provider_catalog_snapshot import read_catalog

logger = logging.getLogger(__name__)


async def probe_model_targets(
    app: Any,
    target_provider_ids: tuple[str, ...],
    *,
    display_name: str,
) -> ProbeOutcome:
    """Refresh catalog evidence for ``target_provider_ids`` and map to a typed ``ProbeOutcome``.

    Preserves the provider's own verbatim error message when unreachable or rejected,
    and broadcasts ``provider_catalog.refreshed`` globally so every open UI surface
    updates immediately without a reload.
    """
    if not target_provider_ids:
        return ProbeReady()

    import asyncio  # noqa: PLC0415

    primary_id = target_provider_ids[0]
    last_payload: dict[str, Any] | None = None
    records: list[dict[str, Any]] = []

    async def _probe_one(pid: str) -> tuple[str, dict[str, Any] | None, Exception | None]:
        try:
            payload = await read_catalog(app, refresh=True, provider_id=pid)
            return pid, payload, None
        except Exception as exc:  # noqa: BLE001
            return pid, None, exc

    results = await asyncio.gather(*(_probe_one(pid) for pid in target_provider_ids))
    first_exc: Exception | None = None
    for pid, payload, exc in results:
        if exc is not None:
            logger.warning("model_probe_read_failed provider=%s error=%s", pid, exc)
            if first_exc is None:
                first_exc = exc
            continue
        if payload is not None:
            last_payload = payload
            for rec in payload.get("providers") or []:
                if isinstance(rec, dict) and str(rec.get("id")) == pid:
                    records.append(rec)

    if last_payload is not None:
        publish_catalog(app, last_payload)

    if not records:
        if first_exc is not None:
            return ProbeFailed(
                provider_error_text=str(first_exc) or f"Could not reach {display_name}."
            )
        return ProbeFailed(provider_error_text=f"No catalog record returned for {display_name}.")

    ready_records = [
        r
        for r in records
        if str(r.get("health") or r.get("status") or "") == "ready"
        or (str(r.get("auth") or "") == "ok" and str(r.get("connectivity") or "") == "ok")
    ]
    if ready_records:
        total_models = max(len(r.get("models") or []) for r in ready_records)
        primary = next(
            (r for r in ready_records if str(r.get("id")) == primary_id), ready_records[0]
        )
        return ProbeReady(
            models_count=total_models,
            extra={
                "catalog_status": "ready",
                "default_model": str(primary.get("default_model") or ""),
                "endpoint": str(primary.get("endpoint") or ""),
            },
        )

    # Examine the primary record's verbatim failure / auth state.
    primary = next((r for r in records if str(r.get("id")) == primary_id), records[0])
    health = str(primary.get("health") or primary.get("status") or "")
    auth_state = str(primary.get("auth") or "")
    failure_raw = primary.get("failure")
    if isinstance(failure_raw, dict):
        message = str(failure_raw.get("message") or failure_raw.get("reason") or "").strip()
    else:
        message = str(failure_raw or primary.get("status_message") or "").strip()
    lower = message.lower()

    if health == "auth_required" or auth_state in ("missing", "rejected", "expired", "invalid"):
        if auth_state == "expired" or "expired" in lower:
            return ProbeExpired(provider_error_text=message or f"{display_name} session expired.")
        revoked = "revoked" in lower or "invalid_grant" in lower or "reauth" in lower
        return ProbeAuthRejected(
            provider_error_text=message or f"{display_name} rejected the credentials.",
            revoked=revoked,
        )

    return ProbeFailed(
        provider_error_text=message
        or f"Could not verify {display_name} ({health or 'unavailable'})."
    )
