"""What a session's settings are, changing them, and what a new session would get.

* ``GET /v1/sessions/{sid}/settings``: every setting a session may have, its effective
  value there and its source: ``session``, ``server`` or ``managed`` (an operator's lock).
  ``own`` holds what the session itself sets, which for a mapping is only some of the
  effective entries, and ``fixed_while_running`` the keys that wait for the turn to end.
* ``PATCH /v1/sessions/{sid}/settings``: change them (``{key: value | null}``); answers as
  the read does (:mod:`clio_agent.gact.session_settings_change`).
* ``GET /v1/sessions/{sid}/unattended-answers``: the questions of trust of the session's run
  nobody was there for, and what the setting ``trust.unattended`` answered
  (:mod:`clio_agent.gact.unattended_trust`).
* ``GET /v1/session-settings``: the same keys for a session that sets none of them.

A session gets its first settings when it is created (``settings`` of ``POST /v1/sessions``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact import unattended_trust
from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.session_run_setup import refused_envelope
from clio_agent.gact.session_settings import (
    ELIGIBLE,
    SettingRefused,
    effective_settings,
    server_values,
    session_value,
)
from clio_agent.gact.session_settings_change import (
    SETTING_TURN_RUNNING,
    change_settings,
    fixed_while_running,
)
from clio_agent.gact.unattended import run_root


def register_session_settings_routes(app: FastAPI) -> None:
    """Register the reads and the change."""

    @app.get("/v1/session-settings")
    async def new_session_settings(provider_id: str = "") -> dict[str, Any]:
        """``provider_id`` is the account the session would run on (default: the active
        one), which decides the fast model when nobody chose one."""

        settings = await asyncio.to_thread(server_values, app, account=provider_id)
        return {"settings": settings}

    @app.get("/v1/sessions/{sid}/settings")
    async def session_settings(sid: str) -> dict[str, Any]:
        _known(app, sid)
        return await asyncio.to_thread(_answer, app, sid)

    @app.patch("/v1/sessions/{sid}/settings")
    async def patch_session_settings(sid: str, changes: dict[str, Any]) -> dict[str, Any]:
        """422 for a value that cannot apply, 409 for a key that waits for the turn to end."""

        _known(app, sid)
        try:
            await join_off_loop(change_settings, app, sid, changes)
        except SettingRefused as exc:
            raise HTTPException(
                status_code=409 if exc.code == SETTING_TURN_RUNNING else 422,
                detail=refused_envelope(exc),
            ) from exc
        return await asyncio.to_thread(_answer, app, sid)

    @app.get("/v1/sessions/{sid}/unattended-answers")
    async def unattended_answers(sid: str) -> dict[str, Any]:
        _known(app, sid)
        return {
            "session_id": sid,
            "root_session_id": run_root(app, sid).id,
            "setting": str(await asyncio.to_thread(unattended_trust.setting_of, app, sid)),
            "nobody_there": unattended_trust.nobody_there(app, sid),
            "answers": unattended_trust.answers(app, sid),
        }


def _known(app: FastAPI, sid: str) -> None:
    if app.state.sessions.get(sid) is None:
        raise session_not_found(sid)


def _answer(app: FastAPI, sid: str) -> dict[str, Any]:
    own = {key: session_value(key, session_id=sid, app=app) for key in ELIGIBLE}
    return {
        "session_id": sid,
        "root_session_id": run_root(app, sid).id,
        "settings": effective_settings(app, sid),
        "own": {key: value for key, value in own.items() if value is not None},
        "fixed_while_running": fixed_while_running(),
    }


__all__ = ["register_session_settings_routes"]
