"""``PluginHost``: how a plugin's code reaches CLIO, and the only way.

A tool, hook, command or data function with a parameter annotated ``PluginHost`` receives
one. The parameter is not part of a tool's schema::

    @tool(read_only=True)
    async def readings_so_far(host: PluginHost) -> int:
        "How many readings this conversation has recorded."
        page = await host.records.query("reading")
        return len(page.records)

Each attribute is one :class:`Capability`. A plugin's class lists those its code uses
(``capabilities = [Capability.records]``); another raises :class:`CapabilityNotGranted`.
Every method is ``async`` except the values of ``session``. Every value is frozen and holds no
secret. A failure is a :class:`HostError` whose ``reason`` is a :class:`HostReason`.

What a call may reach is the conversation it runs in. ``host.records`` alone can go further,
to the conversation's tree or its workspace, and only for the plugin's own records.

This module needs the standard library only. The same types are what a plugin gets in CLIO's
own process, in a process of its own, and from ``clio.testing.FakeHost``.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from clio.hooks.calls import ArtifactEdge, ArtifactUse, CallRecord, ContextSize
from clio.hooks.view import ModelView
from clio.hooks.words import CallStatus, PromptSource, Unattended


class Capability(StrEnum):
    """What a plugin uses of CLIO, for ``capabilities`` on its class.

    Those of :data:`FOR_PAGES` are for its pages; each other is an attribute of
    :class:`PluginHost`, for its code.
    """

    #: Which conversation this is, its plan, and the plugin's status line.
    session = "session"
    #: The conversation as the model reads it.
    context = "context"
    #: The plugin's own records, in the context engine (clio-core).
    records = "records"
    #: The tool calls of the conversation and of its subagents.
    calls = "calls"
    #: Calling a tool.
    tools = "tools"
    #: Running a program.
    processes = "processes"
    #: Asking the person.
    questions = "questions"
    #: Asking a model.
    models = "models"
    artifacts = "artifacts"
    tasks = "tasks"
    #: The plugin's settings.
    settings = "settings"
    #: The plugin's own folders.
    paths = "paths"
    #: Requests to the hosts the plugin declares, with the person's sign-in when it needs one.
    web = "web"
    #: The file a viewer has open.
    file = "file"
    #: In a page: live audio, video and data connections (WebRTC). They go to any computer:
    #: no browser can hold them to ``network``.
    live_connections = "live_connections"
    #: In a page: the person's microphone.
    microphone = "microphone"
    #: In a page: the person's camera.
    camera = "camera"
    #: In a page: the agent's answer in the conversation, as it is written.
    answer = "answer"
    #: In a page: the agent's visible thinking, beside its answer.
    thinking = "thinking"
    #: In a page: send what the person said to CLIO as their message, when they stop talking.
    send_messages = "send_messages"
    #: In a viewer's page: save what the person changes in it without them pressing Save.
    save_changes = "save_changes"


#: What a plugin's pages use, and not its code. A page that needs one its plugin does not list
#: has the person asked.
FOR_PAGES = frozenset(
    {
        Capability.live_connections,
        Capability.microphone,
        Capability.camera,
        Capability.answer,
        Capability.thinking,
        Capability.send_messages,
        Capability.save_changes,
    }
)

#: What a plugin's code reads of a conversation that has to exist: the conversation itself, its
#: calls and its tasks. The tabs of a plugin whose class lists one of them wait for the first
#: message of a new conversation; all others open before it. What a page uses (``answer``,
#: ``thinking``, ``send_messages``) does not make a tab wait: before that message there is no
#: answer to follow yet, and what the person says to the page becomes the message.
WAITS_FOR_CONVERSATION = frozenset({Capability.session, Capability.calls, Capability.tasks})

#: What a data function may call, by capability. It changes nothing but its plugin's scratch
#: folder, where it can keep what is costly to work out again.
READ_ONLY: Mapping[Capability, frozenset[str]] = {
    Capability.session: frozenset(
        {
            "id",
            "root_id",
            "parent_id",
            "fork_origin",
            "workspace",
            "workspace_id",
            "owner",
            "is_unattended",
            "agent",
            "plugin_source",
            "mode",
            "folder",
            "plan",
            "turn",
            "rewound_at",
            "about",
            "flows",
        }
    ),
    Capability.records: frozenset({"query", "tail", "get", "groups"}),
    Capability.paths: frozenset({"scratch"}),
    Capability.calls: frozenset({"resolve", "field", "turn_calls", "query", "view_rows"}),
    Capability.tasks: frozenset({"query", "observe"}),
    Capability.artifacts: frozenset({"get", "query", "read"}),
    Capability.settings: frozenset({"get"}),
    Capability.file: frozenset({"info", "companions", "read", "path", "linked"}),
    Capability.web: frozenset({"request"}),
}
#: Those of them a data function has without listing them: the plugin's own records and scratch
#: folder, and the file its viewer was opened on. What shows it more of the conversation, or goes online, is listed on
#: the class like anywhere else, so that the card says it.
FREE_FOR_DATA = frozenset({Capability.records, Capability.file, Capability.paths})


class HostReason(StrEnum):
    """Why a call to the host failed."""

    capability_not_granted = "capability_not_granted"
    #: A data function or a read-only tool asked for something that changes state.
    read_only = "read_only"
    #: Code that only reads sent something other than ``GET`` or ``HEAD``, and the person did not
    #: allow it.
    method_not_allowed = "method_not_allowed"
    #: There is no conversation, as in a view opened outside one.
    no_conversation = "no_conversation"
    #: The turn, or the conversation, was stopped.
    stopped = "stopped"
    #: A value given is not one the method takes. The message says which.
    invalid = "invalid"
    record_unknown = "record_unknown"
    #: The group changed after it was read. Read it again.
    records_changed = "records_changed"
    #: The scope has no conversation, or not this one.
    scope_unavailable = "scope_unavailable"
    call_unknown = "call_unknown"
    #: The call is another branch's: neither this conversation nor its subagents made it.
    call_outside = "call_outside"
    call_running = "call_running"
    #: The call's result has no such field, or is not data.
    field_unknown = "field_unknown"
    tool_unknown = "tool_unknown"
    #: A rule, a behavior or the person refused the call.
    tool_refused = "tool_refused"
    tool_failed = "tool_failed"
    process_not_started = "process_not_started"
    process_timed_out = "process_timed_out"
    role_unknown = "role_unknown"
    model_unavailable = "model_unavailable"
    model_failed = "model_failed"
    artifact_unknown = "artifact_unknown"
    #: The path is outside the folders the plugin may use.
    path_outside = "path_outside"
    task_unknown = "task_unknown"
    subagent_unknown = "subagent_unknown"
    setting_unknown = "setting_unknown"
    context_unknown = "context_unknown"
    compaction_failed = "compaction_failed"
    file_unavailable = "file_unavailable"
    #: More of a file than one read gives. Read it in parts.
    too_large = "too_large"
    #: The plugin does not declare the host and the person did not add it, or it is CLIO itself.
    host_not_allowed = "host_not_allowed"
    #: The plugin's class lists no sign-in with this name, or not for this host.
    sign_in_unknown = "sign_in_unknown"
    #: The person was asked for the sign-in and did not give it, or nobody was there to ask.
    sign_in_missing = "sign_in_missing"
    request_failed = "request_failed"


class HostError(Exception):
    """A call to the host failed. ``reason`` is the code, the message says it in words."""

    def __init__(self, reason: HostReason, message: str) -> None:
        super().__init__(message)
        self.reason = HostReason(reason)


class CapabilityNotGranted(HostError):
    """The plugin's class does not list the capability its code used."""

    def __init__(self, capability: Capability, plugin: str) -> None:
        super().__init__(
            HostReason.capability_not_granted,
            f"{plugin} uses host.{capability}, which it does not list: add "
            f"Capability.{capability} to capabilities on its class",
        )
        self.capability = capability
        self.plugin = plugin


