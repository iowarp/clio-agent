"""The server behind :class:`clio.serve.a2a.A2A`: the A2A SDK's own, with an agent behind it.

``a2a.server`` has the protocol: its methods, objects, errors and streams, in version 1.0 and,
for a caller that asks for it, 0.3 on the same address. This module has the rest:

- :class:`_Addressing` says which task a message is for, or refuses it;
- :class:`_Runner` runs a task as a :class:`~clio.serve.conversation.Turn` on a thread of its
  own, and turns what happens in it into the protocol's events;
- :class:`_Door` lets in the requests that carry the token and are meant for this server.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
import queue
import re
import socket
import threading
from collections import OrderedDict
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

import uvicorn
from a2a.helpers import (
    get_message_text,
    new_artifact,
    new_data_part,
    new_task,
    new_text_message,
    new_text_part,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext, RequestContextBuilder
from a2a.server.context import ServerCallContext
from a2a.server.events import Event, EventQueue
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.tasks.task_manager import append_artifact_to_task
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    Part,
    SecurityRequirement,
    SecurityScheme,
    SendMessageRequest,
    StringList,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.utils import TransportProtocol
from a2a.utils.constants import (
    AGENT_CARD_WELL_KNOWN_PATH,
    PROTOCOL_VERSION_0_3,
    PROTOCOL_VERSION_1_0,
    TERMINAL_TASK_STATES,
    VERSION_HEADER,
)
from a2a.utils.errors import (
    ContentTypeNotSupportedError,
    InternalError,
    InvalidAgentResponseError,
    InvalidParamsError,
    UnsupportedOperationError,
)
from a2a.utils.task import apply_history_length
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from clio.serve.a2a import is_loopback
from clio.serve.conversation import (
    Conversation,
    Service,
    Text,
    ToolCall,
    Turn,
    declared_defaults,
)
from clio_agent.client.attended import Allow, AskedInput, AskedPermission, AskedQuestion, Deny
from clio_agent.client.names import Status
from clio_agent.client.results import OutputUnavailable
from clio_agent.client.secret import Secret

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.serve.a2a import A2A
    from clio_agent.client.results import RunResult

logger = logging.getLogger("clio.serve")
# What a caller did wrong is told to the caller. Without a handler Python prints these to
# stderr, some with a traceback; a script that configures logging still gets them.
for _name in (
    "a2a.server.routes.jsonrpc_dispatcher",
    "a2a.server.request_handlers.request_handler",
    "a2a.compat.v0_3.jsonrpc_adapter",
    "a2a.utils.version_validator",
):
    logging.getLogger(_name).addHandler(logging.NullHandler())

#: Where the card is: the protocol's address, and the one it had before 0.3.
_CARD_PATHS = (AGENT_CARD_WELL_KNOWN_PATH, "/.well-known/agent.json")
#: How long a caller may keep the card before it asks whether it changed.
_CARD_MAX_AGE_S = 60
#: The one artifact of a task: the agent's answer.
_ANSWER = "answer"
_MAX_BODY = 10 * 1024 * 1024
_MAX_CONTEXT_ID = 256
#: How long text is gathered into one update, since each one is stored with the task.
_GATHER_S = 0.05
#: How long a cancelled task may take to stop before it is called cancelled all the same.
_CANCEL_S = 25.0
#: How long tasks get, when serving stops, to end, and callers then to hear how they did.
_STOP_S = 3.0
#: Ended tasks a caller can still ask for.
_KEPT_TASKS = 1000
_HOST_HEADER = re.compile(r"[A-Za-z0-9.-]+(:\d+)?|\[[0-9A-Fa-f:.]+\](:\d+)?")


# --------------------------------------------------------------------------- #
# tasks
# --------------------------------------------------------------------------- #


class _Task:
    """One task: the turn that works on it, and the :class:`Caller` whom the agent asks.

    The turn runs on a thread. What it reports goes through ``_out`` to the server's event
    loop, where :meth:`deliver` hands it to the protocol in the same order.
    """

    def __init__(self, id: str, context: _Context) -> None:  # noqa: A002 - the protocol's word
        self.id = id
        self.context = context
        self.turn = Turn()
        #: Set while it has ended or asks something, once the protocol knows.
        self.settled = asyncio.Event()
        self.ended = asyncio.Event()
        self.delivery: asyncio.Task[None] | None = None
        self._loop = asyncio.get_running_loop()
        self._out: asyncio.Queue[TaskStatusUpdateEvent | TaskArtifactUpdateEvent] = asyncio.Queue()
        self._lock = threading.Lock()
        self._state: Literal["working", "asks", "answered", "ended"] = "working"
        self._cancelling = False
        self._replies: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        #: The question it asks, and the last one that the protocol was told.
        self._question: TaskStatusUpdateEvent | None = None
        self._told: TaskStatusUpdateEvent | None = None
        #: The part of the work whose text was reported last; empty before the first.
        self._block = ""

    # -- on the event loop ----------------------------------------------------- #

    async def deliver(self, events: EventQueue) -> None:
        """Hand every event to the protocol until the task ended."""

        held: TaskStatusUpdateEvent | TaskArtifactUpdateEvent | None = None
        while True:
            event = await self._out.get() if held is None else held
            held = None
            if isinstance(event, TaskArtifactUpdateEvent) and not event.last_chunk:
                await asyncio.sleep(_GATHER_S)
                while held is None and not self._out.empty():
                    more = self._out.get_nowait()
                    if isinstance(more, TaskArtifactUpdateEvent) and more.append:
                        event.artifact.parts[0].text += more.artifact.parts[0].text
                    else:
                        held = more
            await events.enqueue_event(event)
            if isinstance(event, TaskStatusUpdateEvent):
                if event.status.state in TERMINAL_TASK_STATES:
                    self.ended.set()
                    self.settled.set()
                    return
                if event.status.state == TaskState.TASK_STATE_INPUT_REQUIRED:
                    self._told = event
                    self.settled.set()

    @property
    def over(self) -> bool:
        return self._state == "ended"

    @property
    def asks(self) -> bool:
        return self._state == "asks"

    def claim(self) -> None:
        """Take the question the task asks, for the one message that answers it.

        Raises:
            UnsupportedOperationError: It asks nothing, or no caller can know the question
                yet: its news, delivered after the answer, would end the answer's request.
        """

        with self._lock:
            if self._state != "asks" or self._told is not self._question:
                now = "has ended" if self._state == "ended" else "is still working"
                raise UnsupportedOperationError(
                    f"Task {self.id} {now} and asks nothing. Leave taskId out to send a new "
                    "message to its context."
                )
            self._state = "answered"

    def answer(self, text: str) -> None:
        """Go on with ``text`` as the answer to what was claimed."""

        self.settled.clear()
        with self._lock:
            self._block = ""
            if self._state != "ended":
                self._state = "working"
                self._status(TaskState.TASK_STATE_WORKING)
        self._replies.put(text)

    async def cancel(self) -> None:
        """Stop the run and wait until it has stopped, so that the task says so.

        Raises:
            TimeoutError: It had not after :data:`_CANCEL_S` seconds.
        """

        with self._lock:
            self._cancelling = True
        self._replies.put(None)
        async with asyncio.timeout(_CANCEL_S):
            await asyncio.to_thread(self.turn.cancel)
            await self.ended.wait()

    # -- for the agent (Caller), on the threads of its run ----------------------- #

    def question(self, asked: AskedQuestion, seconds: float) -> str | Deny:
        lines = [asked.prompt]
        for option in asked.options:
            value = option.value or option.label
            also = option.label if option.label != value else ""
            more = "; ".join(filter(None, (also, option.description)))
            lines.append(f"- {value}" + (f" ({more})" if more else ""))
        if asked.options and not asked.allow_text:
            lines.append("Answer with one of these.")
        with self._lock:
            if self._cancelling or self._state == "ended":
                return Deny("The caller cancelled the task.")
            self._state = "asks"
            self._question = self.status(TaskState.TASK_STATE_INPUT_REQUIRED, "\n".join(lines))
            self._put(self._question)
        try:
            answer = self._replies.get(timeout=seconds)
        except queue.Empty:
            with self._lock:
                late = self._state != "asks"
                if not late:
                    self._state = "working"
                    self._status(TaskState.TASK_STATE_WORKING)
            if not late:
                return Deny(f"The caller did not answer within {seconds:g} s.")
            answer = self._replies.get()  # the answer was accepted at the last moment
        return Deny("The caller cancelled the task.") if answer is None else answer

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny:
        return Deny(
            f"{asked.tool or 'This'} needs a person's approval, and the caller of this agent is "
            "a program. Go on without it."
        )

    def input(self, asked: AskedInput, seconds: float) -> dict[str, Any] | Deny:
        return declared_defaults(asked) or Deny(
            "The caller of this agent is a program and cannot fill this in. Go on without it."
        )

    # -- for the turn, on its thread --------------------------------------------- #

    def report(self, seen: Text | ToolCall) -> None:
        """Stream the agent's text; its thoughts and tool calls are not a caller's."""

        if isinstance(seen, ToolCall) or seen.thought:
            return
        with self._lock:
            text = f"\n\n{seen.text}" if self._block not in ("", seen.block) else seen.text
            append, self._block = bool(self._block), seen.block
            self._artifact([new_text_part(text)], append=append)

    def finish(self, result: RunResult, *, typed: bool) -> None:
        """The run ended: its answer is the task's, whatever was said on the way.

        Raises:
            OutputUnavailable: It is ``typed``, and the agent gave no such value.
        """

        error = result.error
        output = result.output if typed and result.status == Status.completed else None
        value = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
        if result.status == Status.completed:
            parts = [new_text_part(result.text)]
            if value is not None:
                parts.append(new_data_part(value, media_type="application/json"))
            with self._lock:
                self._state = "ended"
                if result.text or value is not None or self._block:
                    self._artifact(parts, last=True)
                self._status(TaskState.TASK_STATE_COMPLETED)
        elif result.status == Status.cancelled and self._cancelling:
            self._end(TaskState.TASK_STATE_CANCELED)
        else:
            self.fail(f"{error.error}: {error.message}" if error else str(result.status))

    def fail(self, said: str) -> None:
        self._end(TaskState.TASK_STATE_FAILED, said)

    def _end(self, state: TaskState, said: str = "") -> None:
        with self._lock:
            self._state = "ended"
            self._status(state, said)

    def _status(self, state: TaskState, said: str = "") -> None:
        self._put(self.status(state, said))

    def status(self, state: TaskState, said: str = "") -> TaskStatusUpdateEvent:
        """The task's move to ``state``, with what the agent says about it."""

        status = TaskStatus(state=state)
        status.timestamp.GetCurrentTime()
        if said:
            message = new_text_message(said, context_id=self.context.id, task_id=self.id)
            status.message.CopyFrom(message)
        return TaskStatusUpdateEvent(task_id=self.id, context_id=self.context.id, status=status)

    def _artifact(self, parts: list[Part], *, append: bool = False, last: bool = False) -> None:
        self._put(
            TaskArtifactUpdateEvent(
                task_id=self.id,
                context_id=self.context.id,
                artifact=new_artifact(parts, _ANSWER, artifact_id=_ANSWER),
                append=append,
                last_chunk=last,
            )
        )

    def _put(self, event: TaskStatusUpdateEvent | TaskArtifactUpdateEvent) -> None:
        with contextlib.suppress(RuntimeError):  # serving has stopped, and the loop with it
            self._loop.call_soon_threadsafe(self._out.put_nowait, event)


