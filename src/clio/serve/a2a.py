"""Serving an agent over A2A: an HTTP server in the script's process, with an agent card.

One context (``contextId``) is one conversation of the agent, kept for later messages that
name it, also after the script was started again. A message is a task, which works in the
background: a caller may wait for it, stream it, come back for it or cancel it. A question
the agent asks pauses its task (``input-required``) until the next message that names the
task, which is the answer.

The server is the standard library's. It speaks JSON-RPC over HTTP with SSE streams, in the
spelling of protocol 0.3 or 1.0, whichever the caller's method names are of.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import queue
import re
import socket
import sys
import threading
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel

from clio.serve import a2a_wire as wire
from clio.serve.a2a_wire import RpcError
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
    from clio_agent.client.results import RunResult

logger = logging.getLogger("clio.serve")

_MAX_BODY = 10 * 1024 * 1024
#: How often a quiet stream says that it is still there.
_KEEPALIVE_S = 15.0
#: How long a cancelled task may take to stop before the caller is told that it still works.
_CANCEL_S = 25.0
#: Ended tasks a caller can still ask for.
_KEPT_TASKS = 1000
_SKILL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HOST_HEADER = re.compile(r"[A-Za-z0-9.-]+(:\d+)?|\[[0-9A-Fa-f:.]+\](:\d+)?")
_ENDED = frozenset({"completed", "failed", "canceled"})


@dataclass(frozen=True)
class A2ASkill:
    """Something the agent can do, as its card lists it for a caller that chooses an agent.

    Attributes:
        id: Its id, which a caller may require.
        description: What it does, for whoever decides to call the agent.
        name: Its name. Default: the id.
        tags: Words to find it by.
        examples: Messages it is for.
    """

    id: str
    description: str
    name: str = ""
    tags: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _SKILL_ID.fullmatch(self.id):
            raise ValueError(
                f"A2ASkill(id=...) is letters, digits, '.', '_' and '-'; got {self.id!r}"
            )
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError(f"A2ASkill({self.id!r}) needs a description of what it does")
        for name in ("tags", "examples"):
            if isinstance(getattr(self, name), str):
                raise TypeError(f"A2ASkill({name}=...) takes a list of texts")


@dataclass(frozen=True, kw_only=True)
class A2A:
    """Serve an agent over A2A, at an address with an agent card.

    Attributes:
        port: The port to listen on; ``0`` takes a free one (``serving.url`` says which).
        host: The address to listen on. Default: this machine only.
        token: What every request must carry as its bearer token.
        open: Answer anyone who reaches the address, without a token.
        name: The card's name. Default: the agent's.
        description: What the card says of the agent. Default: the agent's docstring.
        skills: What the card says the agent can do. Default: one skill, the agent itself.
        public_url: The address callers use, when it is not this one (behind a proxy).

    Raises:
        ValueError: Others can reach the address, and there is neither a token nor
            ``open=True``.
    """

    port: int
    host: str = "127.0.0.1"
    token: Secret | str | None = field(default=None, repr=False)
    open: bool = False
    name: str = ""
    description: str = ""
    skills: Sequence[A2ASkill] = ()
    public_url: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise TypeError(f"A2A(port=...) takes a number; got {self.port!r}")
        if not 0 <= self.port <= 65535:
            raise ValueError(f"A2A(port=...) is from 0 to 65535; got {self.port}")
        if self.token is not None and not isinstance(self.token, Secret | str):
            raise TypeError('A2A(token=...) takes a Secret, such as Secret.env("AGENT_TOKEN")')
        if isinstance(self.token, str):  # refuses an empty one
            object.__setattr__(self, "token", Secret(self.token))
        if not isinstance(self.open, bool):
            raise TypeError(f"A2A(open=...) is True or False; got {self.open!r}")
        if self.token is not None and self.open:
            raise ValueError("A2A(open=True) answers anyone, so it takes no token=")
        if any(not isinstance(skill, A2ASkill) for skill in self.skills):
            raise TypeError("A2A(skills=...) takes a list of A2ASkill(id, description)")
        ids = [skill.id for skill in self.skills]
        if twice := sorted({skill for skill in ids if ids.count(skill) > 1}):
            raise ValueError(f"A2A(skills=...) has two skills with the id {twice[0]!r}")
        if self.public_url:
            parts = urlsplit(self.public_url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"A2A(public_url=...) is an http(s) URL; got {self.public_url!r}")
            if parts.query or parts.fragment or parts.username or parts.password:
                raise ValueError("A2A(public_url=...) has an address and a path, nothing more")
        reached = [
            where
            for where in (self.host, urlsplit(self.public_url).hostname or "")
            if where and not _is_loopback(where)
        ]
        if reached and self.token is None and not self.open:
            raise ValueError(
                f"A2A would let anyone who can reach {reached[0]} run this agent. Give "
                'token=Secret.env("AGENT_TOKEN"), which a caller must send, or say open=True.'
            )

    def _server(self, agent: Agent, settings: dict[str, Any]) -> _Server:
        return _Server(self, agent, settings)


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


# --------------------------------------------------------------------------- #
# tasks
# --------------------------------------------------------------------------- #


class _Task:
    """One message a caller sent, and the :class:`Caller` the agent asks while it works."""

    def __init__(self, context: str) -> None:
        self.id = uuid4().hex
        self.context = context
        self.turn = Turn()
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._state = "submitted"
        self._said = ""
        self._answer = ""
        self._data: Any = None
        self._block = ""
        self._cancelling = False
        self._replies: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._watching: list[queue.SimpleQueue[dict[str, Any]]] = []

    @property
    def ended(self) -> bool:
        return self._state in _ENDED

    @property
    def asks(self) -> bool:
        return self._state == "input-required"

    # -- for the caller ------------------------------------------------------ #

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot()

    def _snapshot(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": "task",
            "id": self.id,
            "contextId": self.context,
            "status": wire.status(self._state, self._said, self.id, self.context),
        }
        if self._answer or self._data is not None:
            out["artifacts"] = [wire.artifact(self._answer, self._data)]
        return out

    def settled(self, seconds: float | None = None) -> bool:
        """Wait until the task ended or asks something; whether it did in time."""

        with self._changed:
            return self._changed.wait_for(lambda: self.ended or self.asks, seconds)

    def watch(self, *, reply: str | None = None) -> Iterator[dict[str, Any] | None]:
        """The task as it is, then its updates until it ends or asks something.

        ``None`` says that nothing happened for a while. ``reply`` answers what it asks,
        and the updates are those from then on.

        Raises:
            RpcError: There is a ``reply``, and the task asks nothing.
        """

        updates: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        with self._lock:
            if reply is not None:
                self._reply(reply)
            first = self._snapshot()
            over = self.ended or self.asks
            if not over:
                self._watching.append(updates)
        return self._updates(first, None if over else updates)

    def _updates(
        self, first: dict[str, Any], updates: queue.SimpleQueue[dict[str, Any]] | None
    ) -> Iterator[dict[str, Any] | None]:
        try:
            yield first
            while updates is not None:
                try:
                    update = updates.get(timeout=_KEEPALIVE_S)
                except queue.Empty:
                    yield None
                    continue
                yield update
                if update.get("final"):
                    return
        finally:
            with self._lock:
                if updates is not None and updates in self._watching:
                    self._watching.remove(updates)

    def reply(self, text: str) -> None:
        with self._lock:
            self._reply(text)

    def _reply(self, text: str) -> None:
        if not self.asks:
            now = f"is {self._state}" if self.ended else "is still working"
            raise RpcError(
                wire.NOT_SUPPORTED,
                f"Task {self.id} {now} and asks nothing. Leave taskId out to send a new message "
                "to its context.",
            )
        self._said = self._answer = self._block = ""
        self._move("working")
        self._replies.put(text)

    def cancel(self) -> None:
        """Stop the work, and wait a moment for it to have stopped.

        Raises:
            RpcError: The task has ended.
        """

        with self._lock:
            if self.ended:
                raise RpcError(wire.TASK_NOT_CANCELABLE, f"Task {self.id} is already {self._state}")
            self._cancelling = True
        self._replies.put(None)
        self.turn.cancel()
        with self._changed:
            self._changed.wait_for(lambda: self.ended, _CANCEL_S)

    # -- for the agent (Caller) ---------------------------------------------- #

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
            if self._cancelling or self.ended:
                return Deny("The caller cancelled the task.")
            self._said = "\n".join(lines)
            self._move("input-required")
        try:
            answer = self._replies.get(timeout=seconds)
        except queue.Empty:
            with self._lock:
                self._said = ""
                self._move("working")
            return Deny(f"The caller did not answer within {seconds:g} s.")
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

    # -- for the turn -------------------------------------------------------- #

    def begin(self) -> None:
        with self._lock:
            self._move("working")

    def report(self, seen: Text | ToolCall) -> None:
        """Stream the agent's text; its thoughts and tool calls are not a caller's."""

        if isinstance(seen, ToolCall) or seen.thought:
            return
        with self._lock:
            text = seen.text
            if self._answer and seen.block != self._block:
                text = f"\n\n{text}"
            self._block = seen.block
            first, self._answer = not self._answer, self._answer + text
            self._put_artifact(text, append=not first)

    def finish(self, result: RunResult, *, typed: bool) -> None:
        """The run ended: its answer is the task's, whatever was said on the way.

        Raises:
            OutputUnavailable: It is ``typed``, and the agent gave no such value.
        """

        error = result.error
        output = result.output if typed and result.status == Status.completed else None
        value = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
        with self._lock:
            if result.status == Status.completed:
                if self._answer != result.text or value is not None:
                    self._answer, self._data = result.text, value
                    self._put_artifact(result.text, append=False)
                self._move("completed")
                return
            stopped = result.status == Status.cancelled and self._cancelling
            why = f"{error.error}: {error.message}" if error else str(result.status)
            self._said = "" if stopped else why
            self._move("canceled" if stopped else "failed")

    def fail(self, said: str) -> None:
        with self._lock:
            self._said = said
            self._move("failed")

    def _put_artifact(self, text: str, *, append: bool) -> None:
        self._publish(
            {
                "kind": "artifact-update",
                "artifact": wire.artifact(text, None if append else self._data),
                "append": append,
            }
        )

    def _move(self, state: str) -> None:
        self._state = state
        self._publish(
            {
                "kind": "status-update",
                "status": wire.status(state, self._said, self.id, self.context),
                "final": self.ended or self.asks,
            }
        )
        self._changed.notify_all()

    def _publish(self, update: dict[str, Any]) -> None:
        for watching in self._watching:
            watching.put({"taskId": self.id, "contextId": self.context, **update})


class _Context:
    """A caller's context: the conversation behind it, and the task it works on."""

    def __init__(self, id: str, *, named: bool) -> None:  # noqa: A002 - the protocol's word
        self.id = id
        #: Whether the caller gave the id, so that it may be of an earlier start.
        self.named = named
        self.conversation: Conversation | None = None
        self.task: _Task | None = None


