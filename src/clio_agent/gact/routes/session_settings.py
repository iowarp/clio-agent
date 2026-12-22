"""What a session's settings are, and what a new session would get.

* ``GET /v1/sessions/{sid}/settings``: every setting a session may have, its effective
  value there and its source: ``session``, ``server`` or ``managed`` (an operator's lock).
* ``GET /v1/session-settings``: the same keys for a session that sets none of them.

A session gets its settings when it is created (``settings`` of ``POST /v1/sessions``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact.session_settings import effective_settings, server_values
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.unattended import run_root


def register_session_settings_routes(app: FastAPI) -> None:
    """Register both reads."""

    @app.get("/v1/session-settings")
    async def new_session_settings(provider_id: str = "") -> dict[str, Any]:
        """``provider_id`` is the account the session would run on (default: the active
        one), which decides the fast model when nobody chose one."""

        settings = await asyncio.to_thread(server_values, app, account=provider_id)
        return {"settings": settings}

    @app.get("/v1/sessions/{sid}/settings")
    async def session_settings(sid: str) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found", message=f"session not found: {sid}", recoverable=False
                    )
                ).model_dump(exclude_none=True),
            )
        return {
            "session_id": sid,
            "root_session_id": run_root(app, sid).id,
            "settings": await asyncio.to_thread(effective_settings, app, sid),
        }


__all__ = ["register_session_settings_routes"]
