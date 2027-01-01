"""What serving an agent is over any protocol: conversations, their turns, and who answers.

A protocol module (:mod:`clio.serve.a2a`, :mod:`clio.serve.acp`) turns its messages into
calls here and what happens here into its messages. Each :class:`Conversation` is one
``agent.session()`` of its own, so no caller sees another's work. A :class:`Turn` runs one
message in it on the thread that calls it, and reports text and tool calls as they come.

What the agent asks goes to the script's own ``attended=Attended(...)`` functions, or to
the :class:`Caller` where the script gave none, or gave :func:`ask_caller`.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol

from clio import run_settings, setup_check
from clio.external import ExternalAgent
from clio.settings import check_settings, known_settings, resolve
from clio_agent.client.attended import (
    Allow,
    AskedInput,
    AskedPermission,
    AskedQuestion,
    Attended,
    Deny,
)
from clio_agent.client.connection import print_connection
from clio_agent.client.errors import ClioAPIError, ClioSDKError
from clio_agent.client.events import (
    MessagePartAdded,
    MessagePartCompleted,
    MessagePartDelta,
    ToolCallCompleted,
    ToolCallStarted,
)
from clio_agent.client.results import RunResult
from clio_agent.client.script_host import CALLING_LOOP
from clio_agent.client.types import UserQuestionOption

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.running import AgentSession
    from clio_agent.client.client import ClioClient
    from clio_agent.client.control import RunStream
    from clio_agent.client.types import Session
    from clio_agent.client.uploads import FileArg

logger = logging.getLogger(__name__)

#: The session metadata that says which agent serves it, how, and to whom.
SERVED = "served"
#: Seconds a caller may take to answer, unless the script's ``Attended`` says otherwise.
CALLER_ANSWERS_S = 24 * 3600.0
#: What a wait for a caller allows beyond that, so that the caller's own limit counts.
_MARGIN_S = 5.0


def ask_caller(request: Any) -> Any:
    """In ``Attended(...)`` of a served agent: this is asked of the caller, not the script.

    Example:
        >>> Attended(question=ask_caller, permission=my_rules)
    """

    raise RuntimeError("ask_caller has a caller to ask only while the agent is served")


class Caller(Protocol):
    """Whoever a protocol connects to a conversation, as what the agent asks sees them.

    Each function may block until there is an answer, ``seconds`` at most.
    """

    def question(self, asked: AskedQuestion, seconds: float) -> str | UserQuestionOption | Deny: ...

    def permission(self, asked: AskedPermission, seconds: float) -> Allow | Deny: ...

    def input(self, asked: AskedInput, seconds: float) -> Mapping[str, Any] | Allow | Deny: ...


# --------------------------------------------------------------------------- #
# what a turn reports
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Text:
    """More of the agent's text. ``block`` tells one paragraph of its work from the next."""

    block: str
    text: str
    thought: bool = False


@dataclass(frozen=True)
class ToolCall:
    """A call of a tool, each time it gets further."""

    id: str
    tool: str
    title: str
    #: ``pending`` (it waits for permission), ``in_progress``, ``completed`` or ``failed``.
    status: str
    input: dict[str, Any] = field(default_factory=dict)
    output: Any = None


class _Reader:
    """Reads a run's events as :class:`Text` and :class:`ToolCall`."""

    def __init__(self) -> None:
        #: What each text part has said so far; the events may repeat it whole.
        self._said: dict[str, str] = {}
        self._thoughts: set[str] = set()

    def read(self, event: Any) -> Text | ToolCall | None:
        if isinstance(event, MessagePartDelta):
            if event.part_id not in self._said:
                return None
            return self._more(event.part_id, self._said[event.part_id] + event.text_append)
        if isinstance(event, MessagePartCompleted):
            return self._more(event.part_id, event.final_text)
        if isinstance(event, MessagePartAdded):  # updated parts too
            kind, part = event.part.get("type"), str(event.part.get("id") or "")
            if kind not in ("text", "thinking") or not part:
                return None
            self._said.setdefault(part, "")
            if kind == "thinking":
                self._thoughts.add(part)
            return self._more(part, str(event.part.get("text") or ""))
        if event.type == "tool.call.waiting":
            return self._call(event.payload, "pending")
        if isinstance(event, ToolCallStarted):
            return self._call(event.payload, "in_progress")
        if isinstance(event, ToolCallCompleted):
            return self._call(event.payload, "completed" if event.ok else "failed")
        return None

    def _more(self, part: str, whole: str) -> Text | None:
        said = self._said.get(part)
        if said is None or len(whole) <= len(said) or not whole.startswith(said):
            return None
        self._said[part] = whole
        return Text(part, whole[len(said) :], thought=part in self._thoughts)

    @staticmethod
    def _call(payload: dict[str, Any], status: str) -> ToolCall:
        tool = str(payload.get("tool") or "tool")
        output = payload.get("result")
        return ToolCall(
            id=str(payload.get("call_id") or ""),
            tool=tool,
            title=str(payload.get("tool_title") or tool),
            status=status,
            input=dict(payload.get("args") or {}),
            output=payload.get("error") if output is None else output,
        )


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


