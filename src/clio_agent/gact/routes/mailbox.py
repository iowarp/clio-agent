"""Editable future composer items in the same Core session mailbox."""

from __future__ import annotations

import hashlib
from functools import partial
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel

from clio_agent.arc.task_types import CoreReference, MailItem, argument_digest
from clio_agent.gact.context_references import authorize_context_reference_parts_sync
from clio_agent.gact.events import Event
from clio_agent.gact.message_commit import SessionInputBusy, message_commit, require_input_session
from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.session_input import HELD_BY_STOP, HELD_FOR_OWN_TURN
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    MessageBehavior,
    ModelRef,
    PostMessageRequest,
    PostMessageResponse,
    Session,
)
from clio_agent.hooks.prompt_source import PROMPT_KEY
from clio_agent.hooks.user_prompt import Judged


class PromoteRequest(BaseModel):
    """Manual Send now retains the exact accepted item and revision."""

    revision: int
    delivery: str = "auto"


def queued(app: Any, sid: str) -> list[MailItem]:
    """Read only the pending recipient index, without scanning retained history."""
    return sorted(
        (
            item
            for item in app.state.task_history.pending_mail(sid)
            if item.kind == "composer"
            and item.delivery in {"queued", "held"}
            and item.held_reason != HELD_FOR_OWN_TURN
        ),
        key=lambda item: (item.queued_order or 0, item.id),
    )


def _queue_value(app: Any, item: MailItem) -> dict[str, Any]:
    """Decode a retained queue revision, including its promoted-content reference."""
    value = app.state.task_history.read_content(item.content)
    if isinstance(value, dict) and "queue_context" in value:
        value = app.state.task_history.read_content(
            CoreReference.model_validate(value["queue_context"])
        )
    if not isinstance(value, dict) or not isinstance(value.get("request"), dict):
        raise ValueError("The retained queued request is unavailable")
    return value


def wire(app: Any, item: MailItem) -> dict[str, Any]:
    """Project one canonical mailbox revision for the composer UI."""
    value = _queue_value(app, item)
    request = PostMessageRequest.model_validate(value["request"])
    parts = [part.model_dump(mode="json") for part in request.parts]
    if not parts and request.text:
        parts = [{"type": "text", "text": request.text}]
    return {
        "id": item.id,
        "session_id": item.recipient_session,
        "revision": item.revision,
        "position": item.queued_order or 0,
        "created_at": item.created_at,
        "updated_at": value.get("updated_at", item.created_at),
        "parts": parts,
        "promotion_error": value.get("promotion_error"),
        "delivery": item.delivery,
        "metadata": request.metadata,
        "client_message_id": request.client_message_id,
        "idempotency_key": request.idempotency_key,
        "behavior": request.behavior.model_dump(mode="json"),
        "model": request.model.model_dump(mode="json") if request.model is not None else {},
    }


def pending_steers(app: Any, sid: str) -> list[dict[str, Any]]:
    """Project the shipped pending-input view from the sole Core recipient index."""
    rows = []
    history = app.state.task_history
    for item in history.pending_mail(sid):
        if item.kind not in {"human", "composer"} or item.delivery == "queued":
            continue
        if item.delivery == "held" and item.held_reason == HELD_BY_STOP:
            continue  # cancelled by the person: nothing will read it unless they Resume
        content = history.read_content(item.content)
        if not isinstance(content, dict) or "message" not in content:
            continue
        message = Message.model_validate(content["message"])
        rows.append(
            {
                "message_id": item.id,
                "session_id": sid,
                "parts": [part.model_dump(mode="json") for part in message.parts],
                "text": content.get("text", ""),
                "metadata": message.metadata,
                "accepted_at": item.created_at,
                "behavior": MessageBehavior.model_validate(
                    message.metadata.get("behavior", {})
                ).model_dump(mode="json"),
                "model": ModelRef.model_validate(
                    message.metadata.get("effective_model", {})
                ).model_dump(mode="json"),
                "state": "pending",
                "claimed_at": "",
                "consumed_at": "",
                "cancelled_at": "",
            }
        )
    return rows