# --------------------------------------------------------------------------- #
# session
# --------------------------------------------------------------------------- #


class PlanStatus(StrEnum):
    """How far the conversation's plan is."""

    draft = "draft"
    #: The person approved it.
    approved = "approved"
    #: The agent is working on it.
    active = "active"
    done = "done"
    abandoned = "abandoned"


@dataclass(frozen=True)
class PlanState:
    """The plan of the conversation. A subagent sees the plan of the one that started it."""

    text: str
    status: PlanStatus
    #: The items of its acceptance checklist, in order.
    checklist: tuple[str, ...] = ()


@dataclass(frozen=True)
class TurnState:
    """The turn that runs, or the last one.

    Attributes:
        id: The turn.
        message_id: The message that began it.
        source: Who sent that message.
        started_at: When it started, as ISO 8601 text.
        person_at: When the person last wrote, answered or approved something.
        planning: The agent is in plan mode: it reads and proposes, and changes nothing.
        waiting: It waits for the person, or for work of the conversation that still runs.
    """

    id: str
    message_id: str = ""
    source: PromptSource = PromptSource.person
    started_at: str = ""
    person_at: str = ""
    planning: bool = False
    waiting: bool = False


class ConversationOrigin(StrEnum):
    """How a conversation came to be."""

    #: The person, or a script, started it.
    started = "started"
    #: The person went on from an earlier message of another one.
    branch = "branch"
    #: An agent went on beside itself.
    fork = "fork"
    #: An agent gave it a task.
    subagent = "subagent"
    #: It is a step of a workflow.
    step = "step"