class Service:
    """An agent being served: its settings, the same for every caller.

    Args:
        agent: The agent instance.
        settings: The settings given to ``serve``.
        by: The protocol's name, kept on each session.
        attends: Whether a caller is a person's interface, which permissions can be asked
            of. Otherwise everything the server's rules allow is granted, as in a run that
            nobody attends, and memory is off unless the script asks for it: the agent
            would recall what another caller told it.

    Raises:
        TypeError: A setting is unknown, or the agent is an external one.
        ValueError: ``attended`` asks a caller for permission who cannot give it.
    """

    def __init__(self, agent: Agent, settings: dict[str, Any], *, by: str, attends: bool) -> None:
        self.cls = type(agent)
        self.by = by
        self._attends = attends
        if issubclass(self.cls, ExternalAgent):
            raise TypeError(
                f"{self.cls.__name__} is an external agent, which serve() does not offer again: "
                "a caller reaches it where it is. Serve an agent that has it as a subagent."
            )
        check_settings(self.cls.__name__, settings, call="serve")
        given = resolve(agent, settings)
        self._own = {name: value for name, value in vars(agent).items() if name in known_settings()}
        self._settings = {name: value for name, value in settings.items() if name != "attended"}
        if not attends and "memory" not in given:
            self._settings["memory"] = False
        self._metadata = dict(given["metadata"].value or {}) if "metadata" in given else {}
        attended = given["attended"].value if "attended" in given else None
        if attended is not None and not isinstance(attended, Attended):
            raise TypeError(f"attended takes Attended(question=..., ...); got {attended!r}")
        if attended is not None and not attends:
            if ask_caller in (attended.permission, attended.input):
                raise ValueError(
                    f"Attended(permission=ask_caller) needs a person: a caller over {by.upper()} "
                    "is a program, which cannot approve a tool call or fill in a form. Give a "
                    "function that decides, or serve over ACP()."
                )
        self.attended: Attended | None = attended
        #: Whether the agent answers with a value of a type.
        self.typed = "output_schema" in given and given["output_schema"].value is not None
        self._banner = given["banner"].value if "banner" in given else True
        self._settings["banner"] = False  # that of a run says that this script answers
        #: Where the agent's own ``async`` tools run: the loop ``aserve`` was awaited on.
        self._loop = CALLING_LOOP.get()
        self._lock = threading.Lock()
        self._open: set[Conversation] = set()

    # -- the server CLIO runs on -------------------------------------------- #

    def ready(self) -> ClioClient:
        """Connect, send the agent and check that nothing it needs is missing.

        Raises:
            ServerSetupError: The agent cannot run here; the message says what to do.
        """

        from clio import running  # noqa: PLC0415 - it imports what serves

        client, cls, chosen = running.connected(self._agent(), self._settings)
        model = setup_check.require(client, cls, chosen)
        with self._lock:
            printing, self._banner = self._banner, False
        if printing:
            print_connection(client)
            asked = "answered by this script" if self.attended else self._asks()
            rows = {"agent": cls.id, "model": model.ref, "asks": asked}
            lines = [f"clio: {label:<10} {value}" for label, value in rows.items()]
            print("\n".join(lines), file=sys.stderr, flush=True)
        return client

    def _asks(self) -> str:
        if self._attends:
            return "permissions and questions go to the client"
        return "questions go to the caller; permissions are granted (deny rules apply)"

    def find(self, client: ClioClient, context: str) -> str:
        """The session that serves the caller's ``context``, made by an earlier start of
        this script; empty when there is none."""

        for session in client.sessions.list(include_all_workspaces=True):
            if self._mark(session).get("context") == context:
                return session.id
        return ""

    def serves(self, client: ClioClient, session_id: str) -> bool:
        """Whether ``session_id`` is a conversation this agent served in this way."""

        try:
            return bool(self._mark(client.sessions.get(session_id)))
        except ClioAPIError as exc:
            if exc.status_code == 404:
                return False
            raise

    def _mark(self, session: Session) -> dict[str, Any]:
        mark = session.metadata.get(SERVED)
        same = isinstance(mark, dict) and (mark.get("by"), mark.get("agent")) == (
            self.by,
            self.cls.id,
        )
        return dict(mark) if same and isinstance(mark, dict) else {}

    # -- conversations ------------------------------------------------------- #

    def _agent(self) -> Agent:
        return self.cls(**self._own)

    def open(
        self, caller: Caller, *, session_id: str = "", context: str = "", workspace: str = ""
    ) -> Conversation:
        """A new conversation with ``caller``, or the one ``session_id`` holds.

        Each has an agent instance of its own, so ``workspace=Scratch()`` is a folder of
        its own too, removed when serving stops.
        """

        agent = self._agent()
        settings = {**self._settings, "attended": self._asking(caller)}
        mark = {"by": self.by, "agent": self.cls.id, **({"context": context} if context else {})}
        settings["metadata"] = {**self._metadata, SERVED: mark}
        if session_id:
            fixed = {*run_settings.fixed(), "workspace"}
            settings = {name: value for name, value in settings.items() if name not in fixed}
        elif workspace:
            settings["workspace"] = workspace
        token = CALLING_LOOP.set(self._loop)
        try:
            chat = agent.session(id=session_id or None, **settings)
        finally:
            CALLING_LOOP.reset(token)
        if not self._attends and self.attended is None:
            # Nobody approves, so nothing is asked: as in a run that nobody attends.
            chat.client.sessions.update(chat.id, approval_mode="bypass")
        opened = Conversation(self, agent, chat)
        with self._lock:
            self._open.add(opened)
        return opened

    def close(self) -> None:
        """Close every conversation, cancelling what still runs, and wait until the server has
        ended it: the program may end after this."""

        with self._lock:
            opened = list(self._open)
        # A caller's cancel that is being sent is let through first: closing a conversation
        # closes the connection that carries it, and the run would then go on at the server.
        with _CANCELLING:
            for conversation in opened:  # each at once, and each is waited for below
                conversation.stop()
            for conversation in opened:
                conversation.close()

    def _asking(self, caller: Caller) -> Attended:
        """Who answers a conversation: the script's functions, and the caller for the rest."""

        own = self.attended
        seconds = own.timeout if own is not None else CALLER_ANSWERS_S
        asked: dict[str, Callable[[Any], Any]] = {
            "question": lambda request: caller.question(request, seconds),
            "permission": lambda request: caller.permission(request, seconds),
            "input": lambda request: caller.input(request, seconds),
        }
        if own is None:
            return Attended(**asked, timeout=seconds + _MARGIN_S)
        functions = {name: getattr(own, name) for name in asked}
        if ask_caller not in functions.values():
            return own
        for name, function in functions.items():
            if function is ask_caller:
                functions[name] = asked[name]
        return replace(own, **functions, timeout=seconds + _MARGIN_S)


