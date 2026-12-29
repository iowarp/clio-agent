"""The server behind :class:`clio.serve.acp.ACP`: the agent side of ACP's own SDK.

``acp`` (``agent-client-protocol``) has the protocol: its messages, their models, the
connection, and what is cancelled when. This module has the rest:

- :class:`_Agent` answers the client's requests, on the SDK's event loop;
- :class:`_Session` is one conversation, and the :class:`Caller` its agent asks, which is the
  client's person;
- :class:`Server` ties them to a :class:`~clio.serve.conversation.Service`.

An ACP session is one conversation of the agent, in the folder the client names, and its id
is the CLIO session's, so a client can load it again later. Nothing else may write to stdout,
so for as long as it serves, what the script or a program it starts prints goes to stderr.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import acp
from acp import RequestError
from acp.schema import (
    AcceptElicitationResponse,
    AgentCapabilities,
    AllowedOutcome,
    ClientCapabilities,
    ElicitationFormSessionMode,
    ElicitationSchema,
    ElicitationUrlSessionMode,
    Implementation,
    InitializeResponse,
    LoadSessionResponse,
    McpCapabilities,
    NewSessionResponse,
    PromptCapabilities,
    PromptResponse,
)

from clio.serve.acp_connection import Connection, Unanswered, on_thread
from clio.serve.acp_models import (
    ALLOW,
    ALLOW_SESSION,
    ANSWER,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    PERMISSION_OPTIONS,
    Prompt,
    Update,
    as_asked,
    input_form,
    permission_call,
    question_form,
    read_prompt,
    replay,
    said,
    stop_reason,
    tool_update,
)
from clio.serve.conversation import Conversation, Service, Text, ToolCall, Turn
from clio_agent.client.attended import Allow, AskedInput, AskedPermission, AskedQuestion, Deny
from clio_agent.client.errors import ClioSDKError
from clio_agent.client.names import InputKind

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.results import RunResult

logger = logging.getLogger("clio.serve")

#: How long a permission request waits for the event that names its tool call.
_CALL_S = 3.0
#: How long prompts get, when serving stops, to end and be answered.
_SETTLE_S = 3.0
_NO_FORMS = (
    "This client cannot show a question. Ask in your answer instead, or go ahead on your best "
    "judgment and say what you decided."
)


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #


class _Session:
    """One ACP session, and the :class:`Caller` its agent asks: the client's person.

    Its turns run on threads, and so do the functions of :class:`Caller`; ``turn`` begins on
    the event loop.
    """

    def __init__(self, server: Server, cwd: str) -> None:
        self._server = server
        self.cwd = cwd
        self.conversation: Conversation | None = None
        self.turn: Turn | None = None
        self._changed = threading.Condition()
        #: The tool calls of the turn as last reported, and those a permission was asked for.
        self._calls: dict[str, ToolCall] = {}
        self._asked: set[str] = set()
        #: What the client was asked and has not answered yet.
        self._requests: set[concurrent.futures.Future[Any]] = set()
        #: MCP servers the client offered and the agent does not use; said once, then empty.
        self.unused_servers: list[str] = []

    @property
    def id(self) -> str:
        assert self.conversation is not None
        return self.conversation.id

    # -- running -------------------------------------------------------------- #

    def begin(self) -> Turn:
        """The turn of a new prompt.

        Raises:
            RequestError: There is one under way.
        """

        if self.turn is not None:
            raise RequestError(INVALID_REQUEST, "This session still works on its last prompt")
        self.turn = Turn()
        return self.turn

    def run(self, turn: Turn, prompt: Prompt) -> RunResult:
        """Run ``turn``, telling the client what happens."""

        assert self.conversation is not None
        try:
            with self._changed:
                self._calls.clear()
                self._asked.clear()
            if self.unused_servers:
                names, self.unused_servers = ", ".join(self.unused_servers), []
                note = (
                    "Note: this agent does not use the MCP servers your client offered "
                    f"({names}). It has the ones its own script defines.\n\n"
                )
                self._update(said(Text("", note)))
            with tempfile.TemporaryDirectory(prefix="clio-acp-") as folder:
                files = [*prompt.files, *prompt.unpack(Path(folder))]
                return turn.run(self.conversation, prompt.text, self._report, files=files)
        finally:
            self.turn = None
            self._withdraw()

    def cancel(self, turn: Turn) -> None:
        """Stop ``turn`` at the server."""

        self._withdraw()
        try:
            turn.cancel()
        except ClioSDKError as exc:
            logger.warning("the run in session %s was not cancelled: %s", self.id, exc)

    def _withdraw(self) -> None:
        """Take back what the client's person is still asked."""

        for request in list(self._requests):
            request.cancel()

    def _update(self, update: Update) -> None:
        self._server.tell(self.id, update)

    def _report(self, seen: Text | ToolCall) -> None:
        if isinstance(seen, Text):
            self._update(said(seen))
            return
        with self._changed:
            new = seen.id not in self._calls
            self._calls[seen.id] = seen
            self._changed.notify_all()
            # Sent under the lock: a permission request names the call after this.
            self._update(tool_update(seen, new=new))

    # -- asking (Caller) ------------------------------------------------------ #

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny:
        call = permission_call(
            asked,
            self._call_of(asked),
            own_id=f"permission_{time.monotonic_ns()}",
            cwd=Path(self.cwd),
        )
        client, connection = self._server.client, self._server.connection
        asking = client.request_permission(self.id, call, PERMISSION_OPTIONS)
        try:
            outcome = connection.ask(asking, seconds, self._requests).outcome
        except Unanswered as unanswered:
            return Deny(str(unanswered))
        if not isinstance(outcome, AllowedOutcome):
            return Deny("The person closed the request.")
        if outcome.option_id in (ALLOW, ALLOW_SESSION):
            return Allow(for_session=outcome.option_id == ALLOW_SESSION)
        return Deny("The person refused it.")

    def question(self, asked: AskedQuestion, seconds: float) -> str | Deny:
        content = self._form(*question_form(asked), seconds)
        if isinstance(content, Deny):
            return content
        answer = content.get(ANSWER)
        return answer if isinstance(answer, str) else Deny("The person gave no answer.")

    def input(self, asked: AskedInput, seconds: float) -> Mapping[str, Any] | Allow | Deny:
        message = "\n".join(filter(None, (asked.title, asked.prompt)))
        if asked.kind is InputKind.url:
            if not self._server.shows("url"):
                return Deny(_NO_FORMS)
            try:
                mode = ElicitationUrlSessionMode(
                    session_id=self.id,
                    elicitation_id=f"url_{time.monotonic_ns()}",
                    url=asked.url,  # type: ignore[arg-type]  # the model reads it
                )
            except ValueError:
                return Deny(f"{asked.url!r} is no address that a client could open.")
            answered = self._elicit(message, mode, seconds)
            return answered if isinstance(answered, Deny) else Allow()
        if asked.kind is InputKind.connector:  # its values may be secrets, kept in CLIO
            return Deny(f"{asked.title or 'A connector'} has to be set up in CLIO first.")
        content = self._form(message, input_form(asked), seconds)
        return content if isinstance(content, Deny) else as_asked(asked.fields, content)

    def _form(self, message: str, form: ElicitationSchema, seconds: float) -> dict[str, Any] | Deny:
        if not self._server.shows("form"):
            return Deny(_NO_FORMS)
        mode = ElicitationFormSessionMode(session_id=self.id, requested_schema=form)
        return self._elicit(message, mode, seconds)

    def _elicit(
        self,
        message: str,
        mode: ElicitationFormSessionMode | ElicitationUrlSessionMode,
        seconds: float,
    ) -> dict[str, Any] | Deny:
        asking = self._server.client.create_elicitation(message, mode)
        try:
            answer = self._server.connection.ask(asking, seconds, self._requests)
        except Unanswered as unanswered:
            return Deny(str(unanswered))
        if not isinstance(answer, AcceptElicitationResponse):
            return Deny("The person declined to answer.")
        return dict(answer.model_dump(mode="json").get("content") or {})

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
# what the client asks for
# --------------------------------------------------------------------------- #


