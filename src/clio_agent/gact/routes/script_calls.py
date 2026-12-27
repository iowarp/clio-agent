"""The API a script answers its own tools and hooks over (:mod:`clio_agent.gact.script_calls`)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.script_calls import ScriptAnswer, ScriptCalls
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo


class WatchRequest(BaseModel):
    """A script asking for the calls that wait for it."""

    model_config = ConfigDict(extra="forbid")
    #: The script's own id for itself in this conversation.
    host: str = Field(min_length=1, max_length=80)
    #: Become the conversation's host, in place of an earlier script.
    attach: bool = False
    #: The calls it is running now.
    holding: list[str] = Field(default_factory=list, max_length=1000)
    #: How long to wait for a call when there is none.
    wait_s: float = Field(default=20.0, ge=0, le=30)


class CallError(BaseModel):
    """Why a function gave no value."""

    model_config = ConfigDict(extra="allow")
    #: ``raised``, ``denied`` (a hook refused), ``timeout``, ``unknown`` or ``invalid``.
    reason: str
    #: The exception's class name, when there was one.
    type: str = ""
    message: str = ""


class AnswerRequest(BaseModel):
    """What a function returned (``result``), or why it did not (``error``)."""

    model_config = ConfigDict(extra="forbid")
    result: Any = None
    error: CallError | None = None


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, recoverable=status != 404)
        ).model_dump(exclude_none=True),
    )


def register_script_call_routes(app: FastAPI) -> None:
    """Register the watch / answer / list / leave routes and their registry."""

    calls = app.state.script_calls = ScriptCalls(app)

    def known(sid: str) -> None:
        if app.state.sessions.get(sid) is None:
            raise _error(404, "not_found", f"session not found: {sid}")

    @app.post("/v1/sessions/{root_session_id}/script-calls/watch")
    async def watch_script_calls(
        root_session_id: str, body: WatchRequest, request: Request
    ) -> dict[str, Any]:
        known(root_session_id)

        async def hung_up() -> None:
            # Not is_disconnected(): behind the middlewares it misses a closed connection.
            while (await request.receive())["type"] != "http.disconnect":
                pass

        found = await calls.watch(
            root_session_id,
            body.host,
            attach=body.attach,
            holding=body.holding,
            wait_s=body.wait_s,
            hung_up=hung_up,
        )
        if found is None:
            raise _error(
                409,
                "script_host_replaced",
                "another script answers for this conversation now",
            )
        return found

    @app.post("/v1/sessions/{root_session_id}/script-calls/{call_id}/answer")
    async def answer_script_call(
        root_session_id: str, call_id: str, body: AnswerRequest
    ) -> dict[str, Any]:
        known(root_session_id)
        error = body.error.model_dump() if body.error is not None else None
        if not calls.answer(root_session_id, call_id, ScriptAnswer(body.result, error)):
            raise _error(
                409, "script_call_resolved", f"nobody waits for the answer to {call_id} any more"
            )
        return {"id": call_id, "status": "answered"}

    @app.get("/v1/sessions/{root_session_id}/script-calls")
    async def list_script_calls(root_session_id: str) -> dict[str, Any]:
        known(root_session_id)
        return calls.view(root_session_id)

    @app.delete("/v1/sessions/{root_session_id}/script-calls/hosts/{host_id}")
    async def leave_script_calls(root_session_id: str, host_id: str) -> dict[str, Any]:
        known(root_session_id)
        return {"left": calls.leave(root_session_id, host_id)}


__all__ = ["AnswerRequest", "WatchRequest", "register_script_call_routes"]
