"""New-session creation, defaults and agent resolution."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from clio_agent.connectors.follow import carrying
from clio_agent.gact import run_trust, session_inputs, session_warmup
from clio_agent.gact.agents.resolution import SessionAgentUnavailable
from clio_agent.gact.model_policy import require_model_ref
from clio_agent.gact.off_loop import join_on
from clio_agent.gact.protocol_v3 import project_for_request, session_to_v3
from clio_agent.gact.routes.search_assistant import register_search_assistant_routes
from clio_agent.gact.routes.session_inputs import register_session_inputs_route
from clio_agent.gact.routes.session_settings import register_session_settings_routes
from clio_agent.gact.routes.session_usage import register_session_usage_route
from clio_agent.gact.runtime import bringup_timing
from clio_agent.gact.session_defaults import apply_default_effort
from clio_agent.gact.session_run_setup import (
    FlowRefused,
    accept_inputs,
    flow_refused_envelope,
    inputs_refused_envelope,
    prepare_run,
    record_run_trust,
    refuse_reserved_metadata,
    refused_envelope,
    store_settings,
)
from clio_agent.gact.session_settings import SettingRefused
from clio_agent.gact.spotter_watcher import sync_watcher_for_mode
from clio_agent.gact.types import CreateSessionRequest, ErrorEnvelope, ErrorInfo, Session

if TYPE_CHECKING:
    from clio_agent.gact.sessions import Session as StoredSession


def register_session_creation_route(app: FastAPI) -> None:
    """Register creation only after the selected agent resolves."""
    register_search_assistant_routes(app)
    register_session_usage_route(app)
    register_session_settings_routes(app)
    register_session_inputs_route(app)

    @app.post("/v1/sessions", response_model=Session)
    async def create_session(req: CreateSessionRequest, request: Request) -> Session | JSONResponse:
        wid = req.workspace_id or "ws_default"
        if app.state.workspaces.get(wid) is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"workspace not found: {wid}",
                        details={"workspace_id": wid},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        defaults = app.state.session_defaults.get()
        supplied = req.model_fields_set
        # A default off the list is not refused here: the person may still pick another
        # model for this session, and its first message says so when they do not.
        require_model_ref(req.model, at="session_model")
        refuse_reserved_metadata(req.metadata)
        metadata = dict(req.metadata)
        store_settings(app, req, metadata)
        apply_default_effort(metadata, defaults)  # provenance-stamped starting level
        requested = req.agent.id if req.agent is not None and req.agent.id else ""
        if "model" in supplied:
            model = req.model.model_dump(exclude_none=True) if req.model else None
        elif defaults.provider_id or defaults.model_id:
            model = {"provider_id": defaults.provider_id, "model_id": defaults.model_id}
        else:
            model = None

        conversation_mode = (
            req.conversation_mode
            if "conversation_mode" in supplied and req.conversation_mode is not None
            else defaults.conversation_mode
        )

        def create_for(run: str) -> StoredSession:
            inputs = accept_inputs(app, req, metadata)
            with carrying(inputs.connectors):  # on for this conversation alone
                prepared = prepare_run(
                    app,
                    req,
                    metadata,
                    requested,
                    conversation_mode=conversation_mode,
                    run=run,
                )
            resolution = prepared.resolution
            session_inputs.refuse_not_carried(inputs, resolution)
            if req.external_agent_id:
                from clio_agent.gact.external_agents.binding import (  # noqa: PLC0415
                    PeerUnavailable,
                    peer_binding,
                )

                try:
                    if req.flow is not None:
                        raise ValueError("A peer session cannot also run a flow")
                    metadata["external_agent"] = peer_binding(
                        app,
                        resolution,
                        req.external_agent_id,
                        wid,
                        cwd=str(metadata.get("cwd") or ""),
                    )
                except ValueError as exc:
                    reason = exc.code if isinstance(exc, PeerUnavailable) else "peer_unavailable"
                    raise SessionAgentUnavailable(
                        requested, reason, [{"message": str(exc)}]
                    ) from exc
            sess = app.state.sessions.create(
                workspace_id=wid,
                title=req.title,
                metadata=metadata,
                model=model,
                agent={"id": resolution.agent["id"]},
                mode=req.mode if "mode" in supplied else defaults.mode,
                conversation_mode=conversation_mode,
                edit_mode=req.edit_mode if "edit_mode" in supplied else defaults.edit_mode,
                routing_mode=(
                    req.routing_mode if "routing_mode" in supplied else defaults.routing_mode
                ),
                # A script run approves every permission: nobody is there to ask.
                approval_mode="bypass"
                if req.unattended
                else (req.approval_mode if "approval_mode" in supplied else defaults.approval_mode),
            )
            session_inputs.hold(sess.id, inputs)
            timer = bringup_timing.timer_for_session(app, sess.id)
            timer.start_phase("session.create")
            # Session creation inherits territory and emits no fabricated grant (#979.2).
            sync_watcher_for_mode(app, sess)
            timer.end_phase("session.create")
            record_run_trust(app, sess.id, prepared, run)
            return sess

        def prepare_and_create() -> StoredSession:
            # One off-loop job on the creation executor: each hop through the shared
            # pool waited behind every queued read, which multiplied a flood's delay.
            with run_trust.starting(app) as run:
                return create_for(run)

        try:
            sess = await join_on(creation_executor(app), prepare_and_create)
        except SessionAgentUnavailable as exc:
            raise HTTPException(status_code=422, detail=agent_unavailable_envelope(exc)) from exc
        except FlowRefused as exc:
            raise HTTPException(status_code=422, detail=flow_refused_envelope(exc)) from exc
        except SettingRefused as exc:
            raise HTTPException(status_code=422, detail=refused_envelope(exc)) from exc
        except session_inputs.InputsRefused as exc:
            raise HTTPException(status_code=422, detail=inputs_refused_envelope(exc)) from exc
        # Start the session's servers now, not on its first message.
        session_warmup.start_session_warmup(app, sess.id, trigger="session_created")
        return project_for_request(
            request,
            v3=lambda: JSONResponse(content=session_to_v3(sess), status_code=201),
            v2=lambda: Session(**sess.to_wire()),
        )


#: Workers for session creation; creation is short, so a few keep it off the shared pool.
_CREATION_WORKERS = 4


def creation_executor(app: FastAPI) -> ThreadPoolExecutor:
    """The app's session-creation executor (created on first use, on the loop)."""

    executor = getattr(app.state, "session_creation_executor", None)
    if executor is None:
        executor = ThreadPoolExecutor(_CREATION_WORKERS, thread_name_prefix="gact-session-create")
        app.state.session_creation_executor = executor
    return executor


def close_creation_executor(app: FastAPI) -> None:
    """Stop accepting creations and let the running ones finish (shutdown)."""

    executor = getattr(app.state, "session_creation_executor", None)
    if executor is not None:
        app.state.session_creation_executor = None
        executor.shutdown(wait=False)


def agent_unavailable_envelope(exc: SessionAgentUnavailable) -> dict[str, object]:
    """The 422 body for a session whose agent does not resolve."""

    return ErrorEnvelope(
        error=ErrorInfo(
            error="agent_unavailable",
            message=str(exc),
            details={"agent_ref": exc.ref, "reason": exc.reason, "errors": exc.errors},
            recoverable=True,
        )
    ).model_dump(exclude_none=True)