# --------------------------------------------------------------------------- #
# the server
# --------------------------------------------------------------------------- #


class _Server:
    """The HTTP server of one served agent, and the tasks of its callers."""

    def __init__(self, options: A2A, agent: Agent, settings: dict[str, Any]) -> None:
        self.options = options
        self.service = Service(agent, settings, by="a2a", attends=False)
        self.token = options.token.reveal() if isinstance(options.token, Secret) else ""
        spec = type(agent).spec()
        self._card = {
            "name": options.name or spec.name,
            "description": options.description or spec.description or spec.role or spec.name,
            "version": spec.version,
        }
        self._skills = tuple(options.skills) or (
            A2ASkill(spec.id, self._card["description"], self._card["name"]),
        )
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._contexts: dict[str, _Context] = {}
        self._tasks: OrderedDict[str, _Task] = OrderedDict()
        self._http: _Http | None = None

    # -- life ----------------------------------------------------------------- #

    def start(self) -> None:
        http = _Http(self)  # a taken port fails before anything else is started
        try:
            self.service.ready()
        except BaseException:
            http.server_close()
            raise
        self._http = http
        threading.Thread(target=http.serve_forever, name="clio-a2a", daemon=True).start()

    def stop(self) -> None:
        if self._http is not None:
            self._http.shutdown()
            self._http.server_close()
        self.service.close()
        self.done.set()

    @property
    def url(self) -> str:
        if self.options.public_url:
            return self.options.public_url
        assert self._http is not None
        host = self.options.host.strip("[]")
        shown = f"[{host}]" if ":" in host else host
        return f"http://{shown}:{self._http.server_address[1]}/"

    def says(self) -> str:
        """What the script's author is told when it starts."""

        where = self.url.rstrip("/") + wire.CARD_PATHS[0]
        needs = "callers need the bearer token" if self.token else "callers need no token"
        return f"over A2A at {self.url}; its card is {where}; {needs}"

    def path(self, asked: str) -> str:
        """``asked`` without the path of ``public_url``, which a proxy may leave on."""

        path = asked.partition("?")[0]
        prefix = urlsplit(self.options.public_url).path.rstrip("/")
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            path = path[len(prefix) :]
        return path or "/"

    def card(self, host: str) -> dict[str, Any]:
        """The card for a caller that reached this server as ``host``, its Host header."""

        url = self.url
        if not self.options.public_url and _HOST_HEADER.fullmatch(host):
            url = f"http://{host}/"
        return wire.card(**self._card, url=url, skills=self._skills, bearer=bool(self.token))

    def welcomes(self, host: str) -> bool:
        """Whether a request sent to ``host`` was meant for this server.

        Without a token it answers this machine only, and a web page open here could reach
        it under a name of its own that leads to this machine.
        """

        if self.token or self.options.open:
            return True
        name = urlsplit(f"//{host}").hostname or ""
        public = urlsplit(self.options.public_url).hostname
        return _is_loopback(name) or bool(public and name == public)

    # -- requests ------------------------------------------------------------- #

    def call(self, asks: str, params: dict[str, Any]) -> dict[str, Any]:
        """The task that answers ``send``, ``get`` or ``cancel``."""

        if asks == "send":
            return self._send(params)
        task = self._find(params.get("id"))
        if asks == "cancel":
            task.cancel()
        return task.snapshot()

    def stream(self, asks: str, params: dict[str, Any]) -> Iterator[dict[str, Any] | None]:
        """The updates that answer ``stream`` and ``watch``."""

        if asks == "watch":
            return self._find(params.get("id")).watch()
        task, text, starts = self._addressed(params)
        if not starts:
            return task.watch(reply=text)
        updates = task.watch()
        self._start(task, text)
        return updates

    def _send(self, params: dict[str, Any]) -> dict[str, Any]:
        options = params.get("configuration")
        options = options if isinstance(options, dict) else {}
        waits = options.get("blocking") is not False and not options.get("returnImmediately")
        task, text, starts = self._addressed(params)
        if starts:
            self._start(task, text)
        else:
            task.reply(text)
        if waits:
            task.settled()
        return task.snapshot()

    def _find(self, task_id: Any) -> _Task:
        with self._lock:
            task = self._tasks.get(task_id) if isinstance(task_id, str) else None
        if task is None:
            raise RpcError(wire.TASK_NOT_FOUND, f"There is no task {task_id!r} here")
        return task

    def _addressed(self, params: dict[str, Any]) -> tuple[_Task, str, bool]:
        """The task a message is for, its text, and whether the task is a new one."""

        message = params.get("message")
        text = wire.text_of(message)
        assert isinstance(message, dict)
        named = message.get("contextId") or ""
        if not isinstance(named, str) or len(named) > 256:
            raise RpcError(wire.INVALID_PARAMS, "message.contextId is a text of 256 characters")
        if message.get("taskId"):
            task = self._find(message["taskId"])
            if named and named != task.context:
                raise RpcError(
                    wire.INVALID_PARAMS, f"Task {task.id} belongs to another context than {named!r}"
                )
            return task, text, False
        with self._lock:
            context = self._contexts.get(named) if named else None
            if context is None:
                context = _Context(named or uuid4().hex, named=bool(named))
                self._contexts[context.id] = context
            at_work = context.task
            if at_work is not None and not at_work.ended:
                asks = " and asks something" if at_work.asks else ""
                raise RpcError(
                    wire.NOT_SUPPORTED,
                    f"This context still works on task {at_work.id}{asks}. Answer it with its "
                    "taskId, wait for it or cancel it; other work goes to a context of its own.",
                )
            context.task = task = _Task(context.id)
            self._tasks[task.id] = task
            for old in list(self._tasks.values())[: max(0, len(self._tasks) - _KEPT_TASKS)]:
                if old.ended:
                    del self._tasks[old.id]
        return task, text, True

    def _start(self, task: _Task, text: str) -> None:
        name = f"clio-a2a-{task.id[:8]}"
        threading.Thread(target=self._work, args=(task, text), name=name, daemon=True).start()

    def _work(self, task: _Task, text: str) -> None:
        context = self._contexts[task.context]
        try:
            task.begin()
            asker = _Asker(context)
            if context.conversation is None:
                earlier = (
                    self.service.find(self.service.ready(), context.id) if context.named else ""
                )
                context.conversation = self.service.open(
                    asker, session_id=earlier, context=context.id
                )
            result = task.turn.run(context.conversation, text, task.report)
            task.finish(result, typed=self.service.typed)
        except OutputUnavailable as exc:
            task.fail(f"output_unavailable: {exc}")
        except Exception:  # the caller is told less: the reason may name this machine's files
            logger.exception("task %s of context %s failed", task.id, context.id)
            task.fail(
                "agent_unavailable: The agent could not run. Whoever serves it finds the reason "
                "where its script writes its errors."
            )


