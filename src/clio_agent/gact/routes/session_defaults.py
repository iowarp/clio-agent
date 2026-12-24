"""Service-owned defaults for newly created agent sessions."""

from __future__ import annotations

from fastapi import FastAPI

from clio_agent.gact.events import Event
from clio_agent.gact.routes.runtime_settings import register_runtime_settings_routes
from clio_agent.gact.session_defaults import (
    SessionDefaults,
    SessionDefaultsResponse,
    UpdateSessionDefaultsRequest,
)
from clio_agent.gact.spotter_availability import register_spotter_routes
from clio_agent.gact.spotter_quarantine import register_quarantine_routes
from clio_agent.policy.model_providers import require_provider


def register_session_defaults_routes(app: FastAPI) -> None:
    """Register read and partial-update routes for session defaults.

    Also registers global runtime preferences, ``GET /v1/spotter/availability`` and
    the SPOTTER quarantine lift.
    The approval-mode pickers
    that choose a session's (or the default) confirmation policy read it to
    disable ``spotter-ai`` with its typed reason before the click.
    """

    register_spotter_routes(app)
    register_quarantine_routes(app)
    register_runtime_settings_routes(app)
    from clio_agent.gact.routes.fleet_settings import register_fleet_settings_routes

    register_fleet_settings_routes(app)
    from clio_agent.gact.routes.tool_settings import register_tool_settings_routes

    register_tool_settings_routes(app)

    def _respond(value: SessionDefaults) -> SessionDefaultsResponse:
        # Typed load/migration facts (a quarantined file, a cleared legacy
        # effort) travel with the defaults instead of living only in a log.
        from clio_agent.gact.agents.resolution import default_agent_ref  # noqa: PLC0415

        return SessionDefaultsResponse(
            **value.model_dump(),
            default_agent_ref=default_agent_ref(app),
            degradations=app.state.session_defaults.degradations,
        )

    @app.get("/v1/session-defaults", response_model=SessionDefaultsResponse)
    async def get_session_defaults() -> SessionDefaultsResponse:
        return _respond(app.state.session_defaults.get())

    @app.patch("/v1/session-defaults", response_model=SessionDefaultsResponse)
    async def patch_session_defaults(req: UpdateSessionDefaultsRequest) -> SessionDefaultsResponse:
        require_provider(req.provider_id or "", at="session_defaults")
        before, value, changed_fields = app.state.session_defaults.apply_patch(req)
        if (
            value.agent_ref != before.agent_ref
            or value.conversation_mode != before.conversation_mode
        ):
            from clio_agent.gact.workspace_warmup import start_launch_warmup  # noqa: PLC0415

            start_launch_warmup(app)  # the new default agent's servers, listed off this request
        if changed_fields:
            bus = getattr(app.state, "bus", None)
            if bus is not None:
                bus.publish(
                    Event(
                        type="session_defaults.updated",
                        session_id="",
                        payload={"changed_fields": changed_fields},
                    )
                )
        return _respond(value)