class _Context:
    """A caller's context: the conversation behind it, and the task it works on.

    Whatever the agent asks in it is asked in that task.
    """

    def __init__(self, id: str, *, named: bool) -> None:  # noqa: A002 - the protocol's word
        self.id = id
        #: Whether the caller gave the id, so that it may be of an earlier start.
        self.named = named
        self.conversation: Conversation | None = None
        self.task: _Task | None = None

    def _at_work(self) -> _Task:
        assert self.task is not None
        return self.task

    def question(self, asked: AskedQuestion, seconds: float) -> str | Deny:
        return self._at_work().question(asked, seconds)

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny:
        return self._at_work().permission(asked, seconds)

    def input(self, asked: AskedInput, seconds: float) -> dict[str, Any] | Deny:
        return self._at_work().input(asked, seconds)


# --------------------------------------------------------------------------- #
# what the protocol's server asks for
# --------------------------------------------------------------------------- #


class _Runner(AgentExecutor):
    """Runs the agent for the tasks of the protocol's server."""

    def __init__(self, service: Service) -> None:
        self._service = service
        self.contexts: dict[str, _Context] = {}
        self.tasks: OrderedDict[str, _Task] = OrderedDict()

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Work on the message of ``context`` until its task ends or asks something."""

        assert context.task_id is not None and context.message is not None
        task = self.tasks[context.task_id]
        text = _text_of(context.message)
        if task.delivery is None:
            first = new_task(
                task.id,
                task.context.id,
                TaskState.TASK_STATE_WORKING,
                history=[context.message],
            )
            first.status.timestamp.GetCurrentTime()
            await event_queue.enqueue_event(first)
            task.delivery = asyncio.create_task(task.deliver(event_queue))
            name = f"clio-a2a-{task.id[:8]}"
            threading.Thread(target=self._work, args=(task, text), name=name, daemon=True).start()
        else:
            task.answer(text)
        await task.settled.wait()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        """Stop a task. The protocol's server has refused one that ended already."""

        assert context.task_id is not None
        task = self.tasks[context.task_id]
        try:
            await task.cancel()
        except TimeoutError:
            if task.delivery is not None:
                task.delivery.cancel()
            said = f"The agent was told to stop, and had not said that it did after {_CANCEL_S:g} s"
            await event_queue.enqueue_event(task.status(TaskState.TASK_STATE_CANCELED, said))
        except Exception as exc:
            logger.exception("task %s could not be cancelled", task.id)
            raise InternalError("The agent could not be told to stop") from exc

    def _work(self, task: _Task, text: str) -> None:
        context = task.context
        try:
            if context.conversation is None:
                earlier = (
                    self._service.find(self._service.ready(), context.id) if context.named else ""
                )
                context.conversation = self._service.open(
                    context, session_id=earlier, context=context.id
                )
            result = task.turn.run(context.conversation, text, task.report)
            task.finish(result, typed=self._service.typed)
        except OutputUnavailable as exc:
            task.fail(f"output_unavailable: {exc}")
        except Exception:  # the caller is told less: the reason may name this machine's files
            logger.exception("task %s of context %s failed", task.id, context.id)
            task.fail(
                "agent_unavailable: The agent could not run. Whoever serves it finds the reason "
                "where its script writes its errors."
            )


