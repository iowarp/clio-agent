"""Steer delivery for ACP workers, and the CLIO turns that steers become."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.acp import engine_state, fx_adapter, turn_ledger
from clio_agent.gact.acp.types import AcpError, AcpSteerResult, as_mapping

STYLE_FX = fx_adapter.STYLE_FX
STYLE_SESSION = "_session/steering"
STYLE_NONE = ""

ABSORBED = "absorbed"
NEXT_TURN = "next_turn"
OWN_TURN = "own_turn"
DROPPED = "dropped"
TURN_ENDED = "turn_ended"
REFUSED = "refused"
INVALID = "invalid"
UNTRACKED = "untracked_turn"
FAILED = "failed"
WITHDRAWN = "withdrawn"
_RAN_AS_TURN = frozenset({NEXT_TURN, OWN_TURN})
_RESEND = frozenset({DROPPED, TURN_ENDED})
_DELIVERY = {
    ABSORBED: "absorbed",
    NEXT_TURN: "next_turn",
    OWN_TURN: "next_turn",
    TURN_ENDED: "next_prompt",
    DROPPED: "next_prompt",
    UNTRACKED: "engine_turn",
}

CLIENT_CAPABILITIES: dict[str, Any] = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
    "session": {"notices": {}},
    "elicitation": {"form": {}, "url": {}},
}


def detect_style(init_result: Any) -> str:
    """Return the steering form an engine's ``initialize`` result advertises."""
    if not isinstance(init_result, Mapping):
        return STYLE_NONE
    if style := fx_adapter.steer_style(init_result.get("agentCapabilities")):
        return style
    meta = init_result.get("_meta")
    st = meta.get("steering") if isinstance(meta, Mapping) else None
    return STYLE_SESSION if isinstance(st, Mapping) and st.get("supported") is True else STYLE_NONE


def steer_request(
    style: str, acp_session_id: str, text: str, *, input_id: str = ""
) -> tuple[str, dict[str, Any]]:
    prompt = [{"type": "text", "text": text}]
    if style == STYLE_SESSION:
        return "_session/steering", {
            "sessionId": acp_session_id,
            "prompt": prompt,
            "_meta": {"steering": {"idleBehavior": "promptRequired"}},
        }
    return "session/prompt", {
        "sessionId": acp_session_id,
        "prompt": prompt,
        "_meta": fx_adapter.steer_meta(input_id=input_id),
    }


def classify(msg: Mapping[str, Any], style: str) -> tuple[str, str]:
    if isinstance(err := msg.get("error"), Mapping):
        code = err.get("code")
        outcome = (
            {-32602: INVALID, -32600: REFUSED, -32800: WITHDRAWN}.get(code, FAILED)
            if isinstance(code, int)
            else FAILED
        )
        return outcome, str(err.get("message") or "")
    res = as_mapping(msg.get("result"))
    if style == STYLE_SESSION:
        out = str(res.get("outcome") or "")
        if out == "startedNewTurn":
            return UNTRACKED, "the engine started a turn of its own for this steer"
        return {"injected": ABSORBED, "promptRequired": TURN_ENDED}.get(out, FAILED), out
    deliv = fx_adapter.steer_delivery(res)
    return (str(deliv), "") if deliv in (ABSORBED, NEXT_TURN, DROPPED) else (OWN_TURN, "")


@dataclass
class PendingSteer:
    req_id: int
    text: str
    target_turn: str
    input_id: str = ""
    task: asyncio.Task[Any] | None = None
    taken: bool = False
    outcome: str = ""
    detail: str = ""
    reported: bool = False
    resent: bool = False
    withdrawing: bool = False