@dataclass(frozen=True)
class FlowInfo:
    """A flow the conversation's agent has.

    Attributes:
        id: Its name, which starts it.
        plugin: The plugin that brings it.
        description: What it is for, in its author's words.
        shape: The drawing of its steps its author made; empty when there is none.
    """

    id: str
    plugin: str
    description: str = ""
    shape: str = ""


@dataclass(frozen=True)
class ConversationInfo:
    """What another conversation is, for a list of branches or subagents.

    Attributes:
        id: The conversation.
        title: Its title, or the name its subagent was given.
        agent: Its agent, as ``plugin/agent``.
        origin: How it came to be.
        parent: The conversation it came from; empty for one that was started.
        note: What it was made for, in the words of whoever made it.
        step: The step of the workflow it is.
        folder: The folder of its own it works in, when it has one.
        task: The task that runs it (``host.tasks.observe``).
        state: How far that task is.
        created_at: When it was made.
    """

    id: str
    title: str = ""
    agent: str = ""
    origin: ConversationOrigin = ConversationOrigin.started
    parent: str = ""
    note: str = ""
    step: str = ""
    folder: str = ""
    task: str = ""
    state: TaskState | None = None
    created_at: str = ""


class PluginSource(StrEnum):
    """How this plugin came to a conversation."""

    #: The agent has it, itself or through a plugin that needs it.
    agent = "agent"
    #: The conversation's mode brings it.
    mode = "mode"
    #: The person added it, or it is one of their own.
    person = "person"
    script = "script"
    #: It comes with CLIO.
    core = "core"


@runtime_checkable
class Session(Protocol):
    """Which conversation this is. Its values are plain attributes."""

    @property
    def id(self) -> str:
        """The conversation; empty in a view opened outside one."""

    @property
    def root_id(self) -> str:
        """The conversation at the top of the tree this one belongs to."""

    @property
    def parent_id(self) -> str:
        """The conversation that started this subagent; empty for one a person started."""

    @property
    def fork_origin(self) -> str:
        """The conversation this one was forked from; empty when it was not."""

    @property
    def workspace(self) -> str:
        """The folder of the workspace."""

    @property
    def workspace_id(self) -> str:
        """The workspace."""

    @property
    def owner(self) -> str:
        """The person whose conversation it is."""

    @property
    def agent(self) -> str:
        """The agent, as ``plugin/agent``."""

    @property
    def is_unattended(self) -> bool:
        """Nobody is there to answer a question, as in a script."""

    @property
    def plugin_source(self) -> PluginSource:
        """How this plugin came to the conversation."""

    @property
    def mode(self) -> str:
        """The mode of the conversation, such as ``science`` or ``coding``."""

    @property
    def folder(self) -> str:
        """The folder the conversation works in: its own, or the workspace's."""

    async def status(self, text: str) -> None:
        """Show one line beside the message box, with the plugin's name; empty clears it."""

    async def plan(self) -> PlanState | None:
        """The conversation's plan, if it has one."""

    async def turn(self) -> TurnState | None:
        """The turn that runs, or the last one; ``None`` before the first."""

    async def rewound_at(self) -> str:
        """When the person last rewound or cleared this conversation; empty when never.

        Work that takes a while reads it before and after: what it was made from may be gone.
        """

    async def about(self, conversation: str) -> ConversationInfo:
        """What a conversation is: one of this tree, or one that holds records of the plugin.

        Raises:
            HostError: ``scope_unavailable`` for any other.
        """

    async def flows(self) -> tuple[FlowInfo, ...]:
        """The flows the conversation's agent has, of every plugin; not the agent's own loop."""


# --------------------------------------------------------------------------- #
# context
# --------------------------------------------------------------------------- #


@runtime_checkable
class Context(Protocol):
    """The conversation as the model reads it. The original always stays in clio-core."""

    async def size(self) -> ContextSize:
        """How full it is."""

    async def view(self) -> ModelView:
        """What the next request would hold, without a hook's changes."""

    async def retire(self, ids: Sequence[str]) -> None:
        """Take these records out of the context from now on."""

    async def replace(self, id: str, text: str) -> None:  # noqa: A002 - the plan's name
        """Put ``text`` in place of one record from now on."""

    async def compact(self, focus: str = "") -> None:
        """Compact the conversation, before the next request when a turn runs."""


# --------------------------------------------------------------------------- #
# records
# --------------------------------------------------------------------------- #


class RecordScope(StrEnum):
    """Which conversations' records are meant."""

    conversation = "conversation"
    #: The conversation at the top, and every subagent under it.
    tree = "tree"
    #: Every conversation of the workspace.
    workspace = "workspace"


@dataclass(frozen=True)
class RecordLink:
    """How a record belongs to something else.

    ``to`` is the id of a record, or the reference of a call (``call:...``) or of an artifact
    (``artifact:...``).
    """

    relation: str
    to: str