def _require_available_message_id(
    app: Any, sid: str, message_id: str, *, queue_id: str = ""
) -> None:
    """Reject another accepted input's identity while the Core writer is reserved."""
    history = app.state.task_history
    existing = history.mail_item(sid, message_id)
    collision = existing is not None and existing.id != queue_id
    collision = collision or any(row.id == message_id for row in app.state.messages.get(sid, []))
    collision = collision or any(
        item.id != queue_id and wire(app, item)["client_message_id"] == message_id
        for item in queued(app, sid)
    )
    if collision:
        raise HTTPException(
            status_code=409,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="client_message_id_conflict",
                    message="This message identity already belongs to accepted input.",
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )


def promote(
    app: Any,
    sid: str,
    identity: str,
    revision: int,
    *,
    automatic: bool = False,
    judged: Judged | None = None,
) -> dict[str, Any]:
    """Validate current provider/resources and promote one item without another mailbox.

    ``judged``: what the ``prompt_submit`` hooks made of it. One that is promoted by itself is
    judged as its turn begins.
    """
    from clio_agent.gact.composer_runtime import session_autostart_suspended
    from clio_agent.gact.message_submission import (
        _commit_resource_deliveries,
        _plan_resource_parts,
        _validate_provider_and_payload,
        accepted_message_metadata,
        prepare_references_sync,
    )
    from clio_agent.gact.turn import _start_background_user_turn

    history, owner = app.state.task_history, app.state.conversations
    with history.serialized():
        session = require_input_session(app, sid)
        item = next((item for item in queued(app, sid) if item.id == identity), None)
        if item is None or item.revision != revision:
            raise HTTPException(status_code=409, detail="Queued message revision changed")
        value = history.read_content(item.content)
        request = PostMessageRequest.model_validate(value["request"])
        if judged is not None:
            request = judged.request(request)
        message_id = request.client_message_id or item.id
        _require_available_message_id(app, sid, message_id, queue_id=item.id)
    prepared = prepare_references_sync(app, session, request)
    session, model, text, _images, parts = _validate_provider_and_payload(
        app, app.state.gact_deps, sid, request, prepared=prepared
    )
    parts, deliveries = _plan_resource_parts(
        app, workspace_id=session.workspace_id, message_id=message_id, parts=parts, model=model
    )
    with message_commit(app, sid) as current_session:
        current = next((entry for entry in queued(app, sid) if entry.id == identity), None)
        if current != item:
            raise HTTPException(status_code=409, detail="Queued message changed during preflight")
        _require_available_message_id(app, sid, message_id, queue_id=item.id)
        if current_session.workspace_id != session.workspace_id:
            raise HTTPException(status_code=409, detail="Queued message workspace changed")
        if automatic and (
            session_autostart_suspended(app, sid)
            or current_session.metadata.get("agent_paused")
            or app.state.turn_runner.stop_requested(sid)
        ):
            return {"queued_message_id": item.id, "status": "pending", "suspended": True}
        assignment = history.latest_assignment(sid)
        if assignment is None or assignment.terminal_at is not None:
            assignment = owner._new_assignment(
                sid, text, owner.caller(sid).human_id, predecessor=assignment, invocation_id=item.id
            )
        # Read once, before the turn starts: afterwards the runner is always busy.
        busy = app.state.turn_runner.busy(sid)
        metadata = accepted_message_metadata(request, session, model, parts, busy=busy, app=app)
        if judged is not None:
            metadata[PROMPT_KEY] = judged.to_json()
        message = _start_background_user_turn(
            app,
            sid,
            session,
            text,
            request_parts=parts,
            model_text=prepared.model_text,
            metadata=metadata,
            user_msg_id=message_id,
            mailbox_item=item.model_copy(update={"automatic_promotion": automatic}),
        )
        _commit_resource_deliveries(app, sid, deliveries)
        # The same contract POST /messages returns, so every declared field is on the wire.
        acceptance = PostMessageResponse(
            message_id=message.id,
            accepted_at=message.created_at,
            delivery="steer" if busy else "start",
            state="pending_steer" if busy else "started",
            effective_model=model,
            behavior=request.behavior,
            task_handle=assignment.handle,
        )
        return {
            "queued_message_id": item.id,
            "status_code": 202,
            "acceptance": acceptance.model_dump(mode="json"),
        }


