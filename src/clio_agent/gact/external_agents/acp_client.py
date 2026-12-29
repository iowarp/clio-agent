"""What CLIO is to an ACP program: the client that hears its updates and answers its requests.

:class:`PeerClient` implements the SDK's ``Client``. The SDK runs each message in a task of
its own, started in the order they came; an update is applied without waiting for anything,
so updates are applied in that order too. Files and terminals are not offered, and the SDK
says so for the methods this leaves out.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import TYPE_CHECKING, Any, Concatenate
from uuid import uuid4

from acp import RequestError, schema
from acp.interfaces import Client
from pydantic import BaseModel

from clio_agent.gact.external_agents.acp_connection import AcpConnection, wire
from clio_agent.gact.external_agents.acp_turn import AcpSession, ActiveTurn
from clio_agent.gact.external_agents.acp_updates import apply_update, ask_permission
from clio_agent.gact.external_agents.types import ExternalAgentError

if TYPE_CHECKING:
    from clio_agent.gact.external_agents.acp import AcpExternalAgent

logger = logging.getLogger(__name__)


async def _until_taken_back[T](answering: Awaitable[T], take_back: Callable[[], None]) -> T:
    """Wait for a person's answer, and let the question end in order when it is taken back."""
    task = asyncio.ensure_future(answering)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        take_back()
        await asyncio.wait({task})
        raise


def _refusing[**P, T](
    method: Callable[Concatenate[PeerClient, P], Coroutine[Any, Any, T]],
) -> Callable[Concatenate[PeerClient, P], Coroutine[Any, Any, T]]:
    """Tell the program why CLIO refused its request."""

    @functools.wraps(method)
    async def answer(self: PeerClient, *args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await method(self, *args, **kwargs)
        except ExternalAgentError as exc:
            raise RequestError(-32603, str(exc), {"reason": exc.reason}) from exc

    return answer


class PeerClient(Client):
    """CLIO, for one program that serves one of its sessions.

    Args:
        owner: The agent the program belongs to.
        session_id: The CLIO session.
        route: The model route when the program is CLIO's own coder, which alone may ask for
            a sign-in and for CLIO's tools over this connection.
    """

    connection: AcpConnection

    def __init__(
        self, owner: AcpExternalAgent, session_id: str, route: Mapping[str, Any] | None
    ) -> None:
        self._owner = owner
        self._session_id = session_id
        self._route = route

    def _session(self, remote_id: str | None = None) -> AcpSession | None:
        """The session, unless another program serves it by now.

        A program that is being ended can still say something after both IDs are reused.
        """
        rec = self._owner.live_session(self._session_id)
        if rec is None or rec.client is not self.connection:
            return None
        return rec if remote_id in (None, rec.remote_session_id) else None

    def _coding_turn(self) -> tuple[AcpSession, ActiveTurn]:
        rec = self._session()
        if rec is None or rec.active_turn is None or rec.active_turn.cancelled:
            raise ExternalAgentError("No active coding turn", reason="coder_turn_inactive")
        return rec, rec.active_turn

    async def session_update(self, session_id: str, update: BaseModel, **_meta: Any) -> None:
        if rec := self._session(session_id):
            apply_update(self._owner.declaration.id, self._owner.paths, rec, wire(update))

    @_refusing
    async def request_permission(
        self,
        session_id: str,
        tool_call: schema.ToolCallUpdate,
        options: list[schema.PermissionOption],
        **meta: Any,
    ) -> schema.RequestPermissionResponse:
        asked = schema.RequestPermissionRequest(
            session_id=session_id, tool_call=tool_call, options=options, field_meta=meta or None
        )
        withdrawn = threading.Event()
        answer = await _until_taken_back(
            ask_permission(self._owner.paths, self._session(), wire(asked), withdrawn),
            withdrawn.set,
        )
        return schema.RequestPermissionResponse.model_validate(answer)

    @_refusing
    async def create_elicitation(
        self, message: str, mode: schema.ElicitationMode, **meta: Any
    ) -> Any:
        if self._owner.on_elicitation is None:
            raise RequestError.method_not_found("elicitation/create")
        rec = self._session(getattr(mode, "session_id", None))
        if rec is None or rec.active_turn is None or rec.active_turn.cancelled:
            return schema.CancelElicitationResponse(action="cancel")
        link = getattr(mode, "elicitation_id", "")
        stopped = asyncio.Event()
        rec.questions.add(stopped)
        if link:
            rec.links[link] = stopped
        params = {
            **wire(mode),
            "mode": "url" if link else "form",
            "message": message,
            "requestId": uuid4().hex,
            "_meta": meta,
        }
        try:
            return await _until_taken_back(
                self._owner.on_elicitation(self._session_id, params, stopped), stopped.set
            )
        finally:
            rec.questions.discard(stopped)
            rec.links.pop(link, None)

    async def complete_elicitation(self, elicitation_id: str, **_meta: Any) -> None:
        """The person finished in the browser, so the question is over."""
        rec = self._session()
        if rec and (stopped := rec.links.get(elicitation_id)):
            stopped.set()

    @_refusing
    async def mcp_message(
        self,
        server_id: str,
        request_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        tool_call_id: str | None = None,
        **_meta: Any,
    ) -> Any:
        if self._owner.on_mcp is None or not self._route:
            raise RequestError.method_not_found("mcp/message")
        if method not in {"initialize", "tools/list", "ping"}:
            self._coding_turn()
        request = {
            "serverId": server_id,
            "requestId": request_id,
            "method": method,
            "params": params,
        }
        return await self._owner.on_mcp(self._session_id, request)

    @_refusing
    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "clio/authorize" or self._owner.on_authorize is None or not self._route:
            raise RequestError.method_not_found(f"_{method}")
        rec, turn = self._coding_turn()
        grant = await self._owner.on_authorize(self._session_id, self._route)
        if self._session() is not rec or rec.active_turn is not turn or turn.cancelled:
            raise ExternalAgentError("Coding turn ended", reason="coder_turn_inactive")
        return grant

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "session/hook":
            return
        rec = self._session(str(params.get("sessionId") or ""))
        if rec and rec.active_turn and (callback := rec.active_turn.on_event):
            callback({"type": "hook", "update": params})