class _Asker:
    """The :class:`Caller` of a whole context: whatever is asked is asked in its task."""

    def __init__(self, context: _Context) -> None:
        self._context = context

    def _task(self) -> _Task:
        assert self._context.task is not None
        return self._context.task

    def question(self, asked: AskedQuestion, seconds: float) -> str | Deny:
        return self._task().question(asked, seconds)

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny:
        return self._task().permission(asked, seconds)

    def input(self, asked: AskedInput, seconds: float) -> dict[str, Any] | Deny:
        return self._task().input(asked, seconds)


class _Http(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, a2a: _Server) -> None:
        self.a2a = a2a
        host = a2a.options.host.strip("[]")
        if ":" in host:
            self.address_family = socket.AF_INET6
        try:
            super().__init__((host, a2a.options.port), _Handler)
        except OSError as exc:
            where = f"{host} port {a2a.options.port}"
            said = f"A2A cannot listen at {where}: {exc.strerror or exc}"
            raise OSError(exc.errno, said) from exc

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Say nothing when a caller hangs up before its answer; report anything else."""

        if isinstance(sys.exception(), ConnectionError):
            logger.debug("a2a caller %s left before its answer", client_address)
            return
        super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "clio"
    sys_version = ""
    timeout = 60  # for a connection that says nothing, not for work under way
    server: _Http

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's
        logger.debug("a2a %s", format % args)

    # -- in ------------------------------------------------------------------- #

    def do_GET(self) -> None:
        a2a = self.server.a2a
        if not self._admitted():
            return
        if a2a.path(self.path) not in wire.CARD_PATHS:
            self._refuse(404, f"There is nothing here. The agent card is at {wire.CARD_PATHS[0]}")
            return
        self._json(200, a2a.card(self.headers.get("Host") or ""))

    def do_POST(self) -> None:
        a2a = self.server.a2a
        length = self.headers.get("Content-Length") or ""
        if not length.isdigit() or int(length) > _MAX_BODY:
            self._refuse(413, f"A request has a Content-Length of at most {_MAX_BODY} bytes")
            return
        if not self._admitted():
            return
        body = self.rfile.read(int(length))
        if a2a.path(self.path) != "/":
            self._refuse(404, "Requests go to the url of the agent card")
            return
        # Also what keeps a web page from calling it: a browser asks first, and is not allowed.
        if self.headers.get_content_type() != "application/json":
            self._refuse(415, "A request is JSON: Content-Type: application/json")
            return
        self._rpc(body)

    def _admitted(self) -> bool:
        """Refuse a request without the token, or meant for another server."""

        a2a = self.server.a2a
        if not a2a.welcomes(self.headers.get("Host") or ""):
            self._refuse(403, "This agent answers requests to this machine's own address only")
            return False
        scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
        carried = given.strip().encode("utf-8", "replace") if scheme.lower() == "bearer" else b""
        if a2a.token and not hmac.compare_digest(carried, a2a.token.encode()):
            self._refuse(401, "This agent needs its bearer token on every request")
            return False
        return True

    def _rpc(self, body: bytes) -> None:
        request_id: Any = None
        try:
            try:
                request = json.loads(body)
            except ValueError:
                raise RpcError(wire.PARSE_ERROR, "The request is not JSON") from None
            if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                raise RpcError(wire.INVALID_REQUEST, "The request is not a JSON-RPC 2.0 request")
            request_id = request.get("id")
            params = request.get("params")
            params = params if isinstance(params, dict) else {}
            asks, v1 = _asked(request["method"])
            if asks in ("stream", "watch"):
                self._events(request_id, self.server.a2a.stream(asks, params), v1)
                return
            result = self.server.a2a.call(asks, params)
            if v1:
                result = wire.event_v1(result) if asks == "send" else wire.as_v1(result)
            self._json(200, {"jsonrpc": "2.0", "id": request_id, "result": result})
        except RpcError as exc:
            self._error(request_id, exc.code, str(exc))
        except OSError:
            self.close_connection = True  # the caller left; its task goes on
        except Exception:
            logger.exception("a request could not be answered")
            self._error(request_id, wire.INTERNAL_ERROR, "The agent's server failed")

    # -- out ------------------------------------------------------------------ #

    def _error(self, request_id: Any, code: int, message: str) -> None:
        error = {"code": code, "message": message}
        self._json(200, {"jsonrpc": "2.0", "id": request_id, "error": error})

    def _refuse(self, status: int, why: str) -> None:
        self.close_connection = True  # what the request still sends is not read
        self._json(status, {"error": why})

    def _json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _events(self, request_id: Any, updates: Iterator[dict[str, Any] | None], v1: bool) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for update in updates:
            if update is None:
                self.wfile.write(b": still working\n\n")
            else:
                result = wire.event_v1(update) if v1 else update
                frame = {"jsonrpc": "2.0", "id": request_id, "result": result}
                self.wfile.write(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()


def _asked(method: str) -> tuple[str, bool]:
    """What ``method`` asks for, and whether it is spelled as in protocol 1.0.

    Raises:
        RpcError: This server does not answer it.
    """

    if method in wire.METHODS:
        return wire.METHODS[method]
    if "pushnotification" in method.lower():
        raise RpcError(wire.PUSH_NOT_SUPPORTED, "This agent sends no push notifications")
    if method in ("tasks/list", "ListTasks"):
        raise RpcError(
            wire.NOT_SUPPORTED, "Tasks are not listed: a caller sees only those it has the id of"
        )
    raise RpcError(wire.METHOD_NOT_FOUND, f"This agent does not answer {method!r}")


__all__ = ["A2A", "A2ASkill"]