class _Addressing(RequestContextBuilder):
    """Says which task and context a message is for, before anything is started for it."""

    def __init__(self, runner: _Runner, store: InMemoryTaskStore) -> None:
        self._runner = runner
        self._store = store

    async def build(
        self,
        context: ServerCallContext,
        params: SendMessageRequest | None = None,
        task_id: str | None = None,
        context_id: str | None = None,
        task: Task | None = None,
    ) -> RequestContext:
        """The request, whose task is known to the runner from here on.

        Raises:
            ContentTypeNotSupportedError: The message holds something other than text.
            InvalidParamsError: It holds no text, or its context's id is too long.
            UnsupportedOperationError: The task it names asks nothing, or its context works
                on another one.
        """

        assert params is not None
        _text_of(params.message)
        if len(context_id or "") > _MAX_CONTEXT_ID:
            raise InvalidParamsError(f"message.contextId has at most {_MAX_CONTEXT_ID} characters")
        tasks, contexts = self._runner.tasks, self._runner.contexts
        if task_id:
            known = tasks.get(task_id)
            if known is None:
                raise UnsupportedOperationError(f"Task {task_id} has ended and asks nothing")
            known.claim()
        request = RequestContext(
            context, request=params, task_id=task_id, context_id=context_id, task=task
        )
        assert request.task_id is not None and request.context_id is not None
        if task_id:
            return request
        where = contexts.get(request.context_id)
        if where is None:
            where = _Context(request.context_id, named=bool(context_id))
            contexts[where.id] = where
        if where.task is not None and not where.task.over:
            asks = " and asks something" if where.task.asks else ""
            raise UnsupportedOperationError(
                f"This context still works on task {where.task.id}{asks}. Answer it with its "
                "taskId, wait for it or cancel it; other work goes to a context of its own."
            )
        where.task = tasks[request.task_id] = _Task(request.task_id, where)
        for old in list(tasks.values())[: max(0, len(tasks) - _KEPT_TASKS)]:
            if old.ended.is_set():
                del tasks[old.id]
                await self._store.delete(old.id, context)
        return request


