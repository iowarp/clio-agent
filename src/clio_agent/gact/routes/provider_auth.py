"""Thin compatibility shim for ``POST /v1/providers/{provider_id}/auth``.

All provider sign-in, completion, verification, logout, and SSE live-status
semantics live in :mod:`clio_agent.auth.engine` (``/v1/auth/subjects/*``).
This module translates legacy ``POST /v1/providers/{id}/auth`` payloads onto
``AuthEngine`` without any per-provider branching.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from clio_agent.auth.engine import get_auth_engine
from clio_agent.auth.types import AuthError, AuthSubjectKey
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, LMProviderPreset

__all__ = ["handle_auth_action", "supports_logout"]


def _error(
    status_code: int, *, error: str, message: str, recoverable: bool = True
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=error, message=message, recoverable=recoverable)
        ).model_dump(exclude_none=True),
    )


def _subject_id_for_preset(preset: LMProviderPreset) -> str:
    if preset.provider in ("argonne", "codex", "claude_code", "copilot"):
        return f"model:{preset.provider}:default"
    return f"model:{preset.id}:default"


def supports_logout(provider_kind: str) -> bool:
    """Whether ``provider_kind`` supports an explicit sign-out action."""
    return provider_kind in {"argonne", "codex"}


async def handle_auth_action(
    *,
    preset: LMProviderPreset,
    action: str,
    body: dict[str, Any],
    app: Any,
    presets: list[LMProviderPreset],
) -> dict[str, Any]:
    """Translate one legacy ``POST /v1/providers/{id}/auth`` action onto ``AuthEngine``."""
    del presets
    engine = get_auth_engine(app)
    subject_id = _subject_id_for_preset(preset)

    try:
        if action == "start":
            adapter = engine.adapter_for(AuthSubjectKey.parse(subject_id))
            if "api_key" in adapter.spec.methods or "local" in adapter.spec.methods:
                raise _error(
                    405,
                    error="unsupported",
                    message=(
                        f"provider '{preset.id}' uses "
                        f"{'api_key' if preset.requires_api_key else 'no'} auth; "
                        "pass api_key directly to save_api_key or /v1/auth/subjects."
                    ),
                    recoverable=False,
                )
            snap = await engine.start_sign_in(
                subject_id,
                method=body.get("method"),
                force=bool(body.get("force")),
                params=body,
            )
            pf = snap.pending_flow
            out: dict[str, Any] = {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": snap.state,
                "flow_id": pf.flow_id if pf else "",
                "instructions": pf.instructions if pf else "",
            }
            if pf and pf.authorization_url:
                out["browser"] = {
                    "authorization_url": pf.authorization_url,
                    "loopback": pf.loopback,
                }
            if pf and (pf.user_code or pf.verification_url):
                out["device"] = {
                    "user_code": pf.user_code,
                    "verification_url": pf.verification_url,
                    "interval": pf.interval_s,
                }
            return out

        if action == "complete":
            flow_id = str(body.get("flow_id") or "")
            snap = await engine.complete_sign_in(
                subject_id,
                flow_id=flow_id,
                input_data=body,
                await_probe=False,
            )
            return {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": snap.state,
                "is_authenticated": snap.state in ("checking", "ready"),
                "instructions": (
                    f"{snap.display_name} sign-in complete. Checking available models."
                    if snap.state == "checking"
                    else f"Signed in to {snap.display_name}."
                ),
            }

        if action == "status":
            flow_id = str(body.get("flow_id") or "")
            snap = engine.get_subject(subject_id)
            if (
                snap.state == "signing_in"
                and flow_id
                and snap.pending_flow is not None
                and snap.pending_flow.method == "device_code"
            ):
                try:
                    snap = await engine.complete_sign_in(
                        subject_id,
                        flow_id=flow_id,
                        input_data={"poll": True},
                        await_probe=False,
                    )
                except AuthError as exc:
                    return {
                        "provider_id": preset.id,
                        "subject_id": subject_id,
                        "state": "failed",
                        "lifecycle_state": "failed",
                        "reason": exc.message,
                    }
            legacy_state = (
                "complete"
                if snap.state in ("checking", "ready")
                else "pending"
                if snap.state == "signing_in"
                else "failed"
            )
            return {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": legacy_state,
                "lifecycle_state": snap.state,
                "reason": snap.error_message or "",
            }

        if action == "logout":
            adapter = engine.adapter_for(AuthSubjectKey.parse(subject_id))
            if not adapter.spec.supports_sign_out:
                raise _error(
                    405,
                    error="unsupported",
                    message=f"provider '{preset.id}' has no stored sign-in.",
                    recoverable=False,
                )
            snap = await engine.sign_out(subject_id)
            return {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": snap.state,
                "is_authenticated": False,
                "instructions": f"Signed out of {snap.display_name}.",
            }

        if action == "save_api_key":
            if not preset.requires_api_key:
                raise _error(
                    405,
                    error="unsupported",
                    message=f"provider '{preset.id}' does not use an API key.",
                    recoverable=False,
                )
            api_key = str(body.get("api_key") or "").strip()
            snap = await engine.complete_sign_in(
                subject_id,
                input_data={"api_key": api_key, "method": "api_key"},
                await_probe=False,
            )
            return {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": snap.state,
                "is_authenticated": snap.state in ("checking", "ready"),
                "instructions": f"Saved the {preset.label} API key. Checking available models.",
            }

        if action == "clear_api_key":
            if not preset.requires_api_key:
                raise _error(
                    405,
                    error="unsupported",
                    message=f"provider '{preset.id}' does not use an API key.",
                    recoverable=False,
                )
            snap = await engine.sign_out(subject_id)
            return {
                "provider_id": preset.id,
                "subject_id": snap.subject_id,
                "state": snap.state,
                "is_authenticated": snap.state == "ready",
                "instructions": f"Removed the {preset.label} API key.",
            }

        raise _error(
            400,
            error="invalid_action",
            message=f"unknown authentication action: {action}",
            recoverable=False,
        )
    except AuthError as exc:
        raise _error(
            exc.status_code,
            error=exc.error_code,
            message=exc.message,
            recoverable=exc.recoverable,
        ) from exc
