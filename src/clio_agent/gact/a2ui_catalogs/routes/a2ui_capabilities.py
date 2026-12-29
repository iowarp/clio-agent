"""GACT 0.3 per-session A2UI capability-negotiation route (S3).

Sibling of ``a2ui_catalogs.py``'s installed/session catalog-discovery routes:
this ONE route surfaces the same negotiation the server itself uses to pick
a catalog (``gact.a2ui_capabilities.select_catalog``) so a client (or a
support tool) can read "what does the agent support here, what has the
client last told us, and what would selection currently resolve to" without
re-deriving it from the raw session metadata.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from clio_agent.gact.a2ui_capabilities import (
    A2UICapabilitiesError,
    active_client_capabilities,
    agent_capabilities,
    clear_client_capabilities,
    select_catalog,
    update_client_capabilities,
)
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


class PutSessionA2UICapabilitiesRequest(BaseModel):
    """Body for ``PUT /v1/sessions/{sid}/a2ui/capabilities``."""

    model_config = ConfigDict(extra="forbid")

    client: Any


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(error=ErrorInfo(error=code, message=message)).model_dump(
            exclude_none=True
        ),
    )


def _capabilities_response(app: FastAPI, sid: str) -> dict[str, Any]:
    client = active_client_capabilities(app, sid)
    # A read of "what would resolve" is not a selection ATTEMPT -- never
    # writes to the S2 ledger (bounded_memory / no-silent-pollution).
    selection = select_catalog(app, sid, record=False)
    return {
        "agent": agent_capabilities(app, sid),
        "client": client.model_dump(mode="json", by_alias=True) if client is not None else None,
        "selection": {
            "catalog_id": selection.catalog_id,
            "reason": selection.reason,
            "client_supported_catalog_ids": list(selection.client_supported_catalog_ids),
            "producible_catalog_ids": list(selection.producible_catalog_ids),
        },
    }


def register_a2ui_capabilities_routes(app: FastAPI) -> None:
    """Register ``GET``/``PUT``/``DELETE /v1/sessions/{sid}/a2ui/capabilities``."""

    @app.get("/v1/sessions/{sid}/a2ui/capabilities")
    async def get_session_a2ui_capabilities(sid: str) -> dict[str, Any]:
        """Return the agent's, the active client's (if live), and the selection."""

        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        return _capabilities_response(app, sid)

    @app.put("/v1/sessions/{sid}/a2ui/capabilities")
    async def put_session_a2ui_capabilities(
        sid: str, body: PutSessionA2UICapabilitiesRequest
    ) -> dict[str, Any]:
        """Negotiate (or clear with ``{"client": null}``) the session's renderer capabilities."""

        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        try:
            update_client_capabilities(app, sid, body.client)
        except A2UICapabilitiesError as exc:
            raise _error(422, exc.reason, str(exc)) from exc
        return _capabilities_response(app, sid)

    @app.delete("/v1/sessions/{sid}/a2ui/capabilities")
    async def delete_session_a2ui_capabilities(sid: str) -> dict[str, Any]:
        """Clear the session's active and persisted renderer capabilities."""

        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")
        clear_client_capabilities(app, sid)
        return _capabilities_response(app, sid)


__all__ = ["register_a2ui_capabilities_routes"]