def _text_of(message: Message) -> str:
    """The text of a message a caller sent.

    Raises:
        ContentTypeNotSupportedError: It holds something else too.
        InvalidParamsError: There is none.
    """

    if any(not part.HasField("text") for part in message.parts):
        raise ContentTypeNotSupportedError("This agent takes text parts only (text/plain)")
    said = get_message_text(message).strip()
    if not said:
        raise InvalidParamsError("The message holds no text")
    return said


class _Handler(DefaultRequestHandlerV2):
    """The protocol's request handler, with two answers of this server's own."""

    async def on_message_send_stream(
        self, params: SendMessageRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event, None]:
        """Begin the stream of an answered question with its task, as any stream begins.

        The base class does so only where the message makes the task. What the agent went on
        to say after it asked can still be on its way when the answer comes. That is not
        news of the answer, so it is part of the task that the stream begins with.
        """

        named = params.message.task_id
        task = await self.task_store.get(named, context) if named else None
        async with aclosing(super().on_message_send_stream(params, context)) as events:
            async for event in events:
                if not isinstance(task, Task):
                    yield event
                elif isinstance(event, TaskArtifactUpdateEvent):
                    with contextlib.suppress(InvalidAgentResponseError):  # adds to nothing
                        append_artifact_to_task(task, event)
                elif isinstance(event, TaskStatusUpdateEvent):
                    if event.status.state != TaskState.TASK_STATE_INPUT_REQUIRED:
                        task.status.CopyFrom(event.status)
                        yield apply_history_length(task, params.configuration)
                        task = None

    async def on_list_tasks(
        self, params: ListTasksRequest, context: ServerCallContext
    ) -> ListTasksResponse:
        """List the tasks of one context. All callers carry the same token, or none, so this
        server cannot tell whose the other tasks are."""

        if not params.context_id:
            raise UnsupportedOperationError(
                "This agent lists the tasks of one conversation: say which with contextId. It "
                "cannot tell its callers apart, so it does not show one the tasks of another."
            )
        return await super().on_list_tasks(params, context)