async def deliver_steer(
    handle: Any, text: str, window_s: float, *, input_id: str = ""
) -> AcpSteerResult:
    """Send ``text`` as a steer and wait up to ``window_s`` for the engine's immediate answer."""
    method, params = steer_request(
        handle.steer_style, handle.acp_session_id, text, input_id=input_id
    )
    req_id, turn = handle.client.reserve_id(), handle.turn
    pending = PendingSteer(req_id, text, turn.turn_id if turn else "", input_id)
    handle.pending[req_id] = pending
    task = asyncio.create_task(handle.client.request(method, params, timeout=None, req_id=req_id))
    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
    pending.task = task
    await asyncio.wait({task}, timeout=window_s)
    if task.done() and not pending.outcome and (exc := task.exception()) is not None:
        handle.pending.pop(req_id, None)
        if isinstance(exc, AcpError) and exc.reason in ("process_closed", "process_exited"):
            detail = f"{exc.reason}: {exc}"
        else:
            detail = str(exc)
        return AcpSteerResult(
            False, handle.steer_style, detail, reason="steer_failed", input_id=input_id
        )
    if pending.outcome == INVALID:
        raise AcpError(pending.detail or "steer refused", reason="invalid_steer")
    if pending.outcome in (REFUSED, FAILED, WITHDRAWN):
        return AcpSteerResult(
            False,
            handle.steer_style,
            pending.detail,
            reason=f"steer_{pending.outcome}",
            input_id=pending.input_id,
        )
    pending.reported = not pending.outcome
    return AcpSteerResult(
        True,
        _DELIVERY.get(pending.outcome, "steer"),
        steer_id=pending.req_id,
        input_id=pending.input_id,
    )


async def withdraw(handle: Any, req_id: int, window_s: float) -> None:
    """Ask the engine to give back a steer no turn has taken yet."""
    pending = handle.pending.get(req_id) if handle is not None else None
    if pending is None or pending.task is None:
        raise AcpError(f"no open steer {req_id}", reason="steer_not_found")
    if pending.taken or pending.task.done():
        raise AcpError("the engine already took this steer", reason="steer_already_consumed")
    pending.withdrawing = True
    await handle.client.cancel_request(req_id)
    await asyncio.wait({pending.task}, timeout=window_s)
    if pending.outcome != WITHDRAWN:
        pending.withdrawing = False
        why = "steer_already_consumed" if pending.taken else "steer_not_withdrawn"
        raise AcpError("the engine kept this steer", reason=why)


async def route_update(app: Any, handle: Any, params: dict[str, Any]) -> None:
    """Fold a ``session/update`` into the turn it belongs to, opening a steer's turn."""
    update = params.get("update") if isinstance(params.get("update"), Mapping) else params
    if not isinstance(update, Mapping):
        return
    if str(update.get("sessionUpdate") or "") == "user_message_chunk":
        req_id, iid = fx_adapter.steer_marker(update)
        pending = (
            handle.pending.get(req_id)
            if req_id is not None and req_id in handle.pending
            else next((p for p in handle.pending.values() if iid and p.input_id == iid), None)
        )
        if pending is not None:
            pending.taken, pending.input_id = True, pending.input_id or iid
            eff = iid or pending.input_id
            if handle.turn is None:
                await _open_steer_turn(app, handle, pending)
            elif handle.turn.req_id != pending.req_id:
                handle.turn.acc.steered = True
                frame = {
                    "text": pending.text,
                    "delivery": ABSORBED,
                    **({"input_id": eff} if eff else {}),
                }
                handle.turn.acc.record("code.turn.steered", frame)
        elif iid and handle.turn is not None:
            c = update.get("content")
            text = str(c.get("text") or "") if isinstance(c, Mapping) else ""
            handle.turn.acc.steered = True
            handle.turn.acc.record(
                "code.turn.steered", {"text": text, "delivery": ABSORBED, "input_id": iid}
            )
        return
    if handle.turn is None and handle.steer_style != STYLE_SESSION:
        if waiting := [p for p in handle.pending.values() if not p.taken]:
            await _open_steer_turn(app, handle, waiting[0])
            waiting[0].taken = True
    turn = handle.turn
    kept = turn_ledger.apply_acp_update(app, handle.session_id, turn.acc if turn else None, params)
    await engine_state.keep(app, handle.session_id, kept)


async def _open_steer_turn(app: Any, handle: Any, pending: PendingSteer) -> None:
    turn = await turn_ledger.open_turn(
        app, handle, pending.text, origin="steer", input_id=pending.input_id
    )
    turn.req_id = pending.req_id
    handle.turn = turn


