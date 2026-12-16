"""ACP questions and MCP elicitations answered through CLIO's shared question dock."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated, Any, NotRequired, TypedDict
from uuid import uuid4

from anyio import CancelScope
from fastmcp.exceptions import ToolError
from pydantic import Field

from clio_agent.arc.task_types import QuestionDefinition, QuestionReply
from clio_agent.gact import elicitation_schema as es
from clio_agent.gact import unattended
from clio_agent.gact.acp.fleet_call import wait_for_engine, withdraw_mail
from clio_agent.gact.acp.turn_ledger import note_code_event, publish_code_event
from clio_agent.gact.acp.types import as_mapping
from clio_agent.gact.assignment_anchor import anchor_assignment
from clio_agent.gact.elicitation_config import trusted_origins
from clio_agent.gact.question_bundle import normalize_question_bundle

_ELICITATION_POLL_S = 0.25


class Option(TypedDict):
    label: str
    description: NotRequired[str]


class Choice(TypedDict):
    question: str
    options: Annotated[list[Option], Field(min_length=2, max_length=6)]


Questions = Annotated[list[Choice], Field(min_length=1, max_length=20)]


def _retire_question(app: Any, sid: str, handle: str) -> None:
    history = app.state.task_history
    if (task := history.task_snapshot(handle)) is not None and task.terminal_at is None:
        app.state.questions.cancel(handle)
    withdraw_mail(history, sid, handle)


async def _run_question(
    app: Any,
    sid: str,
    title: str,
    defn: QuestionDefinition,
    inv: str,
    handle: str,
    stop: threading.Event,
    *,
    slice_s: float | None = None,
    check_turn: bool = True,
    check_unattended: bool = False,
) -> tuple[str, QuestionReply | None]:
    history = app.state.task_history

    def post() -> Any:
        anchor = anchor_assignment(app, sid, title or "Code")
        owner = anchor.owner.model_copy(
            update={"assignment_id": anchor.handle, "parent_handle": anchor.handle}
        )
        return app.state.questions.create(owner, defn, invocation_id=inv, handle=handle)

    def read() -> tuple[str, QuestionReply | None]:
        if (task := history.task_snapshot(handle)) is None:
            return "missing", None
        if task.raw_status != "answered" or task.result is None:
            return str(task.raw_status or "cancelled"), None
        return "answered", QuestionReply.model_validate(history.read_content(task.result))

    created = await history.io.run(post)
    if created.raw_status == "pending":
        if check_unattended and unattended.is_unattended(app, sid):
            return "unattended", None
        caller = replace(app.state.conversations.caller(sid), human_action=True)
        if not await wait_for_engine(
            app, caller, handle, stop, slice_s=slice_s, check_turn=check_turn
        ):
            return "expired", None
    return await history.io.run(read)


async def ask(app: Any, session: Any, questions: Questions) -> list[dict[str, str]]:
    """Post one atomic bundle; return fx's ordered question/answer pairs, not a task receipt."""
    sid = session.id
    stop = (getattr(app.state, "cancel_events", None) or {}).get(sid)
    if stop is None or stop.is_set():
        raise ToolError("question_turn_not_active")
    items = [
        {"id": f"q{i}", "kind": "choice", "allowFreeform": True, **c}
        for i, c in enumerate(questions, 1)
    ]
    bundle, inv = normalize_question_bundle(items), uuid4().hex
    handle = f"task_{inv}"
    defn = QuestionDefinition(
        prompt=questions[0]["question"],
        source="ask_user_question",
        metadata={"question_bundle": bundle},
    )
    try:
        status, reply = await _run_question(app, sid, session.title, defn, inv, handle, stop)
        if status == "expired":
            raise ToolError("question_engine_wait_expired")
        if status != "answered" or reply is None:
            raise ToolError(f"question_{status}")
        if reply.action != "accept":
            raise ToolError(f"question_{reply.action}")
        vals, pairs = reply.metadata.get("answers"), []
        for item in bundle["questions"]:
            key = item["id"]
            v = vals.get(key) if isinstance(vals, dict) else {"answer": reply.metadata.get(key)}
            if not isinstance(v, dict):
                raise ToolError("question_answer_invalid")
            selected, text = v.get("selected_options", []), v.get("answer", "")
            if not isinstance(selected, list) or not isinstance(text, str):
                raise ToolError("question_answer_invalid")
            option = selected[0] if selected else ""
            if not isinstance(option, str) or len(selected) > 1:
                raise ToolError("question_answer_invalid")
            answer = ": ".join(filter(None, (option, text.strip())))
            pairs.append({"question": item["question"], "answer": answer})
        return pairs
    finally:
        with CancelScope(shield=True):
            await app.state.task_history.io.run(_retire_question, app, sid, handle)


