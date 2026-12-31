"""Single acceptance path for starting turns and steering active turns."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException

from clio.hooks.words import PromptSource
from clio_agent.gact import run_trace
from clio_agent.gact.a2ui_capabilities import (
    A2UICapabilitiesError,
    apply_client_metadata_guards,
    normalize_message_renderer_metadata,
)
from clio_agent.gact.agents import typed_output
from clio_agent.gact.claude_code_auth_reprobe import reprobe_for_message
from clio_agent.gact.context_reference_delivery import (
    context_reference_deliveries,
    enrich_with_context_references,
)
from clio_agent.gact.context_references import authorize_context_reference_parts_sync
from clio_agent.gact.events import Event
from clio_agent.gact.human_controls import relay_confirmed_human_input
from clio_agent.gact.message_commit import message_commit, require_input_session
from clio_agent.gact.message_submission_errors import (
    a2ui_client_metadata_error as _a2ui_client_metadata_error,
)
from clio_agent.gact.message_submission_errors import (
    bootstrap_syncing as _bootstrap_syncing,
)
from clio_agent.gact.messaging import _user_message_parts, raise_on_reserved_metadata
from clio_agent.gact.modality_evidence import (
    EVIDENCED_MODALITY_SOURCES,
    image_input_capability,
    live_model_modalities,
)
from clio_agent.gact.model_policy import require_message_model
from clio_agent.gact.parts import Part
from clio_agent.gact.providers.config import (
    _active_lm_supports_vision,
    _bare_provider_kind_error,
    _image_part_error,
    _model_ref_dict,
    _model_ref_is_empty,
    _model_ref_matches_active,
    _removed_transport_error,
    raise_if_deployment_removed,
)
from clio_agent.gact.question_answer_message import (
    QuestionAnswerMessage,
)
from clio_agent.gact.resource_delivery import (
    ResourceDeliveryRecord,
    plan_resource_delivery,
)
from clio_agent.gact.runtime.globals import (
    _ContextFileAccessError,
    _new_message_id,
)
from clio_agent.gact.selected_model_refresh import refresh_for_selected_model
from clio_agent.gact.session_host_agent import ensure_host_agent
from clio_agent.gact.session_model_ref import remember_session_model
from clio_agent.gact.session_store import project_accepted_mail_messages
from clio_agent.gact.thinking_level_guard import raise_if_selection_unusable
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    ModelRef,
    PostMessageRequest,
    PostMessageResponse,
    Session,
)
from clio_agent.hooks._conversation import HookRefused, http_refusal
from clio_agent.hooks.user_prompt import (
    PROMPT_KEY,
    Judged,
    admitted,
    joined,
    typed_of,
)

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


@dataclass(frozen=True)
class PreparedReferences:
    """One submission's reference work, done OFF the event loop.

    Resolving a ``context_ref`` is not cheap bookkeeping: pinning a
    ``workspace_file`` revision digests the whole file, and building the
    model-facing block reads it again, while the evidence kinds fold every
    message part of every session in the workspace. All of that used to run
    inside the async ``POST /messages`` handler, on the loop thread, so one
    reference-carrying submission stalled every other session's SSE stream.

    ``parts`` are the canonical, authorized parts and ``model_text`` is the
    text its turn starts with, before what the references name is added. Acceptance records
    the input; the existing TurnRunner independently admits model execution.
    """

    parts: list[Part]
    model_text: str


def _effective_model(app: FastAPI, deps: "GactDeps") -> ModelRef:
    raw = deps.active_lm_model_ref(app)
    return ModelRef(
        provider_id=str(raw.get("provider_id", "")),
        model_id=str(raw.get("model_id", "")),
        variant=str(raw.get("variant", "")),
    )


def _model_takes_images(app: FastAPI, selected: ModelRef) -> bool:
    """Whether ``selected`` may receive image parts: its own live modalities, or the active
    model's vision when it is the active model (modality_evidence.image_input_capability)."""

    capable, _reason = image_input_capability(app, selected)
    return capable or (_model_ref_matches_active(selected, app) and _active_lm_supports_vision(app))