# --------------------------------------------------------------------------- #
# the HTTP server
# --------------------------------------------------------------------------- #


class Server:
    """The HTTP server of one served agent, on a thread and an event loop of its own."""

    def __init__(self, options: A2A, agent: Agent, settings: dict[str, Any]) -> None:
        self.options = options
        self.service = Service(agent, settings, by="a2a", attends=False)
        self.token = options.token.reveal() if isinstance(options.token, Secret) else ""
        spec = type(agent).spec()
        self._name = options.name or spec.name
        self._description = options.description or spec.description or spec.role or spec.name
        self._version = spec.version
        self._agent_id = spec.id
        self.done = threading.Event()
        self._port = 0
        self._http: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = threading.Event()
        self._closed = asyncio.Event()

    # -- life ------------------------------------------------------------------- #

    def start(self) -> None:
        listening = self._listen()  # a taken port fails before anything else is started
        try:
            self.service.ready()
        except BaseException:
            listening.close()
            raise
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._serve(listening)), name="clio-a2a", daemon=True
        )
        self._thread.start()
        self._running.wait()

    def _listen(self) -> socket.socket:
        host, port = self.options.host.strip("[]"), self.options.port
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            listening = socket.create_server((host, port), family=family, backlog=128)
        except OSError as exc:
            why = os.strerror(exc.errno) if exc.errno else exc
            said = f"A2A cannot listen at {host} port {port}: {why}"
            raise OSError(exc.errno, said) from exc
        self._port = listening.getsockname()[1]
        return listening

    async def _serve(self, listening: socket.socket) -> None:
        store, runner = InMemoryTaskStore(), _Runner(self.service)
        handler = _Handler(
            runner,
            store,
            self.card(),
            request_context_builder=_Addressing(runner, store),
        )
        routes = [
            *(Route(path, self._answer_card) for path in _CARD_PATHS),
            *create_jsonrpc_routes(handler, "/", enable_v0_3_compat=True),
        ]
        app = Starlette(
            routes=routes, max_body_size=_MAX_BODY, exception_handlers={404: _nothing_here}
        )
        config = uvicorn.Config(
            _Door(app, self),
            lifespan="off",
            ws="none",
            log_config=None,
            access_log=False,
            server_header=False,
            timeout_graceful_shutdown=5,
        )
        self._http = uvicorn.Server(config)
        self._loop = asyncio.get_running_loop()
        answering = asyncio.create_task(self._http.serve(sockets=[listening]))
        self._running.set()
        await self._closed.wait()
        # Its conversations are closed: callers that wait are told how their tasks ended.
        left = [task for task in runner.tasks.values() if not task.ended.is_set()]
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_STOP_S):
                await asyncio.gather(*(task.ended.wait() for task in left))
        for task in left:
            if not task.ended.is_set():
                task.fail("The agent is no longer served")
        await asyncio.wait({answering}, timeout=_STOP_S)
        await handler.aclose()
        await answering

    def stop(self) -> None:
        if self._http is not None:
            self._http.should_exit = True
        self.service.close()
        if self._loop is not None and self._thread is not None:
            self._loop.call_soon_threadsafe(self._closed.set)
            self._thread.join(timeout=15)
        self.done.set()

    @property
    def url(self) -> str:
        if self.options.public_url:
            return self.options.public_url
        host = self.options.host.strip("[]")
        shown = f"[{host}]" if ":" in host else host
        return f"http://{shown}:{self._port}/"

    def says(self) -> str:
        """What the script's author is told when it starts."""

        where = self.url.rstrip("/") + AGENT_CARD_WELL_KNOWN_PATH
        needs = "callers need the bearer token" if self.token else "callers need no token"
        return f"over A2A at {self.url}; its card is {where}; {needs}"

    # -- the card ---------------------------------------------------------------- #

    def card(self, host: str = "") -> AgentCard:
        """The card for a caller that reached this server as ``host``, its Host header."""

        url = self.url
        if not self.options.public_url and _HOST_HEADER.fullmatch(host):
            url = f"http://{host}/"
        skills = [
            AgentSkill(
                id=skill.id,
                name=skill.name or skill.id,
                description=skill.description,
                tags=skill.tags or (skill.id,),  # a card's skill has one at least
                examples=skill.examples,
            )
            for skill in self.options.skills
        ] or [
            AgentSkill(
                id=self._agent_id,
                name=self._name,
                description=self._description,
                tags=(self._agent_id,),
            )
        ]
        typed = ["application/json"] if self.service.typed else []
        out = AgentCard(
            name=self._name,
            description=self._description,
            version=self._version,
            supported_interfaces=[
                AgentInterface(
                    url=url, protocol_binding=TransportProtocol.JSONRPC, protocol_version=version
                )
                for version in (PROTOCOL_VERSION_1_0, PROTOCOL_VERSION_0_3)
            ],
            capabilities=AgentCapabilities(streaming=True, push_notifications=False),
            default_input_modes=["text/plain"],
            default_output_modes=["text/plain", *typed],
            skills=skills,
        )
        if self.token:
            bearer = SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer")
            )
            out.security_schemes["bearer"].CopyFrom(bearer)
            out.security_requirements.append(SecurityRequirement(schemes={"bearer": StringList()}))
        return out

    async def _answer_card(self, request: Request) -> Response:
        card = self.card(request.headers.get("host", ""))
        caching = f"private, max-age={_CARD_MAX_AGE_S}"
        (route,) = create_agent_card_routes(card, cache_control=caching)
        response: Response = await route.endpoint(request)
        return response