class Conversation:
    """One caller's conversation with the agent: a session, with one turn at a time."""

    def __init__(self, service: Service, agent: Agent, chat: AgentSession) -> None:
        self._service = service
        self._agent = agent
        self.chat = chat
        self.id = chat.id

    def stop(self) -> None:
        """Ask the server to stop the turn that is under way, if there is one."""

        try:
            self.chat._cancel_run()
        except ClioSDKError as exc:
            logger.warning(
                "the run in session %s was not cancelled: %s reason=serve_stop_unsent",
                *(self.id, exc),
            )

    def close(self) -> None:
        with self._service._lock:
            self._service._open.discard(self)
        self.chat.close()
        self._agent.close()


# Held while a cancel is sent to the server, so that stopping to serve waits for it.
_CANCELLING = threading.Lock()


class Turn:
    """One message of a caller, which can be cancelled before, while and after it runs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stream: RunStream | None = None
        self._cancelled = False

    def run(
        self,
        conversation: Conversation,
        prompt: str,
        report: Callable[[Text | ToolCall], None],
        *,
        files: Sequence[FileArg] = (),
    ) -> RunResult:
        """Run ``prompt`` and return its result, calling ``report`` with what happens."""

        stream = conversation.chat.stream(prompt, files=files or None)
        with self._lock:
            self._stream = stream
            cancelled = self._cancelled
        if cancelled:
            stream.cancel()
        reader = _Reader()
        for event in stream:
            if isinstance(event, RunResult):
                return event
            if (seen := reader.read(event)) is not None:
                report(seen)
        raise RuntimeError("the run's events ended without its result")

    def cancel(self) -> None:
        """Stop the run on the server; :meth:`run` then returns it as ``cancelled``."""

        with self._lock:
            self._cancelled = True
            stream = self._stream
        if stream is not None:
            with _CANCELLING:
                stream.cancel()


def declared_defaults(asked: AskedInput) -> dict[str, Any] | None:
    """The values a tool's form proposes itself, when it has one for all it requires.

    The rule of a run nobody attends: the tool says what proceeding means.
    """

    if asked.kind != "form" or not asked.fields:
        return None
    if any(row.get("required") and row.get("default") is None for row in asked.fields):
        return None
    values = {row["name"]: row["default"] for row in asked.fields if row.get("default") is not None}
    return values or None


__all__ = [
    "CALLER_ANSWERS_S",
    "SERVED",
    "Caller",
    "Conversation",
    "Service",
    "Text",
    "ToolCall",
    "Turn",
    "ask_caller",
    "declared_defaults",
]
