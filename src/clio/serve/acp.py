"""Serving an agent over ACP: the script is a program an editor starts and talks to.

Protocol version 1: JSON-RPC, one message a line, on the process's stdin and stdout. An ACP
session is one conversation of the agent, in the folder the client names, and its id is the
CLIO session's, so a client can load it again later. The client is a person's interface:
permissions and questions go to it, unless the script's ``attended=`` answers them.

Nothing else may write to stdout, so for as long as it serves, what the script or a program
it starts prints goes to stderr.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import queue
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from clio.serve.acp_wire import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    KINDS,
    METHOD_NOT_FOUND,
    NOT_FOUND,
    PARSE_ERROR,
    PROTOCOL_VERSION,
    Prompt,
    RpcError,
    as_asked,
    form_field,
    read_prompt,
    replay,
    stop_reason,
    tool_update,
)
from clio.serve.conversation import Conversation, Service, Text, ToolCall, Turn
from clio_agent.client.attended import Allow, AskedInput, AskedPermission, AskedQuestion, Deny
from clio_agent.client.errors import ClioSDKError
from clio_agent.client.names import InputKind

if TYPE_CHECKING:
    from clio.agent import Agent

logger = logging.getLogger("clio.serve")


#: How long a permission request waits for the event that names its tool call.
_CALL_S = 3.0
_NO_FORMS = (
    "This client cannot show a question. Ask in your answer instead, or go ahead on your best "
    "judgment and say what you decided."
)


@dataclass(frozen=True)
class ACP:
    """Serve an agent over ACP, on this process's stdin and stdout.

    A client such as an editor starts the script as a program. Its folder is the agent's
    workspace, and its person answers the agent.
    """

    def _server(self, agent: Agent, settings: dict[str, Any]) -> _Server:
        return _Server(agent, settings)


class _Closed(Exception):
    """The request the client was asked ended without its answer."""


# --------------------------------------------------------------------------- #
# the process's stdin and stdout
# --------------------------------------------------------------------------- #


class _Pipes:
    """The protocol's two streams, taken from everything else in the process."""

    def __init__(self) -> None:
        sys.stdout.flush()
        self._kept = (os.dup(0), os.dup(1))
        self.inbound: BinaryIO = os.fdopen(os.dup(0), "rb")
        self._outbound: BinaryIO = os.fdopen(os.dup(1), "wb")
        self._lock = threading.Lock()
        nothing = os.open(os.devnull, os.O_RDONLY)
        os.dup2(nothing, 0)
        os.close(nothing)
        os.dup2(2, 1)

    def send(self, message: dict[str, Any]) -> None:
        line = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode() + b"\n"
        with self._lock:
            self._outbound.write(line)
            self._outbound.flush()

    def restore(self) -> None:
        sys.stdout.flush()
        for number, kept in enumerate(self._kept):
            os.dup2(kept, number)
            os.close(kept)


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #


class _Session:
    """One ACP session, and the :class:`Caller` its agent asks: the client's person."""

    def __init__(self, server: _Server, cwd: str) -> None:
        self._server = server
        self.cwd = cwd
        self.conversation: Conversation | None = None
        self.turn: Turn | None = None
        self._changed = threading.Condition()
        #: The tool calls of the turn as last reported, and those a permission was asked for.
        self._calls: dict[str, ToolCall] = {}
        self._asked: set[str] = set()
        #: MCP servers the client offered and the agent does not use; said once, then empty.
        self.unused_servers: list[str] = []

    @property
    def id(self) -> str:
        assert self.conversation is not None
        return self.conversation.id

    # -- running -------------------------------------------------------------- #

    def begin(self) -> Turn:
        with self._changed:
            if self.turn is not None:
                raise RpcError(INVALID_REQUEST, "This session still works on its last prompt")
            self._calls.clear()
            self._asked.clear()
            self.turn = Turn()
            return self.turn

    def end(self) -> None:
        with self._changed:
            self.turn = None
        self._server.withdraw(self)

    def cancel(self) -> None:
        """Stop the prompt under way; without one there is nothing to do."""

        turn = self.turn
        self._server.withdraw(self)
        if turn is not None:
            turn.cancel()

    def update(self, update: dict[str, Any]) -> None:
        self._server.notify("session/update", {"sessionId": self.id, "update": update})

    def report(self, seen: Text | ToolCall) -> None:
        if isinstance(seen, Text):
            kind = "agent_thought_chunk" if seen.thought else "agent_message_chunk"
            content = {"type": "text", "text": seen.text}
            self.update({"sessionUpdate": kind, "messageId": seen.block, "content": content})
            return
        with self._changed:
            new = seen.id not in self._calls
            self._calls[seen.id] = seen
            self._changed.notify_all()
            # Sent under the lock: a permission request names the call after this.
            self.update(tool_update(seen, new=new))

    # -- asking (Caller) ------------------------------------------------------ #

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny:
        call = self._call_of(asked)
        tool_call: dict[str, Any] = {
            "toolCallId": call.id if call else f"permission_{time.monotonic_ns()}",
            "title": call.title if call else asked.summary or asked.tool,
            "kind": KINDS.get(asked.tool, "other"),
            "status": "pending",
            "rawInput": asked.input,
        }
        if asked.path:
            tool_call["locations"] = [{"path": os.path.join(self.cwd, asked.path)}]
        options = [
            {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
            {
                "optionId": "allow_session",
                "name": "Allow for this session",
                "kind": "allow_always",
            },
            {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
        ]
        params = {"sessionId": self.id, "toolCall": tool_call, "options": options}
        try:
            answer = self._server.ask(self, "session/request_permission", params, seconds)
        except _Closed as closed:
            return Deny(str(closed))
        outcome = answer.get("outcome")
        chosen = outcome.get("optionId") if isinstance(outcome, dict) else None
        if chosen in ("allow", "allow_session"):
            return Allow(for_session=chosen == "allow_session")
        return Deny("The person refused it." if chosen else "The person closed the request.")

    def question(self, asked: AskedQuestion, seconds: float) -> str | Deny:
        field: dict[str, Any] = {"type": "string", "title": "Answer"}
        message = asked.prompt
        if asked.options and not asked.allow_text:
            field["oneOf"] = [
                {
                    "const": option.value or option.label,
                    "title": option.label or option.value,
                    **({"description": option.description} if option.description else {}),
                }
                for option in asked.options
            ]
        elif asked.options:
            message += "".join(f"\n- {option.label or option.value}" for option in asked.options)
        schema = {"type": "object", "properties": {"answer": field}, "required": ["answer"]}
        content = self._form(message, schema, seconds)
        if isinstance(content, Deny):
            return content
        answer = content.get("answer")
        return answer if isinstance(answer, str) else Deny("The person gave no answer.")

    def input(self, asked: AskedInput, seconds: float) -> Mapping[str, Any] | Allow | Deny:
        message = "\n".join(filter(None, (asked.title, asked.prompt)))
        if asked.kind is InputKind.url:
            params = {"mode": "url", "message": message, "url": asked.url}
            params["elicitationId"] = f"url_{time.monotonic_ns()}"
            answered = self._elicit(params, seconds)
            return answered if isinstance(answered, Deny) else Allow()
        if asked.kind is InputKind.connector:  # its values may be secrets, kept in CLIO
            return Deny(f"{asked.title or 'A connector'} has to be set up in CLIO first.")
        properties = {row["name"]: form_field(row) for row in asked.fields}
        required = [row["name"] for row in asked.fields if row.get("required")]
        schema = {"type": "object", "properties": properties, "required": required}
        content = self._form(message, schema, seconds)
        return content if isinstance(content, Deny) else as_asked(asked.fields, content)

    def _form(self, message: str, schema: dict[str, Any], seconds: float) -> dict[str, Any] | Deny:
        params = {"mode": "form", "message": message, "requestedSchema": schema}
        return self._elicit(params, seconds)

    def _elicit(self, params: dict[str, Any], seconds: float) -> dict[str, Any] | Deny:
        if not self._server.shows(params["mode"]):
            return Deny(_NO_FORMS)
        try:
            answer = self._server.ask(
                self, "elicitation/create", {"sessionId": self.id, **params}, seconds
            )
        except _Closed as closed:
            return Deny(str(closed))
        if answer.get("action") != "accept":
            return Deny("The person declined to answer.")
        content = answer.get("content")
        return dict(content) if isinstance(content, dict) else {}

    def _call_of(self, asked: AskedPermission) -> ToolCall | None:
        """The reported tool call that ``asked`` holds up; none for a subagent's."""

        if asked.session_id != self.id:
            return None

        def waiting() -> ToolCall | None:
            calls = [
                call
                for call in self._calls.values()
                if call.status == "pending"
                and call.tool == asked.tool
                and call.id not in self._asked
            ]
            same = [call for call in calls if call.input == asked.input]
            return next(iter(same or calls), None)

        with self._changed:
            call = self._changed.wait_for(waiting, _CALL_S)
            if call is not None:
                self._asked.add(call.id)
            return call


# --------------------------------------------------------------------------- #
# the server
# --------------------------------------------------------------------------- #


class _Server:
    """The program an ACP client started: its requests in, the agent's work out."""

    def __init__(self, agent: Agent, settings: dict[str, Any]) -> None:
        if settings.get("workspace") is not None:
            raise ValueError(
                "An ACP client names the folder the agent works in: leave workspace= out"
            )
        self.service = Service(agent, settings, by="acp", attends=True)
        spec = type(agent).spec()
        self._info = {"name": spec.id, "title": spec.name, "version": spec.version}
        self.done = threading.Event()
        self._pipes: _Pipes | None = None
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        self._client: dict[str, Any] = {}
        self._asked = 0
        #: The prompts being answered: the session of each, by the client's request id.
        self._prompts: dict[Any, _Session] = {}
        #: The requests the client has not answered yet, with whose they are.
        self._open: dict[str, tuple[_Session, queue.SimpleQueue[dict[str, Any] | None]]] = {}
        self._warming: threading.Thread | None = None

    # -- life ----------------------------------------------------------------- #

    def start(self) -> None:
        self._pipes = _Pipes()
        # A client waits a while for its first session: what that needs starts now.
        self._warming = threading.Thread(target=self._warm, name="clio-acp-connect", daemon=True)
        self._warming.start()
        threading.Thread(target=self._listen, name="clio-acp", daemon=True).start()

    def stop(self) -> None:
        for session in list(self._sessions.values()):
            self.withdraw(session)
        self.service.close()
        if self._pipes is not None:
            self._pipes.restore()
        self.done.set()

    @property
    def url(self) -> str:
        return ""

    def says(self) -> str:
        return "over ACP on stdin and stdout, for a client that started this program"

    def _warm(self) -> None:
        try:
            self.service.ready()
        except Exception:
            logger.exception("the agent cannot run yet, which its client is told when it asks")

    # -- out ------------------------------------------------------------------ #

    def _send(self, message: dict[str, Any]) -> None:
        assert self._pipes is not None
        try:
            self._pipes.send(message)
        except (OSError, ValueError):  # the client is gone, and closed its end
            self.done.set()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"method": method, "params": params})

    def shows(self, mode: str) -> bool:
        """Whether the client said that it can show a ``form`` or open a ``url``."""

        shown = self._client.get("elicitation")
        return isinstance(shown, dict) and isinstance(shown.get(mode), dict)

    def ask(
        self, session: _Session, method: str, params: dict[str, Any], seconds: float
    ) -> dict[str, Any]:
        """The client's answer to a request of ours.

        Raises:
            _Closed: The turn ended first, the client failed, or it took too long.
        """

        answers: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        with self._lock:
            self._asked += 1
            key = f"ask-{self._asked}"
            self._open[key] = (session, answers)
        self._send({"id": key, "method": method, "params": params})
        try:
            answer = answers.get(timeout=seconds)
        except queue.Empty:
            self._withdraw(key)
            raise _Closed(f"The person did not answer within {seconds:g} s.") from None
        finally:
            with self._lock:
                self._open.pop(key, None)
        if answer is None:
            raise _Closed("The run was stopped before an answer came.")
        if error := answer.get("error"):
            said = error.get("message") if isinstance(error, dict) else error
            logger.warning("the ACP client did not answer %s: %s", method, said)
            raise _Closed(f"The client could not ask the person: {said}")
        result = answer.get("result")
        return dict(result) if isinstance(result, dict) else {}

    def withdraw(self, session: _Session) -> None:
        """Take back what ``session`` still asks: its turn is over."""

        with self._lock:
            keys = [key for key, (whose, _answers) in self._open.items() if whose is session]
        for key in keys:
            self._withdraw(key)

    def _withdraw(self, key: str) -> None:
        with self._lock:
            waiting = self._open.pop(key, None)
        if waiting is not None:
            self.notify("$/cancel_request", {"requestId": key})
            waiting[1].put(None)

    # -- in ------------------------------------------------------------------- #

    def _listen(self) -> None:
        assert self._pipes is not None
        try:
            for line in self._pipes.inbound:
                if line.strip():
                    self._receive(line)
        except (OSError, ValueError):
            logger.debug("the ACP client's end closed", exc_info=True)
        finally:
            self.done.set()

    def _receive(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            self._send({"id": None, "error": {"code": PARSE_ERROR, "message": "Not JSON"}})
            return
        method = message.get("method") if isinstance(message, dict) else None
        if isinstance(message, dict) and method is None and "id" in message:
            with self._lock:
                waiting = self._open.get(str(message["id"]))
            if waiting is not None:
                waiting[1].put(message)
            return
        if not isinstance(method, str):
            error = {"code": INVALID_REQUEST, "message": "Not a JSON-RPC 2.0 message"}
            self._send({"id": None, "error": error})
            return
        if not isinstance(message.get("id"), str | int | None):
            error = {"code": INVALID_REQUEST, "message": "A request's id is text or a number"}
            self._send({"id": None, "error": error})
            return
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" in message:
            request_id = message["id"]
            try:
                # Here, in the order they came: a cancel must find the prompt before it.
                does = self._handler(method, params, request_id)
            except RpcError as exc:
                self._fail(request_id, exc)
                return
            work = functools.partial(self._answer, request_id, method, does)
        else:
            # Here, before the next line is read: a client may send a cancel and leave at
            # once, and the run must be stopped at the server before this program ends.
            self._heed(method, params)
            return
        # On a thread of its own: a prompt takes long, and what follows must pass it.
        threading.Thread(target=work, name=f"clio-acp-{method}", daemon=True).start()

    def _heed(self, method: str, params: dict[str, Any]) -> None:
        """A notification of the client's."""

        session: _Session | None = None
        if method == "session/cancel":
            session = self._sessions.get(str(params.get("sessionId") or ""))
        elif method == "$/cancel_request" and isinstance(params.get("requestId"), str | int):
            with self._lock:
                session = self._prompts.get(params["requestId"])
        if session is None:
            return
        try:
            session.cancel()
        except ClioSDKError as exc:
            logger.warning("the run in session %s was not cancelled: %s", session.id, exc)

    def _handler(
        self, method: str, params: dict[str, Any], request_id: Any
    ) -> Callable[[], dict[str, Any]]:
        """What answers a request.

        Raises:
            RpcError: It cannot be answered.
        """

        if method == "session/prompt":
            session = self._sessions.get(str(params.get("sessionId") or ""))
            if session is None:
                raise RpcError(NOT_FOUND, f"There is no session {params.get('sessionId')!r}")
            prompt = read_prompt(params.get("prompt"))
            turn = session.begin()
            with self._lock:
                self._prompts[request_id] = session
            return functools.partial(self._prompt, session, turn, prompt, request_id)
        handlers = {
            "initialize": self._initialize,
            "authenticate": self._authenticate,
            "session/new": self._new,
            "session/load": self._load,
        }
        if method not in handlers:
            raise RpcError(METHOD_NOT_FOUND, f"This agent does not answer {method!r}")
        return functools.partial(handlers[method], params)

    def _answer(self, request_id: Any, method: str, does: Callable[[], dict[str, Any]]) -> None:
        try:
            result = does()
        except RpcError as exc:
            self._fail(request_id, exc)
        except (ClioSDKError, OSError, ValueError, TypeError) as exc:
            # The client's person is on this machine, and may be who has to fix it.
            logger.warning("%s failed: %s", method, exc)
            self._fail(request_id, RpcError(INTERNAL_ERROR, str(exc)))
        except Exception:
            logger.exception("%s failed", method)
            said = "The agent failed; what its program wrote to stderr says why"
            self._fail(request_id, RpcError(INTERNAL_ERROR, said))
        else:
            self._send({"id": request_id, "result": result})

    def _fail(self, request_id: Any, exc: RpcError) -> None:
        error: dict[str, Any] = {"code": exc.code, "message": str(exc)}
        if exc.data is not None:
            error["data"] = exc.data
        self._send({"id": request_id, "error": error})

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        capabilities = params.get("clientCapabilities")
        self._client = dict(capabilities) if isinstance(capabilities, dict) else {}
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentInfo": self._info,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
                "mcpCapabilities": {"http": False, "sse": False},
            },
            "authMethods": [],
        }

    def _authenticate(self, params: dict[str, Any]) -> dict[str, Any]:
        said = f"This agent has no way to sign in, and needs none: {params.get('methodId')!r}"
        raise RpcError(INVALID_PARAMS, said)

    def _place(self, params: dict[str, Any]) -> str:
        """The folder the client names, once the agent is known to be able to run."""

        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise RpcError(INVALID_PARAMS, "cwd must be the absolute path of a folder")
        assert self._warming is not None
        self._warming.join()
        return cwd

    @staticmethod
    def _unused_servers(params: dict[str, Any]) -> list[str]:
        """The names of the MCP servers a client offers, which this agent does not use.

        ACP gives an agent no way to decline them, and an editor sends the ones its person
        configured to every agent. Refusing the session would lock that person out, so the
        session opens and its first answer says which servers are not used.
        """

        servers = params.get("mcpServers")
        rows = servers if isinstance(servers, list) else []
        names = [str(row.get("name")) for row in rows if isinstance(row, dict)]
        if names:
            logger.warning(
                "the ACP client's MCP servers (%s) are not used: an agent has those its class "
                "defines (mcp = [McpServer(...)])",
                ", ".join(names),
            )
        return names

    def _new(self, params: dict[str, Any]) -> dict[str, Any]:
        cwd = self._place(params)
        session = _Session(self, cwd)
        session.unused_servers = self._unused_servers(params)
        session.conversation = self.service.open(session, workspace=cwd)
        with self._lock:
            self._sessions[session.id] = session
        return {"sessionId": session.id}

    def _load(self, params: dict[str, Any]) -> dict[str, Any]:
        cwd = self._place(params)
        wanted = str(params.get("sessionId") or "")
        session = self._sessions.get(wanted)
        if session is None:
            client = self.service.ready()
            if not wanted or not self.service.serves(client, wanted):
                raise RpcError(NOT_FOUND, f"This agent has no session {wanted!r}")
            session = _Session(self, cwd)
            session.unused_servers = self._unused_servers(params)
            session.conversation = self.service.open(session, session_id=wanted)
            with self._lock:
                self._sessions[session.id] = session
        assert session.conversation is not None
        messages = session.conversation.chat.client.messages.list(session.id)
        for update in replay(messages[::-1]):  # the list is newest first
            session.update(update)
        return {}

    def _prompt(
        self, session: _Session, turn: Turn, prompt: Prompt, request_id: Any
    ) -> dict[str, Any]:
        assert session.conversation is not None
        if session.unused_servers:
            names, session.unused_servers = ", ".join(session.unused_servers), []
            said = (
                f"Note: this agent does not use the MCP servers your client offered ({names}). "
                "It has the ones its own script defines.\n\n"
            )
            chunk = {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": said},
            }
            session.update(chunk)
        try:
            with tempfile.TemporaryDirectory(prefix="clio-acp-") as folder:
                files = [*prompt.files, *prompt.unpack(Path(folder))]
                result = turn.run(session.conversation, prompt.text, session.report, files=files)
        finally:
            with self._lock:
                self._prompts.pop(request_id, None)
            session.end()
        return {"stopReason": stop_reason(result)}


__all__ = ["ACP", "PROTOCOL_VERSION"]