async def route_response(app: Any, handle: Any, req_id: int, msg: dict[str, Any]) -> None:
    """Close the turn ``req_id`` ends and settle the steer it answers, if any."""
    turn = handle.turn
    ended = turn if turn is not None and turn.req_id == req_id else None
    if ended is not None:
        handle.turn = None
    pending = handle.pending.pop(req_id, None)
    if pending is None:
        if ended is not None:
            ended.result = await _finish(app, handle, ended, msg, "rpc_error")
        return
    outcome, detail = classify(msg, handle.steer_style)
    if (
        outcome == REFUSED
        and pending.target_turn
        and (handle.turn is None or handle.turn.turn_id != pending.target_turn)
    ):
        outcome = TURN_ENDED
    if outcome == DROPPED and pending.withdrawing:
        outcome = WITHDRAWN
    elif outcome == DROPPED and handle.user_cancelled:
        detail = "turn_cancelled"
    pending.outcome, pending.detail = outcome, detail
    if ended is None and outcome in _RAN_AS_TURN:
        await _open_steer_turn(app, handle, pending)
        ended, handle.turn = handle.turn, None
    if ended is not None:
        await _finish(app, handle, ended, msg, f"steer_{outcome}")
    elif outcome in _RESEND and not handle.user_cancelled:
        handle.resend.append(pending.text)
        pending.resent = True
    if pending.reported:
        _publish_outcome(app, handle, pending)


async def _finish(app: Any, handle: Any, turn: Any, msg: Mapping[str, Any], reason: str) -> Any:
    err = msg.get("error")
    error = (
        AcpError(str(err.get("message") or reason), reason=reason, error=err)
        if isinstance(err, Mapping)
        else None
    )
    return await turn_ledger.finish_turn(
        app,
        handle,
        turn,
        msg.get("result"),
        error,
        cancelled=handle.user_cancelled and error is None,
    )


def _publish_outcome(app: Any, handle: Any, pending: PendingSteer, turn: Any = None) -> None:
    if pending.outcome in (ABSORBED, NEXT_TURN, OWN_TURN):
        return
    payload = {
        "text": pending.text,
        "outcome": pending.outcome,
        "reason": f"steer_{pending.outcome}",
        "detail": pending.detail,
        "resent_as_prompt": pending.resent,
        **({"input_id": pending.input_id} if pending.input_id else {}),
    }
    if turn is not None:
        turn.acc.record("code.steer.settled", payload)
        turn_ledger.publish_code_event(app, handle.session_id, "code.steer.settled", payload)
    else:
        turn_ledger.note_code_event(app, handle.session_id, "code.steer.settled", payload)


def note_steer_failed(
    app: Any, session_id: str, text: str, reason: str, detail: str, input_id: str = ""
) -> None:
    payload = {
        "text": text,
        "outcome": "failed",
        "reason": reason,
        "detail": detail,
        **({"input_id": input_id} if input_id else {}),
    }
    turn_ledger.note_code_event(app, session_id, "code.steer.settled", payload)


def abandon_steers(app: Any, handle: Any, error: AcpError | None, turn: Any = None) -> None:
    """Fail every steer the engine can no longer take, recording it on ``turn`` when given."""
    if not handle.pending:
        return
    from clio_agent.gact.runtime.turn_cancellation_info import turn_cancelled_by_shutdown  # noqa: PLC0415

    if turn_cancelled_by_shutdown(app):
        error = AcpError("the server stopped before the engine took it", reason="server_shutdown")
    elif error is None:
        error = AcpError("the turn ended before the engine took it", reason="turn_cancelled")
    for pending in list(handle.pending.values()):
        pending.outcome, pending.detail = FAILED, f"{error.reason}: {error}"
        if pending.reported:
            _publish_outcome(app, handle, pending, turn if turn is not None else handle.turn)
    handle.pending.clear()


async def fail_open_turn(app: Any, handle: Any, error: AcpError) -> None:
    abandon_steers(app, handle, error)
    turn, handle.turn = handle.turn, None
    if turn is not None:
        await turn_ledger.finish_turn(app, handle, turn, None, error)


async def drain(handle: Any, run_prompt: Any) -> None:
    """Hold the session until every steer settles, then run any that no turn took."""
    while handle.client.is_running:
        if tasks := {p.task for p in handle.pending.values() if p.task is not None}:
            await asyncio.wait(tasks)
            continue
        if not handle.resend:
            return
        text = "\n\n".join(handle.resend)
        handle.resend.clear()
        await run_prompt(text)