@dataclass(frozen=True)
class NewRecord:
    """A record to write.

    Attributes:
        kind: The plugin's own word for it, such as ``observation``.
        body: What it says, as data.
        links: What it belongs to. Every record a link names must exist where the plugin can
            read it.
        group: The set it is part of, across conversations, such as one study or one board: the
            id of the record that started it. Empty: it is in none. ``self``
            (:data:`OWN_GROUP`): it starts one.
        key: What makes it one record: the same key in the same conversation gives back the
            first one and writes nothing. Empty: the key of the tool call that writes it with
            its place in that call, so a call that is run again writes nothing twice.
    """

    kind: str
    body: Mapping[str, Any]
    links: tuple[RecordLink, ...] = ()
    group: str = ""
    key: str = ""


#: The ``group`` of a record that starts one: the group gets the id of the record.
OWN_GROUP = "self"


@dataclass(frozen=True)
class Record:
    """One record, as it was written. Records are never edited or removed.

    A change is another record that links to the first.
    """

    id: str
    kind: str
    body: Mapping[str, Any]
    links: tuple[RecordLink, ...] = ()
    group: str = ""
    #: The conversation that wrote it.
    conversation: str = ""
    #: The call that wrote it, as ``call:<conversation>/<id>``; empty outside a call.
    call: str = ""
    #: When it was written, as ISO 8601 text.
    created_at: str = ""
    #: It was written in a part that was rewound or cleared, or needs a record that was. Only
    #: a query with ``undone=True`` returns one.
    undone: bool = False


@dataclass(frozen=True)
class RecordPage:
    """What a query found, in the order it was written, the oldest first.

    The calls the agent makes in one step run at the same time. What they write is in the order
    of the calls, whichever of them wrote first.

    ``revision`` stands for all records that the question is about, found or not: give it to
    ``append`` and nothing is written when another one was added in between.
    """

    records: tuple[Record, ...]
    revision: str
    #: Give this as ``after`` to read on; empty at the end.
    next: str = ""

    def __iter__(self) -> Iterator[Record]:
        return iter(self.records)

    def __len__(self) -> int:
        return len(self.records)


@dataclass(frozen=True)
class RecordGroup:
    """A group of records and where its records were written."""

    id: str
    #: The record that started it.
    first: Record
    conversations: tuple[str, ...] = ()
    #: How many records it has.
    size: int = 0
    last_at: str = ""


@runtime_checkable
class Records(Protocol):
    """The plugin's own records, kept in clio-core with the conversation that wrote them.

    No plugin reads another's. A record written in a part of the conversation the person
    rewound or cleared is no longer returned, as if it was never written; ``undone=True`` shows
    those too. What a fork copied stays the original conversation's: read the group, or the
    workspace, to see it from the fork.
    """

    async def append(
        self,
        kind: str,
        body: Mapping[str, Any],
        *,
        links: Sequence[RecordLink] = (),
        group: str = "",
        key: str = "",
        revision: str = "",
    ) -> Record:
        """Write one record in this conversation (:class:`NewRecord` says what each part is).

        With ``revision``, of the page the plugin decided on, it is written only when nothing
        was added since: a sum over earlier records, such as what is left of a budget, still
        holds when the new one is written.

        Raises:
            HostError: ``records_changed`` when something was added since, ``record_unknown``
                when a link names no record.
        """

    async def append_all(
        self, records: Sequence[NewRecord], *, revision: str = ""
    ) -> tuple[Record, ...]:
        """Write all of them or none. A link and a ``group`` may name one before it by its ``key``."""

    async def query(
        self,
        kind: str | Sequence[str] = (),
        *,
        scope: RecordScope = RecordScope.conversation,
        group: str = "",
        conversation: str = "",
        where: Mapping[str, Any] | None = None,
        links_to: str = "",
        after: str = "",
        limit: int = 0,
        undone: bool = False,
    ) -> RecordPage:
        """Records of ``kind`` (all kinds without one), the oldest first.

        ``group`` gives the whole group, whichever conversation of the workspace wrote it, and
        ``scope`` is then not looked at. ``conversation`` reads one other conversation of the
        workspace. ``where`` names fields of the body and the value each must have
        (``{"status": "open"}``, ``{"outcome.value": "pass"}``). ``links_to`` keeps the records
        with a link to that id. ``limit`` is the most records of one page; 0 leaves it to CLIO.
        """

    async def tail(
        self,
        kind: str | Sequence[str] = (),
        *,
        scope: RecordScope = RecordScope.conversation,
        group: str = "",
        limit: int = 1,
    ) -> tuple[Record, ...]:
        """The last ``limit`` records, the oldest of them first."""

    async def get(self, id: str) -> Record:  # noqa: A002
        """One record, wherever in the workspace it was written."""

    async def groups(
        self,
        kind: str = "",
        *,
        scope: RecordScope = RecordScope.workspace,
        conversation: str = "",
    ) -> tuple[RecordGroup, ...]:
        """The groups with a record in ``scope``, or in one conversation, the oldest first.

        ``kind`` keeps the groups that a record of that kind started.
        """


