"""What a hook is given: one event class per point, all of them a :class:`HookEvent`.

An event is a frozen value. ``ev.payload`` is what hooks read before the typed fields
existed; it is made from the fields and stays as it was. A hook that is on several points
tells them apart by ``ev.point``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from clio.hooks.calls import CallRecord, ContextSize
from clio.hooks.points import HOOK_EVENTS, On
from clio.hooks.view import (
    MediaPart,
    ModelView,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ViewMessage,
    ViewPart,
)
from clio.hooks.words import (
    CallOrigin,
    CompactReason,
    ForkKind,
    PromptSource,
    Purpose,
    TurnKept,
    TurnStatus,
)

_POINTS: dict[str, On] = {event: On(point) for point, event in HOOK_EVENTS.items()}


@dataclass(frozen=True)
class HookEvent:
    """What a hook sees for one event."""

    event: str
    session_id: str = ""
    turn_id: str = ""
    cwd: str = ""
    tool_name: str | None = None
    tool_input: Mapping[str, Any] | None = None
    prompt: str | None = None
    payload: Mapping[str, Any] | None = None
    answer: str | None = None

    @property
    def point(self) -> On:
        """The point the hook runs at."""

        return _POINTS.get(self.event) or On(self.event)

    @property
    def tool(self) -> str:
        """The full name of the tool called, such as ``shell_bash``; empty for none."""

        return self.tool_name or ""

    @property
    def arguments(self) -> Mapping[str, Any]:
        """The arguments of the tool call."""

        return self.tool_input or {}

    @property
    def args(self) -> Mapping[str, Any]:
        """:attr:`arguments`, by its short name."""

        return self.arguments

    @property
    def result(self) -> Any:
        """What the tool returned, for a ``tool_result`` hook."""

        return (self.payload or {}).get("result")


@dataclass(frozen=True)
class _PointEvent(HookEvent):
    """An event of one point: its fields say everything, and ``payload`` follows from them."""

    #: Not stored: a property made from the other fields, set below the class.
    payload: Mapping[str, Any] | None = field(init=False, repr=False, compare=False)

    def _released(self) -> dict[str, Any] | None:
        """The payload hooks written before the typed fields read."""

        return None


setattr(_PointEvent, "payload", property(lambda event: event._released()))  # noqa: B010


@dataclass(frozen=True)
class SessionStartEvent(_PointEvent):
    """A conversation is created."""

    event: str = HOOK_EVENTS[On.session_start]
    #: The workspace the conversation is in.
    workspace_id: str = ""
    #: The conversation that started this one; empty for one a person started.
    parent_session_id: str = ""
    #: The agent the conversation is with, as CLIO keeps it (``id`` names it).
    agent: Mapping[str, Any] = field(default_factory=dict)
    #: The mode of the conversation, such as ``science`` or ``coding``.
    mode: str = ""

    def _released(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "parent_session_id": self.parent_session_id,
            "agent": dict(self.agent),
            "mode": self.mode,
        }


@dataclass(frozen=True)
class SessionForkEvent(_PointEvent):
    """A conversation is about to be forked or rewound."""

    event: str = HOOK_EVENTS[On.session_fork]
    #: Which of the two it is. An undo is a rewind.
    kind: ForkKind = ForkKind.fork
    #: The message that began the turn it goes back to: the ``message_id`` of its ``turn_start``.
    message_id: str = ""
    #: How much of that turn stays: `TurnKept.whole`, `TurnKept.part` (what began it, and not all
    #: that came of it) or `TurnKept.none` (it is the first turn left out).
    keeps: TurnKept = TurnKept.whole


@dataclass(frozen=True)
class SessionEndEvent(_PointEvent):
    """A conversation is closed."""

    event: str = HOOK_EVENTS[On.session_end]
    #: The workspace the conversation was in.
    workspace_id: str = ""

    def _released(self) -> dict[str, Any]:
        return {"workspace_id": self.workspace_id}


@dataclass(frozen=True)
class PromptSubmitEvent(_PointEvent):
    """A message is accepted. ``text`` is what was typed, with nothing added."""

    event: str = HOOK_EVENTS[On.prompt_submit]
    #: Who sent it (:class:`~clio.hooks.words.PromptSource`).
    source: PromptSource = PromptSource.person
    #: It was sent while the agent works on an earlier one.
    during_turn: bool = False

    @property
    def text(self) -> str:
        """The message."""

        return self.prompt or ""


@dataclass(frozen=True)
class PromptExpansionEvent(_PointEvent):
    """A typed command became the ``text`` the model gets."""

    event: str = HOOK_EVENTS[On.prompt_expansion]
    #: ``plugin:command``, or the name of one of CLIO's own.
    command_name: str = ""
    #: What was typed after the name.
    command_args: str = ""

    @property
    def text(self) -> str:
        """The command's prompt."""

        return self.prompt or ""

    def _released(self) -> dict[str, Any]:
        return {"command_name": self.command_name, "command_args": self.command_args}


