"""A weather station that answers over A2A, built on the protocol's own server classes.

The other end of CLIO's A2A client in ``tests/`` and ``e2e/``: every message on the wire is
the SDK's. ``version`` ``0.3`` publishes a card of protocol 0.3 alone and serves it through
the SDK's compatibility layer, as an agent that has not moved to 1.x does.

What a caller says decides what the station does:

* ``Oslo forecast``: answers at once with a message.
* ``Atlantis ...``: refuses the request with the protocol's error.
* ``storm ...``: works, says so, and goes on until it is cancelled.
* anything else: a task that asks ``Which city?``, and answers in two pieces of one artifact.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import uvicorn
from a2a.compat.v0_3.conversions import to_compat_agent_card
from a2a.helpers import new_task_from_user_message, new_text_message, new_text_part
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes import create_jsonrpc_routes, create_rest_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.errors import InvalidParamsError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

CARD_PATH = "/.well-known/agent-card.json"


class Station(AgentExecutor):
    """The station, and what it saw of its callers."""

    def __init__(
        self,
        *,
        version: str = "1.0",
        binding: str = "JSONRPC",
        streaming: bool = False,
        token: str = "",
        open_card: bool = False,
    ) -> None:
        self.version, self.binding, self.token = version, binding, token
        #: Whether the card is given to a caller without the token.
        self.open_card = open_card
        self.url = ""
        self.forecast = f"Rain at station {uuid4().hex}"
        #: How often the card was read.
        self.cards = 0
        #: Each message: its ``text``, and the ``task`` it continues and ``context``, as sent.
        self.messages: list[dict[str, str]] = []
        #: The tasks that ask or work, by id, with their contexts.
        self.tasks: dict[str, str] = {}
        self.cancelled: list[str] = []
        self.card = AgentCard(
            name="Weather station",
            description="Gives the forecast for a city.",
            version="2.1.0",
            provider=AgentProvider(organization="Example Org", url="https://example.org"),
            capabilities=AgentCapabilities(streaming=streaming),
            default_input_modes=["text/plain"],
            default_output_modes=["text/plain"],
            skills=[
                AgentSkill(
                    id="forecast",
                    name="Forecast",
                    description="Rain forecast for a city",
                    tags=["rain"],
                    examples=["Forecast for Oslo"],
                )
            ],
        )
        if token:
            scheme = SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer")
            )
            self.card.security_schemes["station"].CopyFrom(scheme)
            self.card.security_requirements.append(
                SecurityRequirement(schemes={"station": StringList()})
            )

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        text = context.get_user_input()
        assert context.message is not None
        asked, task = context.message, context.current_task
        # The SDK gives a message that starts a task the id of that task.
        continued = task.id if task is not None else ""
        self.messages.append({"text": text, "task": continued, "context": asked.context_id})
        if "Atlantis" in text:
            raise InvalidParamsError("No such city")
        if text == "Oslo forecast":
            await event_queue.enqueue_event(
                new_text_message(self.forecast, context_id=context.context_id)
            )
            return
        if task is None:
            task = new_task_from_user_message(asked)
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        self.tasks[task.id] = task.context_id
        if "storm" in text:
            await updater.start_work(
                updater.new_agent_message([new_text_part("Watching the storm")])
            )
            await asyncio.Event().wait()
        if text == "Second thoughts on Oslo":
            for piece, append in (("Snow", False), (", maybe.", True), (self.forecast, False)):
                await updater.add_artifact(
                    [new_text_part(piece)], artifact_id="forecast", append=append
                )
            self.tasks.pop(task.id)
            await updater.complete()
            return
        if not continued:
            await updater.requires_input(updater.new_agent_message([new_text_part("Which city?")]))
            return
        await updater.start_work()
        half = len(self.forecast) // 2
        for piece, append in ((self.forecast[:half], False), (self.forecast[half:], True)):
            await updater.add_artifact(
                [new_text_part(piece)], artifact_id="forecast", append=append
            )
        self.tasks.pop(task.id)
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        assert context.task_id and context.context_id
        self.tasks.pop(context.task_id, None)
        self.cancelled.append(context.task_id)
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()

    # ------------------------------------------------------------- the server

    def _refused(self, request: Request) -> bool:
        given = request.headers.get("Authorization")
        return bool(self.token) and given != f"Bearer {self.token}"

    async def _card(self, request: Request) -> Response:
        if self._refused(request) and not self.open_card:
            return Response(status_code=401)
        self.cards += 1
        if self.version == "1.0":
            return JSONResponse(agent_card_to_dict(self.card))
        old: Any = to_compat_agent_card(self.card)
        return JSONResponse(old.model_dump(by_alias=True, exclude_none=True, mode="json"))

    def app(self) -> Any:
        self.card.supported_interfaces.append(
            AgentInterface(
                url=f"{self.url}/a2a", protocol_binding=self.binding, protocol_version=self.version
            )
        )
        handler = DefaultRequestHandler(
            agent_executor=self, task_store=InMemoryTaskStore(), agent_card=self.card
        )
        old = self.version != "1.0"
        calls = (
            create_jsonrpc_routes(handler, "/a2a", enable_v0_3_compat=old)
            if self.binding == "JSONRPC"
            else create_rest_routes(handler, enable_v0_3_compat=old, path_prefix="/a2a")
        )
        inner = Starlette(routes=[Route(CARD_PATH, self._card), *calls])

        async def guarded(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http" and scope["path"] != CARD_PATH:
                if self._refused(Request(scope)):
                    await Response(status_code=401)(scope, receive, send)
                    return
            await inner(scope, receive, send)

        return guarded


@contextmanager
def serve(station: Station) -> Iterator[Station]:
    """``station`` at a free port of this machine, until the block ends."""

    config = uvicorn.Config(
        lambda: station.app(), factory=True, port=0, log_level="error", timeout_graceful_shutdown=1
    )
    socket = config.bind_socket()
    station.url = f"http://127.0.0.1:{socket.getsockname()[1]}"
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [socket]}, daemon=True)
    thread.start()
    # The socket is bound, but nothing answers until the server has started in its thread.
    waited = time.monotonic() + 30
    while not server.started:
        if time.monotonic() > waited or not thread.is_alive():
            raise RuntimeError("the test station did not start")
        time.sleep(0.02)
    try:
        yield station
    finally:
        server.should_exit = True
        thread.join(15)
        socket.close()


__all__ = ["CARD_PATH", "Station", "serve"]