# --------------------------------------------------------------------------- #
# calls
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ViewRows:
    """Rows a tool result gave for a view by name, in its ``_meta``.

    A later result with the same ``group`` and ``key`` takes the place of an earlier one.
    """

    view: str
    rows: tuple[Mapping[str, Any], ...]
    group: str = ""
    key: str = ""
    #: The call that gave them.
    call: str = ""
    at: str = ""


@runtime_checkable
class Calls(Protocol):
    """The tool calls of this conversation and of the subagents under it. Read-only.

    A fork has the calls it copied. A call the person rewound past is unknown.

    ``query`` and ``view_rows`` also read another conversation of the workspace that holds
    records of the plugin: it was there when they were written, and could read them then.
    """

    async def resolve(self, ref: str) -> CallRecord:
        """One call by its reference, or by its id for one of this conversation.

        Raises:
            HostError: ``call_unknown``, or ``call_outside`` for another branch's.
        """

    async def field(self, ref: str, path: str) -> Any:
        """One value inside the result of a call: ``readings.0.value`` or ``/readings/0/value``.

        It reads the whole result, wherever CLIO saved it, also that of a call which went on
        as a task. CLIO's own wrapping of a result is not part of the path.

        Raises:
            HostError: ``call_running``, or ``field_unknown`` with the fields there are.
        """

    async def turn_calls(self) -> tuple[CallRecord, ...]:
        """The calls of this turn, in order."""

    async def query(
        self, *, since: str = "", tool: str = "", conversation: str = ""
    ) -> tuple[CallRecord, ...]:
        """This conversation's calls in order, from ``since`` (ISO 8601 text) on."""

    async def view_rows(self, view: str, *, conversation: str = "") -> tuple[ViewRows, ...]:
        """What the calls gave for ``view``, the newest of each ``group`` and ``key``."""


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ToolInfo:
    """A tool the conversation has."""

    name: str
    title: str = ""
    description: str = ""
    parameters: Mapping[str, Any] = field(default_factory=dict)
    read_only: bool = False
    #: The plugin that brings it.
    plugin: str = ""


@runtime_checkable
class Tools(Protocol):
    """The tools of the conversation, called as the agent calls them.

    They are there while the agent works. At the ``stop`` point the turn is over and they are
    not: call a tool from a ``tool_result`` hook, a tool or a command.
    """

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> CallRecord:
        """Call a tool. The same behaviors and permissions apply as to the agent's calls.

        Raises:
            HostError: ``tool_unknown``, ``tool_refused`` or ``tool_failed``.
        """

    async def listed(self) -> tuple[ToolInfo, ...]:
        """The tools the conversation has now."""

    async def original(self, arguments: Mapping[str, Any]) -> Any:
        """In a tool with ``replaces=``: call the tool it replaces, and give its result."""


# --------------------------------------------------------------------------- #
# processes
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ProcessResult:
    """How a program ended."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    #: ``stdout`` or ``stderr`` is only the end of what the program wrote.
    truncated: bool = False

    @property
    def ok(self) -> bool:
        """It ended with 0."""

        return self.exit_code == 0


@runtime_checkable
class RunningProcess(Protocol):
    """A program that runs. It is stopped with the conversation's work."""

    @property
    def pid(self) -> int:
        """Its process id."""

    async def write(self, text: str) -> None:
        """Give it more input."""

    async def read_line(self) -> str:
        """Its next line of output, without the line end; empty text at the end of it."""

    async def wait(self, timeout: float | None = None) -> ProcessResult:
        """Wait until it ends."""

    async def stop(self) -> None:
        """Stop it, and every process it started."""


@runtime_checkable
class Processes(Protocol):
    """Programs, inside the conversation's fence and without a credential around them."""

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
        timeout: float | None = None,
    ) -> ProcessResult:
        """Run a program to its end. ``env`` is added to a clean environment."""

    async def start(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
    ) -> RunningProcess:
        """Start a program and go on."""


# --------------------------------------------------------------------------- #
# questions
# --------------------------------------------------------------------------- #


class AnsweredBy(StrEnum):
    """Who answered a question."""

    person = "person"
    #: The agent that started this subagent.
    parent = "parent"
    #: Nobody was there: the rule for that case.
    policy = "policy"


@dataclass(frozen=True)
class Answer:
    """What came back for a question."""

    #: The option chosen, or what was typed; empty when nobody chose.
    choice: str = ""
    comment: str = ""
    answered_by: AnsweredBy = AnsweredBy.person
    #: The person or the conversation that answered.
    responder: str = ""
    #: ``choice`` is one of the options that mean yes.
    approved: bool = False