@dataclass(frozen=True)
class TurnStartEvent(_PointEvent):
    """A turn is about to start: its prompt and its tools are not built yet."""

    event: str = HOOK_EVENTS[On.turn_start]
    #: The message that began the turn.
    message_id: str = ""
    #: Who sent the message (:class:`~clio.hooks.words.PromptSource`).
    source: PromptSource = PromptSource.person
    #: The names of the tools the turn has.
    tools: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """The message."""

        return self.prompt or ""


@dataclass(frozen=True)
class BeforeModelEvent(_PointEvent):
    """A request is about to go to a model."""

    event: str = HOOK_EVENTS[On.before_model]
    #: What the model is about to see (:class:`~clio.hooks.view.ModelView`).
    view: ModelView = field(kw_only=True)
    #: What the request is for: a :class:`~clio.hooks.words.Purpose`, or a plugin's role.
    purpose: str = Purpose.agent
    #: The model it goes to, as ``provider/model``: the one a hook routed it to, if one did.
    model: str = ""
    #: The model of the request before it in this conversation.
    previous_model: str = ""
    #: How hard the model thinks, in the words of ``Effort``; empty when it has no such level.
    effort: str = ""
    #: The settings of the request, such as ``temperature``. Never a credential.
    params: Mapping[str, Any] = field(default_factory=dict)

    def _released(self) -> dict[str, Any]:
        return {"request": _released_request(self.model, self.view, self.params)}


@dataclass(frozen=True)
class AfterModelEvent(_PointEvent):
    """A model replied. Nothing is recorded yet."""

    event: str = HOOK_EVENTS[On.after_model]
    #: What the model wrote.
    text: str = ""
    #: What it thought, where the provider shows it.
    thinking: str = ""
    #: The tool calls the reply asks for.
    calls: tuple[ToolCallPart, ...] = ()
    #: What the request was for, as in ``before_model``.
    purpose: str = Purpose.agent
    #: The model that replied, as ``provider/model``.
    model: str = ""
    #: A hook gave the reply and no model was asked.
    synthetic: bool = False
    #: What the model was given.
    view: ModelView | None = None
    #: The settings of the request.
    params: Mapping[str, Any] = field(default_factory=dict)

    def _released(self) -> dict[str, Any]:
        released = {"synthetic": self.synthetic, "response": self.text}
        if self.view is None:
            return released
        return {**released, "request": _released_request(self.model, self.view, self.params)}


@dataclass(frozen=True)
class ModelFailedEvent(_PointEvent):
    """A request failed, and the provider's own retries did not help."""

    event: str = HOOK_EVENTS[On.model_failed]
    #: What the request was for, as in ``before_model``.
    purpose: str = Purpose.agent
    #: The model that failed, as ``provider/model``.
    model: str = ""
    #: The code of the failure.
    reason: str = ""
    #: The failure in words.
    message: str = ""
    #: How often hooks have already had this request tried again.
    attempts: int = 0


@dataclass(frozen=True)
class _CallEvent(_PointEvent):
    """What the events of a tool call share."""

    #: ``call:<conversation>/<id>``, what ``host.calls.resolve`` takes.
    call: str = ""
    #: What the tool says of itself. One that says nothing counts as the riskier of the two.
    read_only: bool = False
    #: The tool may change or remove something for good.
    destructive: bool = True
    #: The tool reaches things outside this computer.
    open_world: bool = True
    #: Where the call comes from (:class:`~clio.hooks.words.CallOrigin`).
    origin: CallOrigin = CallOrigin.agent