def promote_next(app: Any, sid: str) -> None:
    """Called only by idle admission; independent task wakes never resume a paused queue."""
    from clio_agent.gact.composer_runtime import session_autostart_suspended

    session = app.state.sessions.get(sid)
    if (
        session is None
        or session.metadata.get("agent_paused")
        or session_autostart_suspended(app, sid)
    ):
        return
    pending = queued(app, sid)
    if not pending:
        return
    item = pending[0]
    if item.delivery == "held":
        return
    try:
        promote(app, sid, item.id, item.revision, automatic=True)
    except SessionInputBusy:
        return  # A temporary refusal must not mark a queued item invalid.
    except HTTPException as error:
        history = app.state.task_history
        with app.state.turn_runner.input_commit(sid) as refusal:
            if refusal is not None or app.state.sessions.get(sid) is None:
                return
            value = history.read_content(item.content)
            reason = {"status_code": error.status_code, "detail": error.detail}
            if value.get("promotion_error") == reason:
                return
            content = history.write_content(
                sid, {**value, "promotion_error": reason, "updated_at": now()}
            )
            history.update_mail(
                item.model_copy(
                    update={
                        "content": content,
                        "delivery": "queued" if error.status_code >= 500 else "held",
                        "revision": item.revision + 1,
                    }
                ),
                expected_revision=item.revision,
            )


