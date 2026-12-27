"""What a conversation lacks, and giving an existing one its inputs again.

``POST /v1/session-inputs/missing`` takes the plugins a script names with the names of the
inputs it gives each, and answers with those that are required and neither given nor saved.

``PUT /v1/sessions/{sid}/inputs``:

A script that continues a session, or changes to a model with a key of its own, sends what
``inputs`` of ``POST /v1/sessions`` takes (:mod:`clio_agent.gact.session_inputs`). What is
given joins what the session tree has. The answer names what it holds, never a value.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from clio_agent.gact import session_inputs
from clio_agent.gact.agents.resolution import SessionAgentUnavailable, session_resolution
from clio_agent.gact.session_run_setup import inputs_refused_envelope
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.unattended import run_root


class MissingInputs(BaseModel):
    """The plugins a script names, with the names of the inputs it gives them."""

    plugins: dict[str, session_inputs.PluginNames] = Field(default_factory=dict)


def register_session_inputs_route(app: FastAPI) -> None:
    """Register both routes."""

    def give(root: str, body: session_inputs.SessionInputs) -> dict[str, Any]:
        accepted = session_inputs.accept(app, body)
        metadata = dict(app.state.sessions.get(root).metadata or {})
        before = dict(metadata)
        session_inputs.record(accepted, metadata)
        patch = {key: value for key, value in metadata.items() if before.get(key) != value}
        session_inputs.hold(root, accepted)
        if patch:
            app.state.sessions.update(root, metadata_patch=patch)
        try:
            session_resolution(app, root)  # a connector that is on now brings its server back
        except SessionAgentUnavailable:
            pass  # the next message reports it, typed
        return {"session_id": root, "inputs": dict(metadata.get(session_inputs.KEY) or {})}

    @app.post("/v1/session-inputs/missing")
    async def missing(body: MissingInputs) -> dict[str, Any]:
        try:
            rows = await asyncio.to_thread(session_inputs.missing_inputs, app, body.plugins)
        except session_inputs.InputsRefused as exc:
            raise HTTPException(status_code=422, detail=inputs_refused_envelope(exc)) from exc
        return {"missing": rows}

    @app.put("/v1/sessions/{sid}/inputs")
    async def set_session_inputs(sid: str, body: session_inputs.SessionInputs) -> dict[str, Any]:
        root = run_root(app, sid)
        if root is None:
            error = ErrorInfo(
                error="not_found", message=f"session not found: {sid}", recoverable=False
            )
            raise HTTPException(404, ErrorEnvelope(error=error).model_dump(exclude_none=True))
        try:
            return await asyncio.to_thread(give, root.id, body)
        except session_inputs.InputsRefused as exc:
            raise HTTPException(status_code=422, detail=inputs_refused_envelope(exc)) from exc


__all__ = ["register_session_inputs_route"]
