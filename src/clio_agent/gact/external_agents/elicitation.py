"""Relay ACP forms and URL confirmations through CLIO's existing Question owner."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import uuid4

from clio_agent.arc.task_types import QuestionDefinition, QuestionReply
from clio_agent.gact import elicitation_schema as es
from clio_agent.gact import unattended
from clio_agent.gact.assignment_anchor import anchor_assignment
from clio_agent.gact.elicitation_config import trusted_origins
from clio_agent.gact.events import Event
from clio_agent.gact.external_agents.types import as_mapping


async def relay_elicitation(
    app: Any, sid: str, params: Mapping[str, Any], stopped: asyncio.Event
) -> dict[str, Any]:
    """Wait for the person's actual answer, retiring the Question when the peer leaves."""
    mode = str(params.get("mode") or "form")
    message = str(params.get("message") or "").strip()
    eid = str(params.get("elicitationId") or "")
    tid = str(params.get("toolCallId") or "")
    invocation = uuid4().hex
    handle = f"task_{invocation}"
    history = app.state.task_history

    def done(action: str, reason: str) -> dict[str, Any]:
        app.state.bus.publish(
            Event(
                type="external_agent.elicitation",
                session_id=sid,
                payload={
                    "mode": mode,
                    "action": action,
                    "reason": reason,
                    "elicitation_id": eid,
                    "tool_call_id": tid,
                    "question_id": handle,
                },
            )
        )
        return {"action": action}

    if mode not in ("form", "url") or not message:
        return done("decline", "elicitation_invalid_request")
    if unattended.is_unattended(app, sid):
        return done("decline", unattended.REASON_NO_PERSON)
    correlation = {
        "request_id": eid or tid or invocation,
        "namespace": "acp",
        "tool_name": tid or "acp:elicitation",
        "invocation_id": invocation,
        "forwarded_from_session": sid,
    }
    meta = es.namespaced_meta(params.get("_meta"))
    definition: dict[str, Any] = {"prompt": message, "source": es.ELICITATION_QUESTION_SOURCE}
    fields: list[dict[str, Any]] = []
    if mode == "url":
        url = str(params.get("url") or "").strip()
        problem, trust = es.classify_url_trust(url, trusted_origins())
        if problem:
            return done("decline", problem)
        metadata = es.build_url_metadata(url, **correlation, origin_trust=trust, meta=meta)
        if eid:
            metadata["elicitation"]["elicitation_id"] = eid
        definition["metadata"] = metadata
    else:
        schema = as_mapping(params.get("requestedSchema"))
        form = es.translate_form_schema(schema, meta)
        if form.degrade:
            return done("decline", form.degrade)
        fields = form.fields
        definition.update(
            kind=form.kind,
            options=[o.model_dump(mode="json") for o in form.options],
            requested_schema=schema,
            metadata=es.build_form_metadata(form, **correlation, meta=meta),
        )

    def post() -> Any:
        anchor = anchor_assignment(app, sid, "External agent")
        owner = anchor.owner.model_copy(
            update={"assignment_id": anchor.handle, "parent_handle": anchor.handle}
        )
        app.state.questions.create(
            owner,
            QuestionDefinition.model_validate(definition),
            invocation_id=invocation,
            handle=handle,
        )
        return replace(app.state.conversations.caller(sid), human_action=True)

    def read() -> QuestionReply | None:
        task = history.task_snapshot(handle)
        if task is None or task.raw_status != "answered" or task.result is None:
            return None
        return QuestionReply.model_validate(history.read_content(task.result))

    def retire() -> None:
        with history.serialized():
            task = history.task_snapshot(handle)
            if task is not None and task.terminal_at is None:
                app.state.questions.cancel(handle)
            for item in history.pending_mail(sid):
                if item.handle == handle:
                    history.withdraw_mail(sid, item.id)

    try:
        caller = await history.io.run(post)
        while not stopped.is_set():
            status = await app.state.task_operations.wait(caller, handle, "all", 0.25)
            if not status.get("timed_out"):
                break
        if stopped.is_set():
            return done("cancel", "peer_closed_question")
        reply = await history.io.run(read)
        if reply is None or stopped.is_set():
            return done("cancel", "question_closed")
        if reply.action != "accept":
            return done(
                reply.action, "user_declined" if reply.action == "decline" else "user_cancelled"
            )
        result = done("accept", "user_accepted")
        if mode == "form":
            result["content"] = es.build_form_content(
                fields,
                selected_options=reply.selected_options,
                answer=reply.answer,
                answer_metadata=reply.metadata,
            )
        return result
    finally:
        await asyncio.shield(history.io.run(retire))