@dataclass(frozen=True)
class ToolCallEvent(_CallEvent):
    """A tool is about to be called: ``tool`` with ``arguments``."""

    event: str = HOOK_EVENTS[On.tool_call]
    #: ``False``: CLIO only judges this call, so it cannot be changed or answered.
    changeable: bool = True


@dataclass(frozen=True)
class ToolResultEvent(_CallEvent):
    """A tool gave a result, or raised an error."""

    event: str = HOOK_EVENTS[On.tool_result]
    #: What the tool returned; the text of the error when it failed.
    output: Any = None
    #: The call failed.
    is_error: bool = False
    #: A hook answered and the tool did not run.
    synthetic: bool = False

    @property
    def result(self) -> Any:
        """What the tool returned."""

        return self.output

    def _released(self) -> dict[str, Any]:
        return {"is_error": self.is_error, "synthetic": self.synthetic, "result": self.output}


@dataclass(frozen=True)
class StepEndEvent(_PointEvent):
    """A step of the agent is recorded: its reply and the calls it made."""

    event: str = HOOK_EVENTS[On.step_end]
    #: What the agent wrote.
    text: str = ""
    #: What it thought, where the provider shows it.
    thinking: str = ""
    #: The calls it made, each a :class:`~clio.hooks.calls.CallRecord`.
    calls: tuple[CallRecord, ...] = ()
    #: How full the model's context is: ``tokens``, ``limit`` and ``share``.
    context: ContextSize = ContextSize()

    def _released(self) -> dict[str, Any]:
        return {"tool_count": len(self.calls), "tools": [call.tool for call in self.calls]}


@dataclass(frozen=True)
class PreCompactEvent(_PointEvent):
    """The conversation is about to be compacted."""

    event: str = HOOK_EVENTS[On.pre_compact]
    #: What the summary will stand for.
    messages: tuple[ViewMessage, ...] = ()
    #: The summary of the compaction before; empty for the first.
    previous_summary: str = ""
    #: The size of ``messages``.
    tokens: int = 0
    #: Why (:class:`~clio.hooks.words.CompactReason`).
    reason: CompactReason = CompactReason.threshold
    #: What the summary should be about.
    focus: str = ""
    #: The records that stay word for word.
    keep: tuple[str, ...] = ()
    #: A summary a hook gave in place of one a model writes.
    summary: str = ""

    def _released(self) -> dict[str, Any]:
        return {
            "message_count": sum(len(message.ids) for message in self.messages),
            "transcript_chars": sum(len(message.text) for message in self.messages),
            "trigger": "manual" if self.reason is CompactReason.asked else "auto",
        }


@dataclass(frozen=True)
class PostCompactEvent(_PointEvent):
    """A compaction ended."""

    event: str = HOOK_EVENTS[On.post_compact]
    #: Why it was done (:class:`~clio.hooks.words.CompactReason`).
    reason: CompactReason = CompactReason.threshold
    #: Why it failed; empty when it succeeded.
    error: str = ""
    #: The summary that now stands for what was compacted.
    summary: str = ""
    #: How full the context was: ``tokens``, ``limit`` and ``share``.
    before: ContextSize = ContextSize()
    #: How full it is now.
    after: ContextSize = ContextSize()


@dataclass(frozen=True)
class SubagentStartEvent(_PointEvent):
    """A subagent is about to start on ``task``."""

    event: str = HOOK_EVENTS[On.subagent_start]
    #: The name of the subagent.
    subagent: str = ""
    #: What it is asked to do.
    task: str = ""
    #: The handle ``host.tasks.observe`` takes.
    task_id: str = ""

    def _released(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "status": "accepted"}


@dataclass(frozen=True)
class SubagentStopEvent(_PointEvent):
    """A subagent finished. Its caller has not read ``output`` yet."""

    event: str = HOOK_EVENTS[On.subagent_stop]
    #: The name of the subagent.
    subagent: str = ""
    #: What it was asked to do.
    task: str = ""
    #: The handle ``host.tasks.observe`` takes.
    task_id: str = ""
    #: Its answer.
    output: Any = None
    #: How it ended (:class:`~clio.hooks.words.TurnStatus`).
    status: TurnStatus = TurnStatus.completed
    #: How often hooks have already sent it back to work.
    sent_back: int = 0

    @property
    def result(self) -> Any:
        """The subagent's answer."""

        return self.output

    def _released(self) -> dict[str, Any]:
        status = "cancelled" if self.status is TurnStatus.stopped else str(self.status)
        return {"task_id": self.task_id, "status": status}