def request_takes_images(app: FastAPI, session: Session, req: PostMessageRequest) -> bool:
    """Whether ``req`` may carry image parts, by the test admission applies.

    The model is the message's, else the session's, else the active one (as
    ``_selected_model`` picks it). Server-built content (a comment session's overview and
    crops) asks first, so it sends images exactly when admission accepts them and says so
    in its text otherwise (comments ledger FB24).
    """

    from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

    for candidate in (req.model, session.model):
        if candidate is not None and not _model_ref_is_empty(candidate):
            return _model_takes_images(app, ModelRef(**_model_ref_dict(candidate)))
    raw = _active_lm_model_ref(app)
    active = ModelRef(
        provider_id=str(raw.get("provider_id", "")),
        model_id=str(raw.get("model_id", "")),
        variant=str(raw.get("variant", "")),
    )
    return _model_takes_images(app, active)


def _selected_model(
    app: FastAPI,
    deps: "GactDeps",
    session: Session,
    request: PostMessageRequest,
) -> ModelRef:
    """Resolve per-message, then session, then active-default model intent."""

    for candidate in (request.model, session.model):
        if candidate is not None and not _model_ref_is_empty(candidate):
            return ModelRef(**_model_ref_dict(candidate))
    return _effective_model(app, deps)


def _idempotency_key(req: PostMessageRequest) -> str:
    return req.idempotency_key.strip() or req.client_message_id.strip()


def _message_identity(sid: str, req: PostMessageRequest) -> str:
    """The accepted message's id: derived from its idempotency key, else a new id."""
    import hashlib

    key = _idempotency_key(req)
    return (
        "user_" + hashlib.sha256((sid + "\0" + key).encode()).hexdigest()
        if key
        else _new_message_id("user")
    )


def _acceptance_replay(response: PostMessageResponse) -> PostMessageResponse:
    return response.model_copy(update={"idempotent_replay": True})


def _plan_resource_parts(
    app: FastAPI,
    *,
    workspace_id: str,
    message_id: str,
    parts: list[Part],
    model: ModelRef,
) -> tuple[list[Part], list[ResourceDeliveryRecord]]:
    """Attach planned delivery provenance without changing the selected route."""

    planned_parts: list[Part] = []
    deliveries: list[ResourceDeliveryRecord] = []
    for part in parts:
        if part.type != "resource_ref":
            planned_parts.append(part)
            continue
        resource = app.state.resource_store.get(workspace_id, part.resource_id)
        if resource is None:  # guarded by _validate_provider_and_payload
            raise RuntimeError("validated resource disappeared before delivery planning")
        delivery = plan_resource_delivery(
            app,
            resource=resource,
            message_id=message_id,
            model=model,
        )
        if resource.detected_mime.startswith("image/") and delivery.representation != "native":
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="unsupported_resource_modality",
                        message=(
                            "The selected model cannot receive this image resource. "
                            "Choose a model with live-verified image input or remove the image."
                        ),
                        details={
                            "workspace_id": workspace_id,
                            "resource_id": resource.id,
                            "media_type": resource.detected_mime,
                            "provider": model.provider_id,
                            "model": model.model_id,
                            "representation": delivery.representation,
                            "evidence_source": delivery.evidence_source,
                            "recovery_actions": [
                                "choose_image_capable_model",
                                "remove_resource",
                                "retry",
                            ],
                        },
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        deliveries.append(delivery)
        metadata = dict(part.metadata)
        metadata["delivery"] = {
            "representation": delivery.representation,
            "evidence_source": delivery.evidence_source,
            "reason": delivery.reason,
        }
        planned_parts.append(part.model_copy(update={"metadata": metadata}))
    return planned_parts, deliveries


def _commit_resource_deliveries(
    app: FastAPI,
    sid: str,
    deliveries: list[ResourceDeliveryRecord],
) -> None:
    for delivery in deliveries:
        saved = app.state.resource_delivery_store.append(delivery)
        app.state.bus.publish(
            Event(
                type="resource.delivery_resolved",
                session_id=sid,
                payload=saved.model_dump(),
            )
        )


def _apply_a2ui_client_metadata_guards(
    app: FastAPI, sid: str, metadata: Mapping[str, Any] | None
) -> None:
    """Validate + remember A2UI renderer transport metadata (S3 door guard).

    Next to :func:`raise_on_reserved_metadata` (the OTHER client-metadata
    chokepoint) rather than folded into it: these two keys are explicitly
    NOT reserved (a client is meant to send them), so they get their own
    schema-validation + typed-reason path via the shared owner-module guard
    instead of the reject-unknown-key one. Runs once, early, for both a
    fresh ``start`` and a busy-session ``steer`` -- a client's capability
    advertisement is remembered even when the request later 503s for an
    unrelated reason (LM/agent unavailable).
    """

    try:
        apply_client_metadata_guards(app, sid, metadata)
    except A2UICapabilitiesError as exc:
        raise _a2ui_client_metadata_error(exc) from exc