@runtime_checkable
class Questions(Protocol):
    """Questions to the person. They work with no turn running too."""

    async def ask(
        self,
        question: str,
        *,
        options: Sequence[str] = (),
        approves: Sequence[str] = (),
        always: bool = False,
        unattended: Unattended | None = None,
        about: Sequence[str] = (),
        key: str = "",
    ) -> Answer:
        """Ask, and wait for the answer. The first five mean what they mean in ``hook.ask``.

        ``options`` may be given without ``approves`` here, for a choice that is no yes or no.
        In a script's run such a question gets no choice, answered by ``policy``.
        ``about`` names the records the question is about: a view of the plugin finds the open
        question by them (``host.tasks.query``). The same ``key`` in the same conversation is
        one question, however often it is asked.

        Raises:
            HostError: ``stopped`` when the turn was stopped before an answer.
        """


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ModelUsage:
    """The tokens a request took."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class CompletionRequest:
    """What to ask a model.

    Attributes:
        text: The request.
        instructions: The system prompt.
        labels: For a classifier: the labels to choose from.
        max_tokens: The most tokens of the answer; ``None`` leaves it to CLIO.
    """

    text: str
    instructions: str = ""
    labels: tuple[str, ...] = ()
    max_tokens: int | None = None


@dataclass(frozen=True)
class Completed:
    """What a model answered."""

    text: str
    #: For a classifier: the label it chose.
    label: str = ""
    #: The model that answered, as ``provider/model``.
    model: str = ""
    usage: ModelUsage = ModelUsage()


@runtime_checkable
class Models(Protocol):
    """The models of the roles the plugin's class lists."""

    async def complete(self, role: str, request: str | CompletionRequest) -> Completed:
        """Ask the model the person has for ``role``. ``before_model`` hooks see the request.

        Raises:
            HostError: ``role_unknown``, ``model_unavailable`` or ``model_failed``.
        """


# --------------------------------------------------------------------------- #
# artifacts
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ArtifactVersion:
    """One version of an artifact. (``clio.Artifact`` is the one a finished run lists.)"""

    id: str
    version: int
    name: str
    #: Where it is on the machine CLIO runs on.
    path: str = ""
    kind: str = ""
    role: str = ""
    media_type: str = ""
    sha256: str = ""
    #: The conversation that registered it.
    conversation: str = ""
    created_at: str = ""

    @property
    def ref(self) -> str:
        """``artifact:<id>@<version>``, for a record's link."""

        return f"artifact:{self.id}@{self.version}"


@runtime_checkable
class Artifacts(Protocol):
    """The artifacts of the workspace."""

    async def register(
        self, path: str, *, role: str = "", produced_by: str = ""
    ) -> ArtifactVersion:
        """Keep a file as an artifact: a new version when the path is known already.

        ``produced_by`` is the reference of the call that made it.
        """

    async def create(self, name: str, content: str | bytes, *, kind: str = "") -> ArtifactVersion:
        """Write ``content`` to a file of the workspace and register it."""

    async def create_table(self, name: str, rows: Sequence[Mapping[str, Any]]) -> ArtifactVersion:
        """Write ``rows`` to a data file of the workspace and register it: ``runs.parquet`` or
        ``runs.csv``, by the name's ending. A column whose values are not all numbers, or all
        true or false, is text.
        """

    async def transform(
        self, inputs: Sequence[str], outputs: Sequence[str], *, call: str = ""
    ) -> None:
        """Record that ``outputs`` were made from ``inputs``: references or paths."""

    async def get(self, ref: str) -> ArtifactVersion:
        """An artifact by its reference, id or path: the last version without a number."""

    async def query(
        self, *, kind: str = "", path: str = "", conversation: str = ""
    ) -> tuple[ArtifactVersion, ...]:
        """The last versions of the workspace's artifacts, the oldest first.

        With ``path``, every version of that one.
        """

    async def read(self, ref: str) -> bytes:
        """The bytes of a version, checked against what was recorded."""


# --------------------------------------------------------------------------- #
# tasks
# --------------------------------------------------------------------------- #


class TaskState(StrEnum):
    """How far a task is."""

    running = "running"
    #: It waits for the person.
    waiting = "waiting"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    #: The scheduler or the program refused it before it did any work.
    not_started = "not_started"
    #: CLIO cannot read its state now. It is not known to have ended.
    unknown = "unknown"

    @property
    def ended(self) -> bool:
        """Nothing more will happen."""

        return self not in (TaskState.running, TaskState.waiting, TaskState.unknown)


class TaskSort(StrEnum):
    """What kind of work a task is."""

    #: A plugin's own work.
    plugin = "plugin"
    subagent = "subagent"
    question = "question"
    #: A program, a script or a job, on this computer or another.
    work = "work"


