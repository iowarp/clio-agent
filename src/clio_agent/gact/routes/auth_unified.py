"""Unified HTTP routes for CLIO's centralized sign-in and status protocol.

One surface (``/v1/auth/subjects/*``) covers every sign-in in CLIO — model
providers, data-source accounts, Obsidian, S3, and MCP servers — with one
lifecycle state machine, one data-access guard, one SecretStore, and live SSE
status updates via ``auth.status.changed``.
"""

from __future__ import annotations

from typing import Any, cast

from fastapi import FastAPI, HTTPException, Query

from clio_agent.auth.engine import get_auth_engine
from clio_agent.auth.types import (
    AuthDomain,
    AuthError,
    AuthMutationBlockedError,
)
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


def _raise_http(exc: AuthError) -> HTTPException:
    detail = ErrorEnvelope(
        error=ErrorInfo(
            error=exc.error_code,
            message=exc.message,
            recoverable=exc.recoverable,
        )
    ).model_dump(exclude_none=True)
    if isinstance(exc, AuthMutationBlockedError) and exc.active_sessions:
        detail["active_sessions"] = list(exc.active_sessions)
    return HTTPException(status_code=exc.status_code, detail=detail)


def register_auth_unified_routes(app: FastAPI) -> None:
    """Register ``/v1/auth/subjects/*`` routes on ``app``."""

    @app.get("/v1/auth/subjects")
    async def list_auth_subjects(
        domain: str | None = Query(default=None),
        kind: str | None = Query(default=None),
    ) -> dict[str, Any]:
        engine = get_auth_engine(app)
        requested = domain or kind
        valid_domain: AuthDomain | None = None
        if requested in ("model", "storage", "mcp"):
            valid_domain = cast(AuthDomain, requested)
        elif requested:
            raise HTTPException(status_code=400, detail=f"Unknown auth domain: {requested}")
        subjects = engine.list_subjects(domain=valid_domain)
        return {"subjects": [snap.to_wire() for snap in subjects]}

    @app.get("/v1/auth/subjects/{subject_id:path}")
    async def get_auth_subject(subject_id: str) -> dict[str, Any]:
        engine = get_auth_engine(app)
        try:
            snap = engine.get_subject(subject_id)
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return snap.to_wire()

    async def _start_subject(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        engine = get_auth_engine(app)
        payload = body or {}
        try:
            snap = await engine.start_sign_in(
                subject_id,
                method=payload.get("method"),
                redirect_uri=payload.get("redirect_uri") or payload.get("desktop_redirect"),
                force=bool(payload.get("force", False)),
                params=payload,
            )
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return snap.to_wire()

    @app.post("/v1/auth/subjects/{subject_id}/start")
    async def start_auth_subject(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await _start_subject(subject_id, body)

    @app.post("/v1/auth/subjects/{subject_id}/sign-in")
    async def start_auth_sign_in(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await _start_subject(subject_id, body)

    @app.post("/v1/auth/subjects/{subject_id}/complete")
    async def complete_auth_sign_in(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        engine = get_auth_engine(app)
        payload = dict(body or {})
        flow_id = str(payload.pop("flow_id", "") or "")
        await_probe = bool(payload.pop("await_probe", False))
        try:
            snap = await engine.complete_sign_in(
                subject_id,
                flow_id=flow_id,
                input_data=payload,
                await_probe=await_probe,
            )
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return snap.to_wire()

    @app.post("/v1/auth/subjects/{subject_id}/check")
    async def check_auth_subject(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        engine = get_auth_engine(app)
        payload = body or {}
        await_probe = bool(payload.get("await_probe", True))
        force_refresh = bool(payload.get("force_refresh", False))
        try:
            snap = await engine.check_subject(
                subject_id,
                await_probe=await_probe,
                force_refresh=force_refresh,
            )
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return snap.to_wire()

    @app.post("/v1/auth/subjects/{subject_id}/cancel")
    async def cancel_auth_sign_in(
        subject_id: str,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        engine = get_auth_engine(app)
        payload = body or {}
        flow_id = str(payload.get("flow_id") or "")
        try:
            snap = await engine.cancel_sign_in(subject_id, flow_id=flow_id)
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return snap.to_wire()

    @app.post("/v1/auth/subjects/{subject_id}/sign-out")
    async def sign_out_auth_subject(subject_id: str) -> dict[str, Any]:
        engine = get_auth_engine(app)
        try:
            snap = await engine.sign_out(subject_id)
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"subject": snap.to_wire(), "revocation": []}

    @app.post("/v1/auth/subjects/{subject_id}/revoke")
    async def revoke_auth_subject(subject_id: str) -> dict[str, Any]:
        engine = get_auth_engine(app)
        try:
            snap = await engine.sign_out(subject_id)
        except AuthError as exc:
            raise _raise_http(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"subject": snap.to_wire(), "revocation": []}