@contextlib.contextmanager
def _told(what: str) -> Iterator[None]:
    """Have the client told why ``what`` failed."""

    try:
        yield
    except RequestError:
        raise
    except (ClioSDKError, OSError, ValueError, TypeError) as exc:
        # The client's person is on this machine, and may be who has to fix it.
        logger.warning("%s failed: %s", what, exc)
        raise RequestError(INTERNAL_ERROR, str(exc)) from exc
    except Exception as exc:
        logger.exception("%s failed", what)
        why = "The agent failed; what its program wrote to stderr says why"
        raise RequestError(INTERNAL_ERROR, why) from exc


class _Agent(acp.Agent):
    """The SDK's agent side: each method answers one request, on the SDK's event loop.

    The SDK starts them in the order the messages came, each as a task of its own. What a
    method does before it first waits is therefore done before the next message counts: a
    prompt has begun when the cancel after it is read, and that cancel is noted when the
    client leaves.
    """

    def __init__(self, server: Server) -> None:
        self._server = server
        self._sessions: dict[str, _Session] = {}
        #: What is being done on threads: runs, and the cancels sent to CLIO's server.
        self._runs: set[asyncio.Future[RunResult]] = set()
        self._cancels: set[asyncio.Future[None]] = set()

    def on_connect(self, conn: acp.Client) -> None:
        self._server.client = conn

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: ClientCapabilities | None = None,
        client_info: Implementation | None = None,
        **_kwargs: Any,
    ) -> InitializeResponse:
        self._server.shown = client_capabilities or ClientCapabilities()
        return InitializeResponse(
            protocol_version=acp.PROTOCOL_VERSION,
            agent_info=self._server.info,
            agent_capabilities=AgentCapabilities(
                load_session=True,
                prompt_capabilities=PromptCapabilities(
                    image=False, audio=False, embedded_context=True
                ),
                mcp_capabilities=McpCapabilities(http=False, sse=False),
            ),
            auth_methods=[],
        )

    async def authenticate(self, method_id: str, **_kwargs: Any) -> None:
        raise RequestError(
            INVALID_PARAMS, f"This agent has no way to sign in, and needs none: {method_id!r}"
        )

    async def new_session(
        self, cwd: str, *_args: Any, mcp_servers: Sequence[Any] | None = None, **_kwargs: Any
    ) -> NewSessionResponse:
        session = await self._opened(cwd, mcp_servers)
        return NewSessionResponse(session_id=session.id)

    async def load_session(
        self,
        cwd: str,
        session_id: str,
        mcp_servers: Sequence[Any] | None = None,
        *_args: Any,
        **_kwargs: Any,
    ) -> LoadSessionResponse:
        session = self._sessions.get(session_id)
        if session is None:
            session = await self._opened(cwd, mcp_servers, session_id)
        else:
            _check_folder(cwd)
        assert session.conversation is not None
        chat = session.conversation.chat
        with _told("reading a conversation"):
            messages = await on_thread(
                lambda: chat.client.messages.list(session_id), "clio-acp-load"
            )
        for update in replay(messages[::-1]):  # the list is newest first
            await self._server.client.session_update(session_id, update)
        return LoadSessionResponse()

    async def _opened(
        self, cwd: str, servers: Sequence[Any] | None, session_id: str = ""
    ) -> _Session:
        """A new session, or the one an earlier start of the script made as ``session_id``."""

        _check_folder(cwd)
        session = _Session(self._server, cwd)
        session.unused_servers = _unused(servers or ())
        with _told("opening a conversation"):
            session.conversation = await on_thread(
                lambda: self._server.open(session, session_id), "clio-acp-open"
            )
        self._sessions[session.id] = session
        return session

    async def prompt(
        self, session_id: str, prompt: Sequence[Any], **_kwargs: Any
    ) -> PromptResponse:
        session = self._sessions.get(session_id)
        if session is None:
            raise _no_session(session_id)
        given = read_prompt(prompt)
        turn = session.begin()
        running = on_thread(lambda: session.run(turn, given), "clio-acp-prompt")
        self._runs.add(running)
        running.add_done_callback(self._runs.discard)
        try:
            with _told("a prompt"):
                result = await asyncio.shield(running)
        except asyncio.CancelledError:  # the request was cancelled, or the client has left
            await self._cancel(session)
            raise
        return PromptResponse(stop_reason=stop_reason(result))

    async def cancel(self, session_id: str, **_kwargs: Any) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            await self._cancel(session)

    async def _cancel(self, session: _Session) -> None:
        """Stop the prompt under way in ``session``; without one there is nothing to do."""

        turn = session.turn
        if turn is None:
            return
        cancelling = on_thread(lambda: session.cancel(turn), "clio-acp-cancel")
        self._cancels.add(cancelling)
        cancelling.add_done_callback(self._cancels.discard)
        await asyncio.shield(cancelling)

    # -- when it ends ---------------------------------------------------------- #

    async def settle(self) -> None:
        """Cancel what runs and let its prompts be answered, while the client is there."""

        runs = set(self._runs)
        if not runs:
            return
        await asyncio.gather(*(self._cancel(session) for session in self._sessions.values()))
        await asyncio.wait(runs, timeout=_SETTLE_S)
        await asyncio.sleep(0.05)  # the SDK sends the answers

    async def left(self) -> None:
        """Wait until every cancel has reached CLIO's server: the program may end after this,
        and the run would then go on there."""

        while self._cancels:
            await asyncio.wait(set(self._cancels))


