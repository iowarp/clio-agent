"""``/v1/sessions/{sid}/terminal``: a session's fenced shell over a WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from starlette.websockets import WebSocketState

from clio_agent.gact.acp.turn_ledger import code_meta
from clio_agent.gact.code_terminal import CodeTerminalError, CodeTerminalOwner
from clio_agent.gact.routes.code_git import _error_http, _get_code_session
from clio_agent.gact.session_kind import session_kind

TERMINAL_PROTOCOL = "clio.terminal.v1"


class OpenInteractiveRequest(BaseModel):
    who: str = ""
    cols: int = 80
    rows: int = 24
    provider_id: str | None = None
    model_id: str | None = None


def _shell_dir(app: FastAPI, sess: Any) -> str:
    if session_kind(sess) == "code":
        if sess.metadata.get("code_rewind_pending"):
            raise CodeTerminalError(
                "Checkpoint recovery is pending", reason="checkpoint_recovering"
            )
        code = code_meta(sess)
        return str(code.get("worktree_path") or code.get("repo_root") or "").strip()
    ws = app.state.workspaces.get(str(getattr(sess, "workspace_id", "") or ""))
    return str(getattr(ws, "root_path", "") or "").strip()


def _refusal(websocket: WebSocket, app: FastAPI, sid: str) -> tuple[int, str] | None:
    from clio_agent.gact.auth import (  # noqa: PLC0415
        REMOTE_CODE_REFUSED,
        browser_cookie_admits,
        supplied_bearer_token,
        tokenless_code_refusal,
    )
    from clio_agent.gact.origin_guard import browser_origin_allowed  # noqa: PLC0415

    origin = websocket.headers.get("origin")
    if origin is not None and not browser_origin_allowed(
        origin, websocket.scope, websocket.headers
    ):
        return 4403, "origin_not_allowed"
    expected = getattr(app.state, "bearer_token", None)
    if expected is None:
        if (tok := tokenless_code_refusal(websocket.scope, app.state)) is not None:
            return (4403 if tok == REMOTE_CODE_REFUSED else 4401), tok
    elif not hmac.compare_digest(
        supplied_bearer_token(websocket.scope), expected
    ) and not browser_cookie_admits(websocket.scope, app.state):
        return 4401, "authentication_required"
    if (sess := app.state.sessions.get(sid)) is None:
        return 4404, "session_not_found"
    return (4409, "session_unbound") if not _shell_dir(app, sess) else None


async def _serve(
    app: FastAPI,
    websocket: WebSocket,
    sid: str,
    cols: int,
    rows: int,
    *,
    lease_id: str | None = None,
) -> None:
    offered = TERMINAL_PROTOCOL in {
        p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",")
    }
    refusal = _refusal(websocket, app, sid)
    await websocket.accept(subprotocol=TERMINAL_PROTOCOL if offered else None)
    if refusal is not None:
        await websocket.close(code=refusal[0], reason=refusal[1])
        return
    owner: CodeTerminalOwner = app.state.code_terminals
    if lease_id is not None:
        interactive = getattr(app.state, "code_interactive", None)
        term = interactive.terminal_for(sid, lease_id) if interactive is not None else None
        if term is None:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "error",
                        "reason": "interactive_lease_not_found",
                        "message": "No open interactive lease matches this session and lease id",
                    }
                )
            )
            await websocket.close(code=4404, reason="interactive_lease_not_found")
            return
    else:
        try:
            term = await owner.open(
                sid, _shell_dir(app, app.state.sessions.get(sid)), cols=cols, rows=rows
            )
        except CodeTerminalError as exc:
            await websocket.send_text(
                json.dumps({"type": "error", "reason": exc.reason, "message": str(exc)})
            )
            await websocket.close(code=4500, reason=exc.reason)
            return
    owner.resize(term, cols, rows)
    replay, queue = owner.subscribe(term)
    await websocket.send_text(json.dumps({"type": "ready", **term.info()}))

    async def pump() -> None:
        if replay:
            await websocket.send_bytes(replay)
        while True:
            item = await queue.get()
            if isinstance(item, bytes):
                await websocket.send_bytes(item)
            else:
                await websocket.send_text(json.dumps(item))
                if item.get("type") == "error":
                    return

    async def read_input() -> None:
        while (frame := await websocket.receive())["type"] != "websocket.disconnect":
            try:
                msg = json.loads(frame.get("text") or "")
            except ValueError:
                msg = {}
            kind = msg.get("type") if isinstance(msg, dict) else None
            try:
                if kind == "input" and isinstance(msg.get("data"), str):
                    owner.write(term, msg["data"].encode("utf-8"))
                elif kind == "resize" and all(type(msg.get(k)) is int for k in ("cols", "rows")):
                    owner.resize(term, msg["cols"], msg["rows"])
                else:
                    raise CodeTerminalError(
                        "expected an input or resize message", reason="terminal_bad_message"
                    )
            except CodeTerminalError as exc:
                await websocket.send_text(
                    json.dumps({"type": "error", "reason": exc.reason, "message": str(exc)})
                )

    tasks = [asyncio.create_task(pump()), asyncio.create_task(read_input())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        term.viewers.discard(queue)
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await task
        if websocket.client_state is WebSocketState.CONNECTED:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close()


def register_code_terminal_routes(app: FastAPI) -> None:
    """Register session terminal info, close, and WebSocket stream routes on ``app``."""

    def require(sid: str) -> Any:
        if (sess := app.state.sessions.get(sid)) is None:
            raise _error_http(
                404,
                "not_found",
                f"session not found: {sid}",
                {"session_id": sid},
                recoverable=False,
            )
        return sess

    @app.get("/v1/sessions/{sid}/terminal")
    async def get_session_terminal(sid: str) -> dict[str, Any]:
        require(sid)
        if (term := app.state.code_terminals.get(sid)) is None:
            raise _error_http(
                404, "terminal_not_open", "This session has no terminal open", {"session_id": sid}
            )
        return term.info()

    @app.delete("/v1/sessions/{sid}/terminal")
    async def close_session_terminal(sid: str) -> dict[str, Any]:
        require(sid)
        return {"session_id": sid, "closed": await app.state.code_terminals.close(sid)}

    @app.websocket("/v1/sessions/{sid}/terminal/stream")
    async def stream_session_terminal(
        websocket: WebSocket,
        sid: str,
        cols: int = 80,
        rows: int = 24,
        lease_id: str | None = None,
    ) -> None:
        await _serve(app, websocket, sid, cols, rows, lease_id=lease_id)

    @app.post("/v1/code/sessions/{sid}/interactive")
    async def open_code_interactive(
        sid: str, req: OpenInteractiveRequest | None = None
    ) -> dict[str, Any]:
        _get_code_session(app, sid)
        body = req or OpenInteractiveRequest()
        lease, term = await app.state.code_interactive.open(
            sid,
            who=body.who,
            cols=body.cols,
            rows=body.rows,
            provider_id=body.provider_id,
            model_id=body.model_id,
        )
        return lease.wire(term)

    @app.get("/v1/code/sessions/{sid}/interactive")
    async def get_code_interactive(sid: str) -> dict[str, Any]:
        _get_code_session(app, sid)
        lease = app.state.code_interactive.get(sid)
        if lease is None:
            raise _error_http(
                404,
                "interactive_lease_not_open",
                "This Code thread has no interactive terminal open",
                {"session_id": sid},
            )
        return lease.wire(app.state.code_terminals.get(lease.terminal_key))

    @app.delete("/v1/code/sessions/{sid}/interactive")
    async def close_code_interactive(sid: str) -> dict[str, Any]:
        _get_code_session(app, sid)
        return await app.state.code_interactive.close(sid, reason="deleted")