def _validate_provider_and_payload(
    app: FastAPI,
    deps: "GactDeps",
    sid: str,
    req: PostMessageRequest,
    *,
    prepared: PreparedReferences | None = None,
    override_source: str = "per_message",
    unsupported_details: dict[str, Any] | None = None,
) -> tuple[Session, ModelRef, str, list[Part], list[Part]]:
    sess = require_input_session(app, sid)

    raise_on_reserved_metadata(sid, req.metadata)
    _apply_a2ui_client_metadata_guards(app, sid, req.metadata)
    from clio_agent.gact.spotter_quarantine import (  # noqa: PLC0415
        QUARANTINE_MESSAGE,
        QUARANTINE_REASON,
        active_quarantine,
    )

    if active_quarantine(sess) is not None:
        raise HTTPException(
            status_code=409,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error=QUARANTINE_REASON,
                    message=QUARANTINE_MESSAGE,
                    details={"session_id": sid, "recovery_actions": ["lift_spotter_quarantine"]},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )
    lm_status = getattr(app.state, "lm_config_status", {}) or {}
    if lm_status.get("state") == "configuring":
        raise HTTPException(
            status_code=503,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="provider_configuring",
                    message="LM provider configuration is still in progress; retry after it finishes.",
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
    require_message_model(app, req.model, sess.model)
    if app.state.agent is None:
        raise HTTPException(
            status_code=503,
            detail=deps.agent_not_available_error(app, sid).model_dump(exclude_none=True),
        )
    if _bootstrap_sync_in_progress(app, sid):
        raise _bootstrap_syncing(sid)

    selected_model = _selected_model(app, deps, sess, req)
    _source = override_source if req.model is not None else "session"
    bare_kind_error = _bare_provider_kind_error(selected_model, session_id=sid, source=_source)
    if bare_kind_error is not None:
        raise HTTPException(status_code=400, detail=bare_kind_error.model_dump(exclude_none=True))
    removed = _removed_transport_error(selected_model, session_id=sid, source=_source)
    if removed is not None:
        raise HTTPException(status_code=400, detail=removed.model_dump(exclude_none=True))
    raise_if_deployment_removed(app, selected_model, session_id=sid, source=_source)
    # A surrogate chat model or a thinking level the model does not offer: typed 422s.
    raise_if_selection_unusable(app, selected_model, req.behavior.reasoning_effort, sid)
    if not _model_ref_matches_active(selected_model, app):
        # The native LM needs catalog evidence. A peer that owns this exact pin
        # resolves its provider independently at launch and on every resumed turn.
        peers = getattr(app.state, "external_agents", None)
        evidence = live_model_modalities(app, selected_model).evidence
        if evidence not in EVIDENCED_MODALITY_SOURCES and not (
            peers is not None and peers.resolves_session_model(sid, selected_model)
        ):
            envelope = deps.unsupported_model_ref_error(
                session_id=sid,
                source=_source,
                model_ref=selected_model,
                active_model=deps.active_lm_model_ref(app),
            )
            if unsupported_details:
                envelope.error.details.update(unsupported_details)
            raise HTTPException(status_code=501, detail=envelope.model_dump(exclude_none=True))

    text = req.extract_text()
    images = req.image_parts()
    resources = req.resource_parts()
    context_references = [
        part for part in req.parts if part.type in {"context_ref", "comment_session"}
    ]
    # One decision for the selected model (modality_evidence.image_input_capability):
    # known modalities decide, unknown is permitted under a typed reason.
    if images and not _model_takes_images(app, selected_model):
        active_model = deps.active_lm_model_ref(app)
        raise HTTPException(
            status_code=501,
            detail=_image_part_error(
                session_id=sid,
                image_count=len(images),
                provider={
                    "provider_id": selected_model.provider_id,
                    "model_id": selected_model.model_id,
                    "active_model": active_model,
                },
            ).model_dump(exclude_none=True),
        )
    if not text and not images and not resources and not context_references:
        raise HTTPException(
            status_code=400,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="validation_error",
                    message=(
                        "request body carried no recognizable message parts: expected text, image, "
                        "resource_ref, or context_ref"
                    ),
                    details={"session_id": sid},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )
    resolved_parts: list[Part] = []
    # A caller that already authorized off-loop hands the canonical parts in;
    # re-authorizing them here would digest every referenced file a second time
    # (and, for the queued-message promote door, a third).
    request_parts = prepared.parts if prepared is not None else list(req.parts)
    for part in request_parts:
        if part.type != "resource_ref":
            resolved_parts.append(part)
            continue
        resource_id = part.resource_id.strip()
        revision = part.resource_revision.strip()
        if not resource_id or not revision:
            raise HTTPException(
                status_code=400,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_resource_ref",
                        message="resource_ref parts require resource_id and resource_revision",
                        details={"session_id": sid, "resource_id": resource_id},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        record = app.state.resource_store.get(sess.workspace_id, resource_id)
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="resource_not_found",
                        message="resource is not available in this session workspace",
                        details={"session_id": sid, "resource_id": resource_id},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        if str(record.revision) != revision:
            raise HTTPException(
                status_code=409,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="resource_revision_conflict",
                        message="resource reference does not name the current immutable revision",
                        details={
                            "session_id": sid,
                            "resource_id": resource_id,
                            "requested_revision": revision,
                            "current_revision": str(record.revision),
                        },
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        if record.state != "ready":
            raise HTTPException(
                status_code=409,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="resource_not_ready",
                        message="resource must finish upload and validation before submission",
                        details={
                            "session_id": sid,
                            "resource_id": resource_id,
                            "state": record.state,
                        },
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        metadata = dict(part.metadata)
        metadata.update(
            {
                "workspace_id": sess.workspace_id,
                "resource_sha256": record.sha256,
                "resource_detected_mime": record.detected_mime,
            }
        )
        resolved_parts.append(
            part.model_copy(
                update={
                    "name": record.name,
                    "media_type": record.detected_mime,
                    "metadata": metadata,
                }
            )
        )
    if prepared is None:
        resolved_parts = authorize_context_reference_parts_sync(app, sess, resolved_parts)
    return sess, selected_model, text, images, resolved_parts


def _bootstrap_sync_in_progress(app: FastAPI, sid: str) -> bool:
    """Whether a brand-new session still runs on bootstrap-standard while syncing."""

    if app.state.messages.get(sid, []):
        return False
    from clio_agent.gact.agents import resolution as session_resolution  # noqa: PLC0415

    service = session_resolution.plugin_service(app)
    if not getattr(service, "_background_sync_active", False):
        return False
    if getattr(service, "ready_error", None) is not None:
        return False
    try:
        current = session_resolution.session_resolution(app, sid)
    except session_resolution.SessionAgentUnavailable:
        return False
    return service.is_bootstrap_standard(current)


#: How long a new conversation's first message waits for the toolset upgrade before the
#: typed ``agent_bootstrap_syncing`` refusal; under the clients' 30 s request timeout.
TOOLSET_UPGRADE_WAIT_S = 20.0


async def await_toolset_upgrade(app: FastAPI, sid: str) -> None:
    """Hold a new conversation's first message until the marketplace has upgraded it.

    Waits, bounded, for the sync task that started with the server, which also upgrades
    bootstrap sessions. When the sync outlasts the bound, acceptance refuses with the typed
    recoverable 503.
    """

    if not await asyncio.to_thread(_bootstrap_sync_in_progress, app, sid):
        return
    task = getattr(app.state, "plugin_sync_task", None)
    if task is None:
        return
    from clio_agent.gact import first_chat_gate  # noqa: PLC0415

    first_chat_gate.note_first_chat_needs_toolset(app)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TOOLSET_UPGRADE_WAIT_S
    # Polled rather than awaited: the sync task may belong to another loop.
    while not task.done() and loop.time() < deadline:
        await asyncio.sleep(0.1)


def prepare_references_sync(
    app: FastAPI, session: Session, req: PostMessageRequest
) -> PreparedReferences:
    """Authorize this submission's references and build the text its turn starts with.

    What a reference names is read when the message is delivered, once
    (:func:`~clio_agent.gact.context_reference_delivery.enrich_with_context_references`); here it is
    only checked that it can be.

    The whole synchronous, I/O-heavy half of acceptance, in ONE callable so it can
    be handed to a worker thread by :func:`prepare_references`.
    """

    parts = authorize_context_reference_parts_sync(app, session, list(req.parts))
    parts, comments = _expand_comments(app, session, req, parts)
    text = req.extract_text()
    probe = Message(
        id="",
        turn_id="",
        session_id=session.id,
        role="user",
        created_at="",
        updated_at="",
        parts=_user_message_parts(request_parts=parts, user_text=text),
        metadata={},
    )
    _check_references(app, session.id, probe)
    return PreparedReferences(
        parts=parts, model_text=f"{text}\n\n{comments}".strip() if comments else text
    )


def _expand_comments(
    app: FastAPI, session: Session, req: PostMessageRequest, parts: list[Part]
) -> tuple[list[Part], str]:
    """Render attached comment sessions into image parts and model text, or a typed 422."""

    if not any(part.type == "comment_session" for part in parts):
        return parts, ""
    from clio_agent.gact.documents.comment_attachments import (  # noqa: PLC0415
        CommentAttachmentError,
        expand_comment_sessions,
    )

    try:
        return expand_comment_sessions(
            app, session, parts, images=request_takes_images(app, session, req)
        )
    except CommentAttachmentError as exc:
        raise HTTPException(
            status_code=422,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="invalid_comment_session",
                    message=str(exc),
                    details={"session_id": session.id},
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        ) from exc


async def prepare_references(app: FastAPI, sid: str, req: PostMessageRequest) -> PreparedReferences:
    """Off-loop entry point for the async producers (POST /messages, promote)."""

    session = require_input_session(app, sid)
    return await asyncio.to_thread(prepare_references_sync, app, session, req)


def _check_references(app: FastAPI, sid: str, message: Message) -> None:
    """Resolve the references of a message, projecting failures to HTTP."""

    try:
        enrich_with_context_references(app, sid, "", message)
    except _ContextFileAccessError as exc:
        status_code = 409 if exc.error_info.error == "context_ref_stale" else 404
        raise HTTPException(
            status_code=status_code,
            detail=ErrorEnvelope(error=exc.error_info).model_dump(exclude_none=True),
        ) from exc


def accepted_message_metadata(
    req: PostMessageRequest,
    session: Session,
    effective_model: ModelRef,
    parts: list[Part],
    *,
    busy: bool,
    answer: QuestionAnswerMessage | None = None,
    app: FastAPI | None = None,
) -> dict[str, Any]:
    """Build the single canonical metadata shape for Core and UI projections."""

    # An unset reasoning effort is absent, never stored as null.
    # Capabilities are session-level state already remembered in
    # ``_apply_a2ui_client_metadata_guards`` and never stored on individual
    # messages; ``a2uiClientDataModel`` stays separate and normalized per turn.
    metadata = normalize_message_renderer_metadata(app, session.id, req.metadata)
    model_selection_source = (
        "per_message"
        if req.model is not None and not _model_ref_is_empty(req.model)
        else "session"
        if not _model_ref_is_empty(session.model)
        else "global_active"
    )
    metadata.update(
        {
            "delivery": "steer" if busy else "start",
            "behavior": req.behavior.model_dump(exclude_none=True),
            "client_message_id": req.client_message_id,
            "effective_model": effective_model.model_dump(),
            **typed_output.request_metadata(req),
            **({run_trace.TRACEPARENT_KEY: req.traceparent} if req.traceparent else {}),
        }
    )
    reference_deliveries = context_reference_deliveries(parts)
    if reference_deliveries:
        metadata["context_reference_deliveries"] = reference_deliveries
    if model_selection_source != "global_active":
        metadata["model_selection_source"] = model_selection_source
    if answer is not None:  # server-owned: set after the reserved-key check, never client
        metadata.update(answer.metadata)
    if busy:
        metadata["pending_steer"] = True
    return metadata


def open_assignment(owner: Any, sid: str, text: str, identity: str) -> Any:
    """The assignment an accepted input belongs to: the open one, or one made for it.

    Called with the task history held (``owner.history.serialized()``), before the input
    itself is recorded, so whoever accepted it can name its run (:mod:`run_clock`).
    """

    assignment = owner.history.latest_assignment(sid)
    if assignment is not None and assignment.terminal_at is None:
        return assignment
    return owner._new_assignment(
        sid,
        text,
        owner.caller(sid).human_id,
        predecessor=assignment,
        invocation_id=identity,
    )


def _has_text(saved: Any) -> bool:
    return isinstance(saved, dict) and isinstance(saved.get("text"), str)


def accept_message(
    app: FastAPI,
    deps: "GactDeps",
    sid: str,
    req: PostMessageRequest,
    *,
    prepared: PreparedReferences | None = None,
    internal_model_text: str | None = None,
    server_metadata: dict[str, Any] | None = None,
) -> tuple[PostMessageResponse, int]:
    """Validate and confirm one Core mailbox input, regardless of current activity."""

    from clio_agent.gact.turn import _start_background_user_turn

    owner = getattr(app.state, "conversations", None)
    if owner is None:
        raise HTTPException(status_code=503, detail="Core conversation runtime is not ready")
    if prepared is None:
        source_session = require_input_session(app, sid)
        prepared = prepare_references_sync(app, source_session, req)
    if internal_model_text is not None:
        prepared = replace(prepared, model_text=internal_model_text)
    session, selected, text, _images, parts = _validate_provider_and_payload(
        app, deps, sid, req, prepared=prepared
    )
    identity = _message_identity(sid, req)
    with message_commit(app, sid):
        previous = next(
            (row for row in app.state.messages.get(sid, []) if row.id == identity), None
        )
        accepted = owner.history.mail_item(sid, identity)
        if accepted is not None:
            saved = owner.history.read_content(accepted.content)
            typed = typed_of(saved.get("metadata"), saved["text"]) if _has_text(saved) else None
            if typed != typed_of(server_metadata, text):
                raise HTTPException(
                    status_code=409, detail="Message identity was reused with changed content"
                )
            retained = (
                Message.model_validate(saved["message"]) if saved.get("message") else previous
            )
            if retained is None or retained.id != identity or retained.session_id != sid:
                raise HTTPException(
                    status_code=409, detail="Accepted message identity is unavailable"
                )
            if not owner.history.mail_withdrawn(
                sid, identity
            ) and identity not in owner.history.acknowledged_notifications(sid):
                project_accepted_mail_messages(app, owner.history, sid, (accepted,))
            original_handle = saved.get("assignment_id")
            if original_handle is None and accepted.admission is not None:
                original_handle = accepted.admission.assignment_id
            if original_handle is not None and not isinstance(original_handle, str):
                raise ValueError("Retained acceptance assignment identity is invalid")
            original_delivery: Literal["steer", "start"] = (
                "steer" if retained.metadata.get("delivery") == "steer" else "start"
            )
            relay_confirmed_human_input(owner.history, accepted)
            return PostMessageResponse(
                message_id=identity,
                accepted_at=retained.created_at,
                delivery=original_delivery,
                state="pending_steer" if original_delivery == "steer" else "started",
                effective_model=ModelRef.model_validate(
                    retained.metadata.get("effective_model", {})
                ),
                behavior=type(req.behavior).model_validate(retained.metadata.get("behavior", {})),
                idempotent_replay=True,
                task_handle=original_handle,
            ), 200
        if previous is not None:
            raise HTTPException(
                status_code=409,
                detail="Message identity belongs to retained history without a confirmed acceptance",
            )
        parts, deliveries = _plan_resource_parts(
            app, workspace_id=session.workspace_id, message_id=identity, parts=parts, model=selected
        )
        reservation = app.state.turn_runner.handle(sid)
        busy = reservation is not None
        # Idle admission reserves the slot before checking pending input. That
        # empty reservation is not model execution: an ordinary human send must
        # still release a future queue paused by Stop. Keep the reservation and
        # normal busy routing; no second segment is admitted here.
        idle_reservation = reservation is not None and not reservation.turn_id
        if (not busy or idle_reservation) and req.delivery != "steer":
            from clio_agent.gact.composer_runtime import resume_session_composer_autostart

            resume_session_composer_autostart(app, sid)
        assignment = open_assignment(owner, sid, text, identity)
        metadata = accepted_message_metadata(req, session, selected, parts, busy=busy, app=app)
        metadata.update(server_metadata or {})
        message = _start_background_user_turn(
            app,
            sid,
            session,
            text,
            request_parts=parts,
            model_text=prepared.model_text,
            metadata=metadata,
            user_msg_id=identity,
        )
        if req.model is not None and not _model_ref_is_empty(req.model):
            current = app.state.sessions.get(sid)
            if current is not None:
                remember_session_model(app, sid, current.model, selected)
        _commit_resource_deliveries(app, sid, deliveries)
        return PostMessageResponse(
            message_id=message.id,
            accepted_at=message.created_at,
            delivery="steer" if busy else "start",
            state="pending_steer" if busy else "started",
            effective_model=selected,
            behavior=req.behavior,
            task_handle=assignment.handle,
        ), 202


def sent_text(app: FastAPI, sid: str, message_id: str, typed: str) -> str:
    """The text of an accepted message, which a behavior may have made of what was ``typed``."""

    for row in reversed(app.state.messages.get(sid, [])):
        if row.id == message_id:
            return "\n".join(p.text for p in row.parts if p.type == "text" and p.text) or typed
    return typed


def _accepted_before(app: FastAPI, sid: str, req: PostMessageRequest) -> bool:
    """Whether this very message was accepted already: its hooks ran then."""

    history = getattr(app.state, "task_history", None)
    if history is None or not _idempotency_key(req):
        return False
    with history.serialized():
        return history.mail_item(sid, _message_identity(sid, req)) is not None


async def judge_prompt(
    app: FastAPI,
    sid: str,
    text: str,
    *,
    command: bool = False,
    source: PromptSource | None = None,
) -> Judged | None:
    """The hooks on a message before it is accepted, off the event loop.

    Raises:
        HTTPException: 403 ``hook_denied``: a behavior refused it, and nothing was accepted.
    """

    from clio_agent.gact.off_loop import run_off_loop

    if not text:
        return None
    try:
        return await run_off_loop(admitted, app, sid, text, source=source, changeable=not command)
    except HookRefused as refused:
        raise http_refusal(sid, refused) from refused


async def prepare_message_runtime(app: FastAPI, sid: str, req: PostMessageRequest) -> None:
    """Prepare the host and provider evidence before admission of a message or retry."""
    await ensure_host_agent(app, sid, req)
    await await_toolset_upgrade(app, sid)
    await reprobe_for_message(app, sid, req)
    await refresh_for_selected_model(app, sid, req)


async def accept_message_async(
    app: FastAPI,
    deps: "GactDeps",
    sid: str,
    req: PostMessageRequest,
    *,
    internal_model_text: str | None = None,
    server_metadata: dict[str, Any] | None = None,
) -> tuple[PostMessageResponse, int]:
    """Prepare the selected runtime, then validate and confirm input off the application loop.

    The message's ``summon`` parts are checked first (a refusal accepts nothing) and
    recorded on the message; its turn tells the agent what the person asked for
    (:mod:`clio_agent.gact.summon`).
    """
    from clio_agent.gact import summon
    from clio_agent.gact.off_loop import join_off_loop, run_off_loop
    from clio_agent.gact.plugin_update_follow import follow_before_turn

    typed_output.request_metadata(req)  # a schema that cannot be used: a typed 422
    require_input_session(app, sid)
    await run_off_loop(follow_before_turn, app, sid)
    summons = await summon.plan_for_request(app, sid, req)
    await prepare_message_runtime(app, sid, req)
    if not await run_off_loop(_accepted_before, app, sid, req):
        typed = req.extract_text()
        judged = await judge_prompt(
            app,
            sid,
            typed,
            command=bool((server_metadata or {}).get("command")),
            source=PromptSource.parent if (server_metadata or {}).get("fork_note") else None,
        )
        if judged is not None:
            req = judged.request(req)
            if internal_model_text is not None and internal_model_text.startswith(typed):
                internal_model_text = judged.text + internal_model_text[len(typed) :]
            made = judged.to_json()
            # What a command's own hooks said stays: they saw it first.
            earlier = dict((server_metadata or {}).get(PROMPT_KEY) or {})
            server_metadata = {**(server_metadata or {}), PROMPT_KEY: joined(earlier, made)}
    prepared = await prepare_references(app, sid, req)
    if summons:
        server_metadata = {**(server_metadata or {}), summon.SUMMONS_KEY: summons.metadata()}
    return await join_off_loop(
        accept_message,
        app,
        deps,
        sid,
        req,
        prepared=prepared,
        internal_model_text=internal_model_text,
        server_metadata=server_metadata,
    )


__all__ = [
    "PreparedReferences",
    "accept_message",
    "accept_message_async",
    "judge_prompt",
    "open_assignment",
    "prepare_references",
    "prepare_references_sync",
    "sent_text",
]
