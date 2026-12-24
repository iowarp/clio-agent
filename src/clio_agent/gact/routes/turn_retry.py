"""Turn retry routes: list a session's attempts and retry a turn from a message (#333).

A retry is a ``POST /messages`` sibling: it records a :class:`TurnAttempt` and, when
asked to execute, queues the source user message again (with optional notes and an
optional model override gated by the same live-discovery checks as ``POST /messages``).
A2UI actions reuse the same handler through ``app.state.retry_turn_action`` so both
share its provenance and gates.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact import context_reference_retry, run_clock, run_trace
from clio_agent.gact.agents.typed_output import repeated_request
from clio_agent.gact.claude_code_auth_reprobe import reprobe_for_message
from clio_agent.gact.events import Event
from clio_agent.gact.message_submission import (
    _apply_a2ui_client_metadata_guards,
    open_assignment,
)
from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.messaging import raise_on_reserved_metadata
from clio_agent.gact.modality_evidence import (
    EVIDENCED_MODALITY_SOURCES,
    live_model_modalities,
)
from clio_agent.gact.model_policy import require_message_model
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.providers.config import (
    _bare_provider_kind_error,
    _model_ref_dict,
    _model_ref_is_empty,
    _model_ref_matches_active,
    _removed_transport_error,
    raise_if_deployment_removed,
)
from clio_agent.gact.runtime.globals import _new_attempt_id, _new_message_id
from clio_agent.gact.runtime.retention import enforce_dict_bound
from clio_agent.gact.selected_model_refresh import refresh_for_selected_model
from clio_agent.gact.session_host_agent import ensure_host_agent
from clio_agent.gact.session_model_ref import remember_session_model
from clio_agent.gact.thinking_level_guard import raise_if_selection_unusable
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    ModelRef,
    PostMessageRequest,
    RetryTurnRequest,
    TurnAttempt,
)

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def register_turn_retry_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register ``GET /v1/sessions/{sid}/attempts`` and the message retry route."""

    def _retry_source_user_message(messages: list[Message], source: Message) -> Message | None:
        if source.role == "user":
            return source
        try:
            source_index = next(idx for idx, msg in enumerate(messages) if msg.id == source.id)
        except StopIteration:
            return None
        for msg in reversed(messages[:source_index]):
            if msg.role == "user":
                return msg
        return None

    @app.get("/v1/sessions/{sid}/attempts")
    async def list_turn_attempts(sid: str) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
            raise session_not_found(sid)
        rows = [a for a in app.state.turn_attempts.values() if a.session_id == sid]
        rows.sort(key=lambda a: a.created_at, reverse=True)
        return {"attempts": [a.model_dump(exclude_none=True) for a in rows]}

    @app.post(
        "/v1/sessions/{sid}/messages/{message_id}/retry",
        response_model=TurnAttempt,
        status_code=202,
    )
    async def retry_turn(sid: str, message_id: str, req: RetryTurnRequest) -> TurnAttempt:
        sess = app.state.sessions.get(sid)
        if sess is None:
            raise session_not_found(sid)
        messages = app.state.messages.get(sid, [])
        source = next((m for m in messages if m.id == message_id), None)
        if source is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"message not found: {message_id}",
                        details={"session_id": sid, "message_id": message_id},
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        # #1057 B2 (BLOCKER): retry is a POST /messages sibling -- reject a
        # smuggled control key in ``req.metadata`` via the shared chokepoint.
        raise_on_reserved_metadata(sid, req.metadata)
        _apply_a2ui_client_metadata_guards(app, sid, req.metadata)
        model_payload = (req.model or ModelRef()).model_dump()
        if req.provider_id:
            model_payload["provider_id"] = req.provider_id
        if req.model_id:
            model_payload["model_id"] = req.model_id
        requested_model = ModelRef(**model_payload)
        explicit_model = None if _model_ref_is_empty(requested_model) else requested_model
        active_model = deps.active_lm_model_ref(app)
        # A retry runs on its explicit override, else the session's pinned model, else global LM.
        turn_model = (
            active_model if _model_ref_is_empty(sess.model) else _model_ref_dict(sess.model)
        )
        selected_model = (
            explicit_model
            if explicit_model is not None
            else ModelRef(
                provider_id=str(turn_model.get("provider_id", "")),
                model_id=str(turn_model.get("model_id", "")),
                variant=str(turn_model.get("variant", "")),
            )
        )
        model_selection_source = (
            "retry"
            if explicit_model is not None
            else "session"
            if not _model_ref_is_empty(sess.model)
            else "global_active"
        )
        model_changed = bool(
            explicit_model is not None
            and (
                explicit_model.provider_id != turn_model.get("provider_id", "")
                or explicit_model.model_id != turn_model.get("model_id", "")
            )
        )
        warning = ""
        if model_changed:
            warning = (
                "Retrying with a different model/provider may recompute provider-side KV "
                "cache, increase time to first token, increase latency/cost, and produce "
                "different tool or reasoning behavior."
            )
        execution_blocked_reason = ""
        source_user = _retry_source_user_message(messages, source)
        if req.execute:
            model_req = PostMessageRequest(model=explicit_model)
            await ensure_host_agent(app, sid, model_req)
            await reprobe_for_message(app, sid, model_req)
            await refresh_for_selected_model(app, sid, model_req)
            lm_status = getattr(app.state, "lm_config_status", {}) or {}
            if lm_status.get("state") == "configuring":
                raise HTTPException(
                    status_code=503,
                    detail=ErrorEnvelope(
                        error=ErrorInfo(
                            error="provider_configuring",
                            message=(
                                "LM provider configuration is still in progress; retry after "
                                "it finishes."
                            ),
                            details={
                                "session_id": sid,
                                "operation_id": lm_status.get("operation_id", ""),
                                "provider": lm_status.get("provider", ""),
                                "model": lm_status.get("model", ""),
                                "recovery_actions": ["wait", "check_lm_provider_status", "retry"],
                            },
                            recoverable=True,
                        )
                    ).model_dump(exclude_none=True),
                )
            require_message_model(app, explicit_model, sess.model)
            if app.state.agent is None:
                raise HTTPException(
                    status_code=503,
                    detail=deps.agent_not_available_error(app, sid).model_dump(exclude_none=True),
                )
            if not context_reference_retry.retryable_user_message(source_user):
                execution_blocked_reason = "source_user_message_not_found"
            else:
                # Re-read active_model after ensure_host_agent / refresh_for_selected_model.
                active_model = deps.active_lm_model_ref(app)
                if explicit_model is None and _model_ref_is_empty(sess.model):
                    selected_model = ModelRef(
                        provider_id=str(active_model.get("provider_id", "")),
                        model_id=str(active_model.get("model_id", "")),
                        variant=str(active_model.get("variant", "")),
                    )
                _source = "retry" if explicit_model is not None else "session"
                bare_kind_error = _bare_provider_kind_error(
                    selected_model, session_id=sid, source=_source
                )
                if bare_kind_error is not None:
                    raise HTTPException(
                        status_code=400, detail=bare_kind_error.model_dump(exclude_none=True)
                    )
                removed = _removed_transport_error(selected_model, session_id=sid, source=_source)
                if removed is not None:
                    raise HTTPException(
                        status_code=400, detail=removed.model_dump(exclude_none=True)
                    )
                raise_if_deployment_removed(app, selected_model, session_id=sid, source=_source)
                raise_if_selection_unusable(app, selected_model, None, sid)
                if not _model_ref_matches_active(selected_model, app) and (
                    live_model_modalities(app, selected_model).evidence
                    not in EVIDENCED_MODALITY_SOURCES
                ):
                    envelope = deps.unsupported_model_ref_error(
                        session_id=sid,
                        source=_source,
                        model_ref=selected_model,
                        active_model=active_model,
                    )
                    envelope.error.details.update(
                        {
                            "message_id": message_id,
                            "session_model": turn_model,
                            "notes_present": bool(req.notes.strip()),
                            "warning": warning,
                            "recovery_actions": [
                                "put_global_lm_provider",
                                "retry_without_model_override",
                                "retry_after_provider_switch",
                                "exit",
                            ],
                        }
                    )
                    raise HTTPException(
                        status_code=501,
                        detail=envelope.model_dump(exclude_none=True),
                    )
        # The last turn's release starts a check for pending input, which holds the slot
        # and runs nothing: an idle session must not be refused for it.
        if req.execute and not execution_blocked_reason:
            await app.state.turn_runner.settle_admission(sid)
        # Refuse concurrent retry execution; preserve the attempt's blocked reason.
        if req.execute and not execution_blocked_reason and app.state.turn_runner.busy(sid):
            execution_blocked_reason = "session_busy"
        retry_parts = None
        if req.execute and not execution_blocked_reason and source_user is not None:
            retry_parts = await context_reference_retry.authorize_retry_parts(
                app, sess, source_user, req.notes
            )
        now_iso = datetime.now(timezone.utc).isoformat()
        attempt = TurnAttempt(
            id=_new_attempt_id(),
            session_id=sid,
            source_message_id=message_id,
            status=(
                "queued"
                if req.execute and not execution_blocked_reason
                else ("failed" if req.execute else "recorded")
            ),
            created_at=now_iso,
            updated_at=now_iso,
            notes=req.notes,
            model=requested_model,
            warning=warning,
            metadata={
                **req.metadata,
                "source_message_role": source.role,
                "source_user_message_id": source_user.id if source_user is not None else "",
                "active_model": active_model,
                "effective_model": selected_model.model_dump(),
                "retry_protocol": "queued_for_execution" if req.execute else "recorded_for_replay",
                "execution_blocked_reason": execution_blocked_reason,
            },
        )
        app.state.turn_attempts[attempt.id] = attempt
        if req.execute and not execution_blocked_reason and source_user is not None:
            retry_text = context_reference_retry.retry_user_text(
                context_reference_retry.message_text(source_user), req.notes
            )
            assert retry_parts is not None
            source_id, parts = source_user.id, retry_parts
            repeated = repeated_request(source_user)

            def accept() -> tuple[Message, str]:
                """The retried input, and the assignment its turn works on."""

                owner = app.state.conversations
                identity = _new_message_id("user")
                with owner.history.serialized():
                    assignment = open_assignment(owner, sid, retry_text, identity)
                    accepted = deps.start_background_user_turn(
                        sid,
                        sess,
                        retry_text,
                        metadata={
                            **req.metadata,
                            "effective_model": selected_model.model_dump(),
                            **(
                                {"model_selection_source": model_selection_source}
                                if model_selection_source != "global_active"
                                else {}
                            ),
                            "retry_attempt_id": attempt.id,
                            "retry_source_message_id": message_id,
                            "retry_source_user_message_id": source_id,
                            "retry_notes": req.notes,
                            **repeated,
                            **(
                                {run_trace.TRACEPARENT_KEY: req.traceparent}
                                if req.traceparent
                                else {}
                            ),
                        },
                        prev_status=sess.status,
                        request_parts=parts,
                        supersedes_input=source_id,
                        user_msg_id=identity,
                    )
                    if explicit_model is not None:
                        current = app.state.sessions.get(sid)
                        if current is not None:
                            remember_session_model(app, sid, current.model, selected_model)
                return accepted, assignment.handle

            queued, assignment_handle = await join_off_loop(accept)
            # Without a limit too: an earlier run's must not end or explain this one.
            await run_clock.start(app, sid, assignment_handle, req.timeout_s)
            attempt = attempt.model_copy(
                update={
                    "metadata": {
                        **attempt.metadata,
                        "queued_user_message_id": queued.id,
                    }
                }
            )
            app.state.turn_attempts[attempt.id] = attempt
        enforce_dict_bound(app, app.state.turn_attempts, "turn_attempts", session_id=sid)
        app.state.bus.publish(
            Event(
                type="turn.retry_requested",
                session_id=sid,
                payload=attempt.model_dump(exclude_none=True),
            )
        )
        return attempt

    # A2UI shares REST retry provenance, busy/provider gates and source-user recovery.
    app.state.retry_turn_action = retry_turn