@dataclass(frozen=True)
class TaskHandle:
    """A task as it was when it was read.

    For a job on another computer, ``state`` is that of the job, not of the call that sent it.
    """

    id: str
    name: str
    state: TaskState
    sort: TaskSort = TaskSort.work
    #: The call that started it.
    call: str = ""
    conversation: str = ""
    #: What it gave back, once it completed.
    result: Any = None
    #: Why it failed.
    error: str = ""
    #: The records a question is about.
    about: tuple[str, ...] = ()
    #: What a question asks.
    question: str = ""
    #: The answers a question offers.
    options: tuple[str, ...] = ()
    #: What it is doing, in its own words.
    progress: str = ""
    started_at: str = ""
    ended_at: str = ""


@runtime_checkable
class Tasks(Protocol):
    """Work that goes on beside the turn, of this conversation and its subagents."""

    async def background(self, name: str, work: Callable[[], Awaitable[Any]]) -> TaskHandle:
        """Run ``work`` beside the turn. It goes on when the call that started it returns.

        One task with a name runs at a time: while it runs, the same name gives that one back.
        When CLIO stops, it ends as failed: what it has done belongs in ``host.records``.
        """

    async def progress(self, text: str) -> None:
        """In the work of ``background``: say what it is doing. Views that follow see it."""

    async def start_subagent(
        self, subagent: str, task: str, *, with_messages: bool = False
    ) -> TaskHandle:
        """Give ``task`` to one of the plugin's own subagents. ``result`` is its answer.

        ``with_messages`` also gives it what the person wrote in this conversation.
        """

    async def query(
        self, *, sort: TaskSort | None = None, running: bool = False, conversation: str = ""
    ) -> tuple[TaskHandle, ...]:
        """The tasks, the oldest first; with ``running`` only those that have not ended.

        ``conversation`` gives those of another conversation of the workspace that holds records
        of the plugin.
        """

    async def observe(self, task: str | TaskHandle) -> TaskHandle:
        """How a task is now."""

    async def wait(self, task: str | TaskHandle, timeout: float | None = None) -> TaskHandle:
        """Wait until it ended, or until ``timeout`` seconds have passed."""

    async def cancel(self, task: str | TaskHandle) -> TaskHandle:
        """Stop it."""


# --------------------------------------------------------------------------- #
# web
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class WebResponse:
    """What a host answered. A failure of the request itself is a :class:`HostError`; a status
    such as 404 is an answer."""

    status: int
    #: The names in lowercase.
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    #: Where the answer came from, after redirects.
    url: str = ""

    @property
    def ok(self) -> bool:
        """The status is one of success."""

        return 200 <= self.status < 300

    @property
    def text(self) -> str:
        """The body as text."""

        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        """The body as JSON data."""

        return json.loads(self.body)


@runtime_checkable
class Web(Protocol):
    """Requests to the hosts of ``network`` and ``sign_ins``, and to those the person added.

    ``sign_in`` names a sign-in the plugin's class lists: a connection the person saved in
    CLIO, or a secret they gave this plugin. CLIO adds it to the request on its way out, only
    for the hosts the sign-in is listed for. The plugin's code never has it.
    """

    async def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: str | bytes = b"",
        sign_in: str = "",
        timeout: float | None = None,
    ) -> WebResponse:
        """Send a request and give the whole answer.

        A host the plugin did not declare is not reached before the person was asked and added
        it. CLIO's own service is never reached. A redirect is followed to an allowed host only,
        and takes the sign-in along only to a host it is for.

        A tool marked read-only and a data function send ``GET`` and ``HEAD`` by themselves: the
        person is asked about any other method there.

        Raises:
            HostError: ``host_not_allowed``, ``method_not_allowed``, ``sign_in_unknown``,
                ``sign_in_missing``, ``stopped`` or ``request_failed``. The message can be shown
                to the person.
        """


# --------------------------------------------------------------------------- #
# settings, paths, file
# --------------------------------------------------------------------------- #


@runtime_checkable
class Settings(Protocol):
    """The settings the plugin's class lists."""

    async def get(self, key: str) -> Any:
        """What the person chose, else the setting's own default."""


@runtime_checkable
class Paths(Protocol):
    """Two folders of the plugin's own. Both exist when they are returned."""

    async def scratch(self) -> Path:
        """For files that are only needed for a while. They go with the conversation. A data
        function of a view opened outside one has a folder of the workspace's."""

    async def data(self) -> Path:
        """For files that stay, for every conversation of the person."""


@dataclass(frozen=True)
class FileInfo:
    """A file a viewer has open."""

    name: str
    size: int
    media_type: str = ""