async def relay_elicitation(
    app: Any,
    sid: str,
    params: Mapping[str, Any],
    waits: dict[threading.Event, str] | None = None,
    pending_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Bridge ACP ``elicitation/create`` (form or URL) through CLIO's shared question dock."""
    mode, msg = str(params.get("mode") or "").strip(), str(params.get("message") or "").strip()
    tid, eid = str(params.get("toolCallId") or ""), str(params.get("elicitationId") or "")
    base = {"mode": mode}
    if tid:
        base["tool_call_id"] = tid
    if eid:
        base["elicitation_id"] = eid

    def done(action: str, ev: str, **extra: Any) -> dict[str, Any]:
        publish_code_event(app, sid, f"code.elicitation.{ev}", base, **extra)
        return {"action": action}

    if mode not in ("form", "url") or not msg:
        return done(
            "decline",
            "declined",
            reason="elicitation_unsupported_mode"
            if mode not in ("form", "url")
            else "elicitation_invalid_request",
        )
    st = getattr(app, "state", None)
    history, qs, sess_store = (
        getattr(st, "task_history", None),
        getattr(st, "questions", None),
        getattr(st, "sessions", None),
    )
    session = sess_store.get(sid) if sess_store is not None else None
    if not (history and qs and session):
        return done("decline", "declined", reason="question_dock_unavailable")

    inv, meta = uuid4().hex, es.namespaced_meta(params.get("_meta"))
    qh = f"task_{inv}"
    corr = {
        "request_id": eid or tid or inv,
        "namespace": "acp",
        "tool_name": tid or "acp:elicitation",
        "invocation_id": inv,
        "forwarded_from_session": sid,
    }
    fields: list[dict[str, Any]] = []
    if mode == "url":
        url = str(params.get("url") or "").strip()
        problem, trust = es.classify_url_trust(url, trusted_origins())
        if problem:
            return done("decline", "declined", reason=problem, url=url)
        qmeta = es.build_url_metadata(url, **corr, origin_trust=trust, meta=meta)
        if eid:
            qmeta["elicitation"]["elicitation_id"] = eid
        defn = QuestionDefinition.model_validate(
            {"prompt": msg, "source": es.ELICITATION_QUESTION_SOURCE, "metadata": qmeta}
        )
    else:
        schema = as_mapping(params.get("requestedSchema"))
        tr = es.translate_form_schema(schema, meta)
        if tr.degrade:
            return done("decline", "declined", reason=tr.degrade)
        fields = tr.fields
        defn = QuestionDefinition.model_validate(
            {
                "prompt": msg,
                "kind": tr.kind,
                "options": [option.model_dump(mode="json") for option in tr.options],
                "requested_schema": schema,
                "source": es.ELICITATION_QUESTION_SOURCE,
                "metadata": es.build_form_metadata(tr, **corr, meta=meta),
            }
        )

    stop = threading.Event()
    if waits is not None:
        waits[stop] = ""
    if pending_urls is not None and eid:
        pending_urls[eid] = qh
    try:
        status, reply = await _run_question(
            app,
            sid,
            session.title,
            defn,
            inv,
            qh,
            stop,
            slice_s=_ELICITATION_POLL_S,
            check_turn=False,
            check_unattended=True,
        )
        if status == "unattended":
            return done("decline", "declined", reason=unattended.REASON_NO_PERSON)
        if status != "answered" or reply is None:
            why = (
                "elicitation_wait_expired"
                if status == "expired"
                else ((waits or {}).get(stop) or f"question_{status}")
            )
            return done("cancel", "cancelled", reason=why)
        if reply.action != "accept":
            return (
                done("decline", "declined", reason="user_declined")
                if reply.action == "decline"
                else done("cancel", "cancelled", reason="user_cancelled")
            )
        if mode == "url":
            return done("accept", "accepted", url=str(params.get("url") or ""))
        content = es.build_form_content(
            fields,
            selected_options=reply.selected_options,
            answer=reply.answer,
            answer_metadata=reply.metadata,
        )
        publish_code_event(app, sid, "code.elicitation.accepted", base)
        return {"action": "accept", "content": content}
    except asyncio.CancelledError as err:
        was_wait = stop.is_set()
        stop.set()
        why = (waits or {}).get(stop) or "".join(map(str, err.args)) or "turn_cancelled"
        if was_wait:
            return done("cancel", "cancelled", question_id=qh, reason=why)
        publish_code_event(app, sid, "code.elicitation.cancelled", base, question_id=qh, reason=why)
        raise
    finally:
        if waits is not None:
            waits.pop(stop, None)
        if pending_urls is not None and eid and pending_urls.get(eid) == qh:
            pending_urls.pop(eid, None)
        with CancelScope(shield=True):
            await history.io.run(_retire_question, app, sid, qh)


async def complete_elicitation(app: Any, handle: Any, params: Mapping[str, Any]) -> None:
    """Handle fx's ``elicitation/complete`` notification and retire any open question card."""
    if not (eid := str(params.get("elicitationId") or "").strip()):
        return
    qh = handle.pending_elicitations.pop(eid, "")
    if qh and (history := getattr(getattr(app, "state", None), "task_history", None)) is not None:
        await history.io.run(_retire_question, app, handle.session_id, qh)
    note_code_event(
        app, handle.session_id, "code.elicitation.completed", elicitation_id=eid, matched=bool(qh)
    )