def register_mailbox_routes(app: FastAPI) -> None:
    """Route queue edits through confirmed Core revisions; producers never start turns."""

    def require_session(sid: str) -> Session:
        session = app.state.sessions.get(sid)
        if session is None:
            raise HTTPException(status_code=404, detail="Session unavailable")
        return session

    def reference_scope(session: Session) -> tuple[str, str, str]:
        workspace = app.state.workspaces.get(session.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Workspace unavailable")
        return session.workspace_id, workspace.root_path, workspace.connection_id

    def recheck_scope(sid: str, scope: tuple[str, str, str]) -> None:
        if reference_scope(require_session(sid)) != scope:
            raise HTTPException(status_code=409, detail="Queued message workspace changed")

    @app.get("/v1/sessions/{sid}/pending-steers")
    async def list_pending_steers(sid: str) -> dict[str, Any]:
        require_session(sid)
        return await app.state.task_history.io.run(
            lambda: {"pending_steers": pending_steers(app, sid)}
        )

    @app.get("/v1/sessions/{sid}/message-state")
    async def message_state(sid: str) -> dict[str, Any]:
        require_session(sid)

        def snapshot() -> dict[str, Any]:
            with app.state.task_history.serialized():
                # Capture the cursor first: a concurrent event may be replayed,
                # but no event newer than this snapshot can be silently skipped.
                cursor = app.state.bus.latest_event_id(sid)
                return {
                    "protocol_version": "0.3",
                    "authoritative": True,
                    "session": app.state.sessions.get(sid).to_wire(),
                    "messages": [row.to_wire() for row in app.state.messages.get(sid, [])],
                    "pending_steers": pending_steers(app, sid),
                    "queued_messages": [wire(app, item) for item in queued(app, sid)],
                    "next_cursor": cursor,
                    "dropped_events": app.state.bus.dropped_total(sid),
                }

        return await app.state.task_history.io.run(snapshot)

    @app.delete("/v1/sessions/{sid}/pending-steers/{message_id}")
    async def cancel_pending_steer(sid: str, message_id: str) -> dict[str, str]:
        require_session(sid)

        def withdraw() -> None:
            history = app.state.task_history
            with message_commit(app, sid):
                item = history.mail_item(sid, message_id)
                if item is None or item.kind not in {"human", "composer"}:
                    raise HTTPException(status_code=404, detail="Pending steer not found")
                if history.mail_withdrawn(sid, message_id):
                    state = "cancelled"
                elif message_id in history.acknowledged_notifications(sid):
                    state = "consumed"
                else:
                    state = "pending"
                if state != "pending":
                    raise HTTPException(
                        status_code=409, detail={"error": "steer_already_settled", "state": state}
                    )
                if item.delivery == "queued":
                    raise HTTPException(status_code=404, detail="Pending steer not found")
                history.withdraw_mail(sid, message_id)
                messages = [row for row in app.state.messages.get(sid, []) if row.id != message_id]
                app.state.gact_deps.replace_session_messages(app, sid, messages)
                app.state.sessions.update(sid, message_count=conversation_count(messages))
                for event_type in ("message.cancelled", "pending_steer.cancelled"):
                    app.state.bus.publish(Event(type=event_type, session_id=sid, payload=payload))

        payload = {"message_id": message_id, "session_id": sid}
        await app.state.task_history.io.run(withdraw)
        return payload

    @app.get("/v1/sessions/{sid}/queued-messages")
    async def list_queued(sid: str) -> dict[str, Any]:
        require_session(sid)
        return await app.state.task_history.io.run(
            lambda: {"queued_messages": [wire(app, item) for item in queued(app, sid)]}
        )

    @app.post("/v1/sessions/{sid}/queued-messages", status_code=201)
    async def create(sid: str, body: PostMessageRequest) -> dict[str, Any]:
        require_session(sid)
        history = app.state.task_history
        if body.metadata.get("answers_question_id"):
            raise HTTPException(422, "Submit Question answers through the Question answer control")
        key = body.idempotency_key or body.client_message_id
        identity = (
            "queued_" + hashlib.sha256((sid + "\0" + key).encode()).hexdigest()
            if key
            else "queued_" + uuid4().hex
        )
        submitted = body.model_dump(mode="json")
        digest = argument_digest(submitted)

        def existing() -> dict[str, Any] | None:
            with message_commit(app, sid):
                item = history.mail_item(sid, identity)
                if item is None:
                    return None
                if not body.idempotency_key:
                    stored = _queue_value(app, item)
                    if "accepted_request" in stored:
                        stored = history.read_content(
                            CoreReference.model_validate(stored["accepted_request"])
                        )
                    matches = (
                        stored.get("submitted_request_digest") == digest
                        if "submitted_request_digest" in stored
                        else stored.get("request") == submitted
                    )
                    if not matches:
                        raise HTTPException(409, "Queue identity was reused with changed content")
                return wire(app, item)

        previous = await history.io.run(existing)
        if previous is not None:
            return previous
        session = require_session(sid)
        scope = reference_scope(session)
        parts = await join_off_loop(
            authorize_context_reference_parts_sync,
            app,
            session,
            list(body.parts),
        )
        prepared = body.model_copy(update={"parts": parts})

        def accept() -> dict[str, Any]:
            with message_commit(app, sid):
                previous = existing()
                if previous is not None:
                    return previous
                recheck_scope(sid, scope)
                if body.client_message_id:
                    _require_available_message_id(app, sid, body.client_message_id)
                stamp = now()
                content = history.write_content(
                    sid,
                    {
                        "request": prepared.model_dump(mode="json"),
                        "submitted_request_digest": digest,
                        "updated_at": stamp,
                    },
                )
                item = MailItem(
                    id=identity,
                    recipient_session=sid,
                    kind="composer",
                    content=content,
                    created_at=stamp,
                    sender_human=app.state.human_principal,
                    delivery="queued",
                    queued_order=max(
                        (item.queued_order or 0 for item in queued(app, sid)), default=-1
                    )
                    + 1,
                )
                history.record_mail(item)
                return wire(app, item)

        return await app.state.task_history.io.run(accept)

    @app.post("/v1/sessions/{sid}/queued-messages/reorder")
    async def reorder(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        require_session(sid)

        def apply() -> dict[str, Any]:
            history = app.state.task_history
            with message_commit(app, sid):
                items = {item.id: item for item in queued(app, sid)}
                selected = body.get("items")
                if selected is None:
                    order, revisions = body.get("ordered_ids", []), body.get("revisions", {})
                    if not isinstance(order, list) or not isinstance(revisions, dict):
                        raise HTTPException(422, "Queue order and revisions are malformed")
                    selected = [
                        {"id": identity, "revision": revisions.get(identity)} for identity in order
                    ]
                if not isinstance(selected, list) or any(
                    not isinstance(row, dict) for row in selected
                ):
                    raise HTTPException(422, "Queue order is malformed")
                if (
                    len(selected) != len(items)
                    or {row.get("id") for row in selected} != items.keys()
                ):
                    raise HTTPException(status_code=409, detail="Queue membership changed")
                if any(items[row["id"]].revision != row.get("revision") for row in selected):
                    raise HTTPException(status_code=409, detail="Queue revision changed")
                for position, row in enumerate(selected):
                    item = items[row["id"]]
                    history.update_mail(
                        item.model_copy(
                            update={"queued_order": position, "revision": item.revision + 1}
                        ),
                        expected_revision=item.revision,
                    )
                return {"queued_messages": [wire(app, item) for item in queued(app, sid)]}

        return await app.state.task_history.io.run(apply)

    @app.patch("/v1/sessions/{sid}/queued-messages/{identity}")
    async def edit(sid: str, identity: str, body: dict[str, Any]) -> dict[str, Any]:
        require_session(sid)

        def prepare() -> tuple[MailItem, dict[str, Any], PostMessageRequest]:
            history = app.state.task_history
            with history.serialized():
                item = next((item for item in queued(app, sid) if item.id == identity), None)
                if item is None or item.revision != body.get("revision"):
                    raise HTTPException(status_code=409, detail="Queued message revision changed")
                previous = _queue_value(app, item)
                request = PostMessageRequest.model_validate(
                    {
                        **previous["request"],
                        **{
                            key: value
                            for key, value in body.items()
                            if key in {"parts", "metadata", "behavior", "model", "text"}
                        },
                    }
                )
                return item, previous, request

        item, previous, request = await app.state.task_history.io.run(prepare)
        session = require_session(sid)
        scope = reference_scope(session)
        parts = await join_off_loop(
            authorize_context_reference_parts_sync,
            app,
            session,
            list(request.parts),
        )
        request = request.model_copy(update={"parts": parts})

        def apply() -> dict[str, Any]:
            history = app.state.task_history
            with message_commit(app, sid):
                # A conversation deleted meanwhile is gone (404), not a revision conflict:
                # its erase also removed the queued item (session_erase).
                recheck_scope(sid, scope)
                current = history.mail_item(sid, identity)
                if current is None or current != item or current.revision != body.get("revision"):
                    raise HTTPException(409, "Queued message revision changed")
                content = history.write_content(
                    sid,
                    {
                        "request": request.model_dump(mode="json"),
                        "updated_at": now(),
                        "accepted_request": previous.get(
                            "accepted_request", item.content.model_dump(mode="json")
                        ),
                    },
                )
                edited = history.update_mail(
                    item.model_copy(
                        update={
                            "content": content,
                            "revision": item.revision + 1,
                            "delivery": "queued",
                            "held_reason": "",
                        }
                    ),
                    expected_revision=item.revision,
                )
                return wire(app, edited)

        return await app.state.task_history.io.run(apply)

    @app.delete("/v1/sessions/{sid}/queued-messages/{identity}")
    async def delete(sid: str, identity: str, revision: int) -> Response:
        require_session(sid)

        def apply() -> None:
            with message_commit(app, sid):
                item = next((item for item in queued(app, sid) if item.id == identity), None)
                if item is None or item.revision != revision:
                    raise HTTPException(status_code=409, detail="Queued message revision changed")
                app.state.task_history.withdraw_mail(sid, identity)

        await app.state.task_history.io.run(apply)
        return Response(status_code=204)

    @app.post("/v1/sessions/{sid}/queued-messages/{identity}/promote")
    async def send_now(sid: str, identity: str, body: PromoteRequest) -> dict[str, Any]:
        require_session(sid)
        from clio_agent.gact.message_submission import judge_prompt

        def text() -> str:
            item = next((item for item in queued(app, sid) if item.id == identity), None)
            if item is None or item.revision != body.revision:
                return ""  # ``promote`` says so
            return PostMessageRequest.model_validate(
                _queue_value(app, item)["request"]
            ).extract_text()

        io = app.state.task_history.io
        judged = await judge_prompt(app, sid, await io.run(text))
        return await io.run(partial(promote, judged=judged), app, sid, identity, body.revision)