@runtime_checkable
class OpenFile(Protocol):
    """The file a viewer has open, and the companions it declared. For data functions."""

    async def info(self) -> FileInfo:
        """The file."""

    async def companions(self) -> tuple[FileInfo, ...]:
        """The files that belong to it."""

    async def read(self, start: int = 0, length: int | None = None, *, name: str = "") -> bytes:
        """``length`` bytes from ``start``, to the end without one; ``name`` for a companion.

        One read gives at most 64 MiB (``too_large``): read a larger file in parts, or open
        :meth:`path` with a library that does."""

    async def path(self, name: str = "") -> Path:
        """A path this function can open for reading, on the machine it runs on."""

    async def linked(self, target: str, *, beside: Path | None = None, ask: bool = True) -> Path:
        """The path of a file that an open one names, such as an HDF5 external link's.

        A file of the workspace, or of the folder the open file is in, is given at once. For one
        elsewhere the person is asked, and their answer holds for the plugin in this
        conversation, or workspace, while CLIO runs. CLIO's own files and the person's keys stay
        closed.

        Args:
            target: The file as the other names it, relative to that one's folder or absolute.
            beside: The file that names it, when that is a linked one itself; else the open file.
            ask: ``False``: do not ask, so that a list of links raises no questions.

        Raises:
            HostError: ``path_outside`` when it may not be read, ``file_unavailable`` when it is
                not there, ``stopped`` when the question went without an answer.
        """


# --------------------------------------------------------------------------- #
# the host
# --------------------------------------------------------------------------- #


@runtime_checkable
class PluginHost(Protocol):
    """What a plugin's code can use of CLIO: one attribute per :class:`Capability` that is
    not for pages alone (:data:`FOR_PAGES`)."""

    @property
    def session(self) -> Session: ...

    @property
    def context(self) -> Context: ...

    @property
    def records(self) -> Records: ...

    @property
    def calls(self) -> Calls: ...

    @property
    def tools(self) -> Tools: ...

    @property
    def processes(self) -> Processes: ...

    @property
    def questions(self) -> Questions: ...

    @property
    def models(self) -> Models: ...

    @property
    def artifacts(self) -> Artifacts: ...

    @property
    def tasks(self) -> Tasks: ...

    @property
    def settings(self) -> Settings: ...

    @property
    def paths(self) -> Paths: ...

    @property
    def web(self) -> Web: ...

    @property
    def file(self) -> OpenFile: ...


#: The protocol of each capability of ``PluginHost``.
CAPABILITIES: Mapping[Capability, type[Any]] = {
    Capability.session: Session,
    Capability.context: Context,
    Capability.records: Records,
    Capability.calls: Calls,
    Capability.tools: Tools,
    Capability.processes: Processes,
    Capability.questions: Questions,
    Capability.models: Models,
    Capability.artifacts: Artifacts,
    Capability.tasks: Tasks,
    Capability.settings: Settings,
    Capability.paths: Paths,
    Capability.web: Web,
    Capability.file: OpenFile,
}


def host_parameter(function: Callable[..., Any]) -> str:
    """The name of the parameter ``function`` wants its :class:`PluginHost` in, else empty.

    Raises:
        ValueError: It has more than one.
    """

    found = [
        parameter.name
        for parameter in inspect.signature(function).parameters.values()
        if parameter.annotation is PluginHost
        or (
            isinstance(parameter.annotation, str)
            and parameter.annotation.strip("\"' ").rsplit(".", 1)[-1] == PluginHost.__name__
        )
    ]
    if len(found) > 1:
        names: Iterable[str] = found
        raise ValueError(
            f"{getattr(function, '__name__', function)!r} asks for PluginHost more than once: "
            + ", ".join(names)
        )
    return found[0] if found else ""


__all__ = [
    "CAPABILITIES",
    "FOR_PAGES",
    "FREE_FOR_DATA",
    "OWN_GROUP",
    "READ_ONLY",
    "Answer",
    "AnsweredBy",
    "ArtifactEdge",
    "ArtifactUse",
    "ArtifactVersion",
    "Artifacts",
    "CallRecord",
    "CallStatus",
    "Calls",
    "Capability",
    "CapabilityNotGranted",
    "Completed",
    "CompletionRequest",
    "Context",
    "ContextSize",
    "ConversationInfo",
    "ConversationOrigin",
    "FileInfo",
    "FlowInfo",
    "HostError",
    "HostReason",
    "ModelUsage",
    "ModelView",
    "Models",
    "NewRecord",
    "OpenFile",
    "Paths",
    "PlanState",
    "PlanStatus",
    "PluginHost",
    "PluginSource",
    "ProcessResult",
    "Processes",
    "Questions",
    "Record",
    "RecordGroup",
    "RecordLink",
    "RecordPage",
    "RecordScope",
    "Records",
    "RunningProcess",
    "Session",
    "Settings",
    "TaskHandle",
    "TaskSort",
    "TaskState",
    "Tasks",
    "ToolInfo",
    "Tools",
    "TurnState",
    "ViewRows",
    "Web",
    "WebResponse",
    "host_parameter",
]
