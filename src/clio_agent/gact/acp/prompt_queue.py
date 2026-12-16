"""A Code thread's queued prompts, kept in the session mailbox the Agent's composer uses."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException

from clio_agent.gact.acp import engine_state
from clio_agent.gact.acp.types import AcpError, as_mapping
from clio_agent.gact.composer_runtime import session_autostart_suspended
from clio_agent.gact.events import Event
from clio_agent.gact.off_loop import join_off_loop

logger = logging.getLogger(__name__)


def _log_bg(sid: str, task: Any) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning(
            "code_background_turn_failed session_id=%s reason=%s",
            sid,
            getattr(exc, "reason", "") or type(exc).__name__,
        )


def _text(row: dict[str, Any]) -> str:
    parts = row["parts"]
    if any(part.get("type") != "text" for part in parts):
        from clio_agent.gact.routes.code_git import _error_http

        raise _error_http(422, "code_prompt_text_only", "A coding engine takes text prompts.")
    return "\n\n".join(str(part.get("text") or "") for part in parts).strip()


async def promote(
    app: Any, sid: str, identity: str, revision: int, *, automatic: bool = False
) -> dict[str, Any]:
    """Deliver one queued prompt to the thread's engine, then take it off the queue."""
    from clio_agent.gact.routes import code_git, code_sessions, mailbox  # noqa: PLC0415

    history, supervisor = app.state.task_history, app.state.acp_supervisor

    def read() -> dict[str, Any]:
        with history.serialized():
            item = next((r for r in mailbox.queued(app, sid) if r.id == identity), None)
            if item is None or item.revision != revision:
                raise HTTPException(status_code=409, detail="Queued message revision changed")
            return mailbox.wire(app, item)

    row = await history.io.run(read)
    text, model, handle = _text(row), row["model"] or {}, supervisor._workers.get(sid)
    if not model.get("model_id") and handle is not None:
        model = {"provider_id": handle.provider_id, "model_id": handle.model_id}
    if supervisor.is_active(sid):
        steered = await supervisor.steer(sid, text, input_id=identity)
        if not steered.accepted:
            raise code_git._error_http(409, steered.reason or "steer_rejected", steered.detail)
        acceptance = {
            "delivery": "steer",
            "state": "pending_steer",
            "steer_id": steered.steer_id,
            **({"input_id": steered.input_id} if steered.input_id else {}),
        }
    else:
        await join_off_loop(engine_state.name_from_first_message, app, sid, text)
        try:
            task = supervisor.start_turn(
                sid,
                text,
                provider_id=model.get("provider_id") or None,
                model_id=model.get("model_id") or None,
            )
        except AcpError as exc:
            raise code_sessions._map_acp_error(exc) from exc
        task.add_done_callback(lambda t: _log_bg(sid, t))
        acceptance = {"delivery": "auto", "state": "started"}

    def withdraw() -> None:
        with history.serialized():
            if (cur := history.mail_item(sid, identity)) is not None and cur.revision == revision:
                history.withdraw_mail(sid, identity)

    await history.io.run(withdraw)
    result = {"queued_message_id": identity, "status_code": 202, "acceptance": acceptance}
    app.state.bus.publish(
        Event(
            type="queued_message.promoted",
            session_id=sid,
            payload={**result, "automatic": automatic},
        )
    )
    return result


async def promote_next(app: Any, sid: str) -> None:
    """Start the head of an idle thread's queue, unless the person stopped or paused it."""
    supervisor, session = getattr(app.state, "acp_supervisor", None), app.state.sessions.get(sid)
    handle = supervisor._workers.get(sid) if supervisor is not None else None
    history = getattr(app.state, "task_history", None)
    if (
        supervisor is None
        or session is None
        or history is None
        or session.metadata.get("agent_paused")
        or session_autostart_suspended(app, sid)
        or supervisor.is_active(sid)
        or getattr(handle, "user_cancelled", False)
    ):
        return
    from clio_agent.gact.routes import mailbox  # noqa: PLC0415

    pending = await history.io.run(mailbox.queued, app, sid)
    if not pending or (item := pending[0]).delivery == "held":
        return
    try:
        await promote(app, sid, item.id, item.revision, automatic=True)
    except HTTPException as error:
        inner = as_mapping(error.detail).get("error")
        if as_mapping(inner).get("error") == "run_locked":
            return
        if await history.io.run(mailbox.hold, app, sid, item, error):
            payload = {
                "queued_message_id": item.id,
                "cause": {"status_code": error.status_code, "detail": error.detail},
                "recoverable": error.status_code >= 500,
            }
            app.state.bus.publish(
                Event(type="queued_message.promotion_failed", session_id=sid, payload=payload)
            )