def _check_folder(cwd: str) -> None:
    if not Path(cwd).is_absolute():
        raise RequestError(INVALID_PARAMS, "cwd must be the absolute path of a folder")


def _no_session(session_id: str) -> RequestError:
    known = RequestError.session_not_found(session_id)
    return RequestError(known.code, f"This agent has no session {session_id!r}", known.data)


def _unused(servers: Sequence[Any]) -> list[str]:
    """The names of the MCP servers a client offers, which this agent does not use.

    ACP gives an agent no way to decline them, and an editor sends the ones its person
    configured to every agent. Refusing the session would lock that person out, so the
    session opens and its first answer says which servers are not used.
    """

    names = [str(server.name) for server in servers]
    if names:
        logger.warning(
            "the ACP client's MCP servers (%s) are not used: an agent has those its class "
            "defines (mcp = [McpServer(...)])",
            ", ".join(names),
        )
    return names


# --------------------------------------------------------------------------- #
# the server
# --------------------------------------------------------------------------- #


class Server:
    """The program an ACP client started: its requests in, the agent's work out."""

    #: The client, as the SDK's connection to it offers it. There from the first message on.
    client: acp.Client

    def __init__(self, agent: Agent, settings: dict[str, Any]) -> None:
        if settings.get("workspace") is not None:
            raise ValueError(
                "An ACP client names the folder the agent works in: leave workspace= out"
            )
        self.service = Service(agent, settings, by="acp", attends=True)
        spec = type(agent).spec()
        self.info = Implementation(name=spec.id, title=spec.name, version=spec.version)
        self.shown = ClientCapabilities()
        # What it leaves out, the SDK answers with "method not found".
        speaking = _Agent(self)  # type: ignore[abstract]
        self.connection = Connection(
            speaking, begin=self._begin, settle=speaking.settle, left=speaking.left
        )
        self.done = self.connection.done
        self._warmed = threading.Event()

    # -- life ----------------------------------------------------------------- #

    def start(self) -> None:
        self.connection.start()

    def stop(self) -> None:
        self.connection.stop()
        self.service.close()
        self.done.set()

    @property
    def url(self) -> str:
        return ""

    def says(self) -> str:
        return "over ACP on stdin and stdout, for a client that started this program"

    def _begin(self) -> None:
        # A client waits a while for its first session: what that needs starts now.
        on_thread(self._warm, "clio-acp-connect")

    def _warm(self) -> None:
        try:
            self.service.ready()
        except Exception:
            logger.exception("the agent cannot run yet, which its client is told when it asks")
        finally:
            self._warmed.set()

    # -- for a session, on its threads ------------------------------------------ #

    def open(self, session: _Session, session_id: str) -> Conversation:
        """The conversation of ``session``: the one ``session_id`` names, else a new one.

        Raises:
            RequestError: There is none of that id.
        """

        self._warmed.wait()
        if not session_id:
            return self.service.open(session, workspace=session.cwd)
        if not self.service.serves(self.service.ready(), session_id):
            raise _no_session(session_id)
        return self.service.open(session, session_id=session_id)

    def tell(self, session_id: str, update: Update) -> None:
        """Send the client what happened in a session."""

        self.connection.tell(self.client.session_update(session_id, update))

    def shows(self, mode: Literal["form", "url"]) -> bool:
        """Whether the client said that it can show a ``form`` or open a ``url``."""

        elicitation = self.shown.elicitation
        return elicitation is not None and getattr(elicitation, mode) is not None


__all__ = ["Server"]