async def _nothing_here(request: Request, exc: Exception) -> Response:
    said = f"There is nothing here. The agent card is at {AGENT_CARD_WELL_KNOWN_PATH}"
    return JSONResponse({"error": said}, 404)


class _Door:
    """Refuses a request without the token, or meant for another server."""

    def __init__(self, app: Starlette, a2a: Server) -> None:
        self._app = app
        self._a2a = a2a
        self._prefix = urlsplit(a2a.options.public_url).path.rstrip("/")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        refused = self._refusal(request)
        if refused is not None:
            await refused(scope, receive, send)
            return
        path = scope["path"]
        if self._prefix and (path == self._prefix or path.startswith(self._prefix + "/")):
            path = path[len(self._prefix) :] or "/"  # a proxy may leave it on
        headers = scope["headers"]
        # A caller may say its version of the protocol in the address instead of the header.
        asked = parse_qs(scope["query_string"].decode("latin-1")).get(VERSION_HEADER)
        if asked and VERSION_HEADER not in request.headers:
            headers = [*headers, (VERSION_HEADER.lower().encode(), asked[0].encode("latin-1"))]
        scope = {**scope, "path": path, "raw_path": path.encode(), "headers": headers}
        await self._app(scope, receive, send)

    def _refusal(self, request: Request) -> Response | None:
        a2a, headers = self._a2a, request.headers
        if not self._welcomes(headers.get("host", "")):
            said = "This agent answers requests to this machine's own address only"
            return JSONResponse({"error": said}, 403)
        scheme, _, given = headers.get("authorization", "").partition(" ")
        carried = given.strip().encode("utf-8", "replace") if scheme.lower() == "bearer" else b""
        if a2a.token and not hmac.compare_digest(carried, a2a.token.encode()):
            said = "This agent needs its bearer token on every request"
            return JSONResponse({"error": said}, 401, {"WWW-Authenticate": "Bearer"})
        # Also what keeps a web page from calling it: a browser asks first, and is not allowed.
        kind = headers.get("content-type", "").partition(";")[0].strip().lower()
        if request.method == "POST" and kind != "application/json":
            said = "A request is JSON: Content-Type: application/json"
            return JSONResponse({"error": said}, 415)
        return None

    def _welcomes(self, host: str) -> bool:
        """Whether a request sent to ``host`` was meant for this server.

        Without a token it answers this machine only, and a web page open here could reach
        it under a name of its own that leads to this machine.
        """

        if self._a2a.token or self._a2a.options.open:
            return True
        name = urlsplit(f"//{host}").hostname or ""
        public = urlsplit(self._a2a.options.public_url).hostname
        return is_loopback(name) or bool(public and name == public)


__all__ = ["Server"]