@dataclass(frozen=True)
class StopEvent(_PointEvent):
    """The agent wants to end the turn with ``answer``."""

    event: str = HOOK_EVENTS[On.stop]
    #: The agent, as ``plugin/agent``.
    agent_ref: str = ""
    #: The agent's message as CLIO keeps it.
    message: Mapping[str, Any] = field(default_factory=dict)
    #: How often hooks have already sent the agent back to work.
    sent_back: int = 0

    def _released(self) -> dict[str, Any]:
        released = {"assistant": dict(self.message), "agent_ref": self.agent_ref}
        return {**released, "stop_hook_active": True} if self.sent_back else released


@dataclass(frozen=True)
class AnswerEvent(_PointEvent):
    """The turn's final ``answer``, before it is saved."""

    event: str = HOOK_EVENTS[On.answer]
    #: The id of the agent.
    agent_id: str = ""
    #: The agent, as ``plugin/agent``.
    agent_ref: str = ""

    def _released(self) -> dict[str, Any]:
        return {"answer": self.answer, "agent_id": self.agent_id, "agent_ref": self.agent_ref}


@dataclass(frozen=True)
class TurnSettledEvent(_PointEvent):
    """The turn is over and published, with ``answer`` as its answer."""

    event: str = HOOK_EVENTS[On.turn_settled]
    #: How it ended (:class:`~clio.hooks.words.TurnStatus`).
    status: TurnStatus = TurnStatus.completed
    #: Who sent its message (:class:`~clio.hooks.words.PromptSource`).
    source: PromptSource = PromptSource.person
    #: How many turns in a row plugins have started, this one included.
    plugin_turns: int = 0


def _released_request(model: str, view: ModelView, params: Mapping[str, Any]) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    if view.system:
        messages.append({"role": "system", "content": view.system})
    for message in view.messages:
        parts = [_released_part(part) for part in message.parts]
        messages.append({"role": str(message.role), "parts": parts})
    return {
        "model": model,
        "messages": messages,
        "params": dict(params),
        "tools": [asdict(tool) for tool in view.tools],
    }


def _released_part(part: ViewPart) -> dict[str, Any]:
    match part:
        case TextPart() | ThinkingPart():
            return {"type": part.type, "text": part.text}
        case ToolCallPart():
            return {
                "type": part.type,
                "id": part.call_id,
                "name": part.tool,
                "input": dict(part.arguments),
            }
        case ToolResultPart():
            return {
                "type": part.type,
                "id": part.call_id,
                "name": part.tool,
                "is_error": part.is_error,
                "content": [_released_part(item) for item in part.content],
            }
        case MediaPart():
            return {"type": str(part.media), "media_type": part.media_type}


#: The event class of each point. ``tool_batch`` is ``step_end`` under its released name.
EVENT_OF: dict[On, type[HookEvent]] = {
    On.session_start: SessionStartEvent,
    On.session_fork: SessionForkEvent,
    On.session_end: SessionEndEvent,
    On.prompt_submit: PromptSubmitEvent,
    On.prompt_expansion: PromptExpansionEvent,
    On.turn_start: TurnStartEvent,
    On.before_model: BeforeModelEvent,
    On.after_model: AfterModelEvent,
    On.model_failed: ModelFailedEvent,
    On.tool_call: ToolCallEvent,
    On.tool_result: ToolResultEvent,
    On.step_end: StepEndEvent,
    On.tool_batch: StepEndEvent,
    On.pre_compact: PreCompactEvent,
    On.post_compact: PostCompactEvent,
    On.subagent_start: SubagentStartEvent,
    On.subagent_stop: SubagentStopEvent,
    On.stop: StopEvent,
    On.answer: AnswerEvent,
    On.turn_settled: TurnSettledEvent,
}
