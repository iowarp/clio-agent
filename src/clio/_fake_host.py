"""``FakeHost``: a ``PluginHost`` in memory, for trying a plugin's code with no server.

Its records, its access rules and its paths into results are the server's own
(:mod:`clio._host_records`, :mod:`clio._host_rules`). What a server would have recorded is given
to it, or made with the methods of :class:`FakeHost` that a real host does not have.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import inspect
import io
import json
import os
import shutil
import subprocess
import tempfile
import weakref
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from clio._host_records import ARTIFACT_PREFIX, CALL_PREFIX, KeptRecord, RecordBook, plain
from clio._host_rules import (
    GuardedHost,
    HostAccess,
    ProgramRun,
    check_argv,
    check_table,
    not_started,
    path_names,
    step_into,
    web_method,
    yes_options,
)
from clio.hooks.calls import ArtifactEdge, ArtifactUse, CallRecord, ContextSize
from clio.hooks.view import ModelView, TextPart, ViewError, ViewMessage, ViewRole
from clio.hooks.words import CallOrigin, CallStatus, Unattended
from clio.host import (
    Answer,
    AnsweredBy,
    ArtifactVersion,
    Capability,
    Completed,
    CompletionRequest,
    ConversationInfo,
    ConversationOrigin,
    FileInfo,
    FlowInfo,
    HostError,
    HostReason,
    NewRecord,
    PlanState,
    PluginSource,
    ProcessResult,
    Record,
    RecordGroup,
    RecordLink,
    RecordPage,
    RecordScope,
    TaskHandle,
    TaskSort,
    TaskState,
    ToolInfo,
    TurnState,
    ViewRows,
    WebResponse,
)

type Tool = Callable[..., Any]

#: The background work that runs in this context, for ``tasks.progress``.
_WORK: ContextVar[str] = ContextVar("clio_fake_work", default="")


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class _Conversation:
    """What a conversation of the fake holds."""

    info: ConversationInfo
    root: str
    calls: list[CallRecord] = field(default_factory=list)
    #: The calls and turns the person rewound past.
    undone: set[str] = field(default_factory=set)
    cleared_at: str = ""
    rewound_at: str = ""
    tasks: dict[str, TaskHandle] = field(default_factory=dict)
    view_rows: list[ViewRows] = field(default_factory=list)
    status: dict[str, str] = field(default_factory=dict)


class _World:
    """The conversations of one workspace, and what was given for each capability."""

    def __init__(self, given: dict[str, Any]) -> None:
        self.given = given
        self.conversations: dict[str, _Conversation] = {}
        self.records: dict[tuple[str, str], list[KeptRecord]] = {}
        self.artifacts: list[ArtifactVersion] = []
        self.answers: list[Any] = list(given.get("questions") or ())
        self.asked: dict[tuple[str, str], Answer] = {}
        self.running: dict[str, asyncio.Task[Any]] = {}
        self.view: ModelView | None = given.get("context")
        root = given.get("workspace")
        if root:
            self.root = Path(root)
        else:
            self.root = Path(tempfile.mkdtemp(prefix="clio-fake-host-"))
            self._cleanup = weakref.finalize(self, shutil.rmtree, str(self.root), True)
        self.folder = self.root / "workspace" if not root else self.root
        self.folder.mkdir(parents=True, exist_ok=True)

    def add(self, origin: ConversationOrigin, parent: str = "", **about: Any) -> str:
        name = f"conv_{len(self.conversations) + 1}"
        info = ConversationInfo(
            id=name, origin=origin, parent=parent, created_at=_now(), **{"title": name, **about}
        )
        under = origin in (ConversationOrigin.subagent, ConversationOrigin.step)
        root = self.conversations[parent].root if under else name
        self.conversations[name] = _Conversation(info=info, root=root)
        return name

    def below(self, conversation: str) -> list[str]:
        """``conversation`` and every subagent under it."""

        found = [conversation]
        for name, other in self.conversations.items():
            info = other.info
            if info.parent in found and other.root != name and name not in found:
                found.append(name)
        return found


class FakeHost(GuardedHost):
    """A ``PluginHost`` in memory that behaves as the real one does.

    ::

        host = FakeHost(plugin="notebook", questions=["Yes"], settings={"limit": 20})
        ref = host.record_call("measure", {"value": 3.1})
        await add_reading("3.1", host.during(ref))
        assert len(await host.records.query("reading")) == 1

    Args:
        plugin: Whose host it is.
        capabilities: What the plugin's class lists; all of them when it is left out.
        access: ``read_only`` for a tool marked read-only, ``data`` for a data function.
        given: What the conversation holds, by capability:

            - ``session``: a mapping with any of ``agent``, ``owner``, ``mode``,
              ``is_unattended``, ``plugin_source``, ``plan``, ``turn`` and ``flows``.
            - ``context``: a :class:`~clio.hooks.view.ModelView`.
            - ``calls``: :class:`CallRecord` values. :meth:`record_call` makes one.
            - ``tools``: a function for each tool, by its name.
            - ``questions``: the answers, in order: the text chosen, or an :class:`Answer`.
              With none left nobody is there, and a question that takes a yes gets
              one unless it says ``unattended=Unattended.deny``.
            - ``models``: for each role the text it answers, or a function of the request.
            - ``settings``: the value of each setting.
            - ``web``: for each host what it answers: a function of ``(method, path, sign_in)``
              that gives a :class:`~clio.host.WebResponse` or data. Another host is not allowed,
              nor is another method than ``GET`` or ``HEAD`` for code that only reads: CLIO would
              ask the person, and here they said no.
            - ``subagents``: for each what it answers, or a function of its task.
            - ``tasks``: :class:`TaskHandle` values that are there already.
            - ``file``: the open file and its companions, name to bytes, the open one first.
            - ``workspace``: a folder. Without one, a new one that goes with the host.
            - ``original``: what the tool answers that this one replaces.

    Programs that ``host.processes`` starts really run, in the workspace and with no fence.
    """

    def __init__(
        self,
        *,
        plugin: str = "test",
        capabilities: Collection[Capability] | None = None,
        access: HostAccess = HostAccess.full,
        **given: Any,
    ) -> None:
        super().__init__(
            plugin, tuple(Capability) if capabilities is None else capabilities, access
        )
        known = {str(name) for name in Capability} | {"subagents", "workspace", "original"}
        if unknown := sorted(set(given) - known):
            raise TypeError(f"FakeHost takes no {', '.join(unknown)}: it takes {sorted(known)}")
        self.world = _World(given)
        self.conversation = self.world.add(ConversationOrigin.started)
        self._during = ""
        self._turn = ""
        self._step = ("", 0)
        here = self.world.conversations[self.conversation]
        for call in given.get("calls") or ():
            here.calls.append(
                replace(
                    call,
                    ref=call.ref or f"{CALL_PREFIX}{self.conversation}/{uuid4().hex[:8]}",
                    conversation=call.conversation or self.conversation,
                )
            )
        for task in given.get("tasks") or ():
            here.tasks[task.id] = replace(task, conversation=task.conversation or self.conversation)

    # ---- what a server would do -----------------------------------------------------

    def _at(self, conversation: str, **changes: Any) -> FakeHost:
        other = object.__new__(FakeHost)
        GuardedHost.__init__(
            other,
            changes.get("plugin", self.plugin),
            changes.get("capabilities", self.capabilities),
            changes.get("access", self.access),
        )
        other.world = self.world
        other.conversation = conversation
        other._during = changes.get("call", "")
        other._turn = changes.get("turn", "")
        other._step = changes.get("step", ("", 0))
        return other

    def during(self, call: str, *, step: str = "", place: int = 0) -> FakeHost:
        """The host the code of one tool call gets.

        ``step`` names the step of the agent that made several calls at once, and ``place`` is
        this one's place among them.
        """

        return self._at(self.conversation, call=call, step=(step, place))

    def in_turn(self, turn: str) -> FakeHost:
        """The host a hook gets in one turn, outside a call."""

        return self._at(self.conversation, turn=turn)

    def of(
        self,
        plugin: str = "",
        *,
        access: HostAccess | None = None,
        capabilities: Collection[Capability] | None = None,
    ) -> FakeHost:
        """This conversation as another plugin, or as code of another kind, has it."""

        return self._at(
            self.conversation,
            plugin=plugin or self.plugin,
            access=access or self.access,
            capabilities=self.capabilities if capabilities is None else capabilities,
        )

    def branch(self) -> FakeHost:
        """A conversation the person branched off this one: it has a copy of its calls."""

        name = self.world.add(ConversationOrigin.branch, self.conversation)
        self.world.conversations[name].calls = [
            replace(call, ref=f"{CALL_PREFIX}{name}/{call.ref.rpartition('/')[2]}")
            for call in self._here.calls
            if call.ref not in self._here.undone
        ]
        return self._at(name)

    def child(self, agent: str = "") -> FakeHost:
        """A subagent of this conversation."""

        return self._at(self.world.add(ConversationOrigin.subagent, self.conversation, agent=agent))

    def outside(self) -> FakeHost:
        """The host of a view opened in the workspace, outside a conversation."""

        return self._at("")

    def record_call(
        self,
        tool: str,
        result: Any = None,
        arguments: Mapping[str, Any] | None = None,
        *,
        view_rows: ViewRows | None = None,
        **fields: Any,
    ) -> str:
        """Record a finished call of this conversation, and give its reference.

        ``fields`` are those of :class:`CallRecord`, such as ``status``.
        """

        ref = f"{CALL_PREFIX}{self.conversation}/{uuid4().hex[:8]}"
        text = json.dumps(result, sort_keys=True, default=str)
        at = _now()
        told = dict(arguments or {})
        self._here.calls.append(
            CallRecord(
                **{
                    "ref": ref,
                    "tool": tool,
                    "arguments": told,
                    "original": told,
                    "result": result,
                    "sha256": hashlib.sha256(text.encode()).hexdigest(),
                    "conversation": self.conversation,
                    "agent": self._here.info.agent,
                    "started_at": at,
                    "completed_at": at,
                    **fields,
                }
            )
        )
        if view_rows is not None:
            self._here.view_rows.append(replace(view_rows, call=ref, at=at))
        return ref

    def rewind(self, to: str = "") -> None:
        """Rewind this conversation past the call ``to``, or past everything: that call, the
        ones after it and what they wrote are undone."""

        here = self._here
        refs = [call.ref for call in here.calls]
        here.undone.update(refs[refs.index(to) if to else 0 :])
        here.rewound_at = _now()

    def undo_turn(self, turn: str) -> None:
        """Rewind past one turn, with what its hooks wrote."""

        self._here.undone.add(turn)
        self._here.rewound_at = _now()

    def clear(self) -> None:
        """Clear this conversation: everything written in it so far is undone."""

        self._here.cleared_at = self._here.rewound_at = _now()

    def status_line(self) -> str:
        """What the plugin shows beside the message box."""

        return self._here.status.get(self.plugin, "")

    @property
    def _here(self) -> _Conversation:
        if not self.conversation:
            raise HostError(
                HostReason.no_conversation, "this view was opened outside a conversation"
            )
        return self.world.conversations[self.conversation]

    def _reach(self, conversation: str) -> _Conversation:
        """A conversation this plugin may read: of the tree, or one that holds its records."""

        if not conversation:
            return self._here
        near = self.conversation and conversation in self.world.below(self.conversation)
        if near or self.world.records.get((self.plugin, conversation)):
            return self.world.conversations[conversation]
        raise HostError(
            HostReason.scope_unavailable,
            f"{conversation!r} is not of this conversation and holds no records of {self.plugin}",
        )

    def part(self, capability: Capability) -> Any:
        """The fake of one capability."""

        return _PARTS[capability](self)


# ---- the capabilities -----------------------------------------------------------------


class _Session:
    def __init__(self, host: FakeHost) -> None:
        self._host = host
        self._given: Mapping[str, Any] = host.world.given.get("session") or {}

    def __getattr__(self, name: str) -> Any:
        defaults: dict[str, Any] = {
            "owner": "person",
            "agent": "",
            "mode": "science",
            "is_unattended": False,
            "plugin_source": PluginSource.person,
        }
        if name not in defaults:
            raise AttributeError(name)
        return self._given.get(name, defaults[name])

    @property
    def id(self) -> str:
        return self._host.conversation

    @property
    def root_id(self) -> str:
        return self._host._here.root if self.id else ""

    @property
    def parent_id(self) -> str:
        return self._host._here.info.parent if self.id and self.root_id != self.id else ""

    @property
    def fork_origin(self) -> str:
        info = self._host._here.info if self.id else None
        branched = (ConversationOrigin.branch, ConversationOrigin.fork)
        return info.parent if info is not None and info.origin in branched else ""

    @property
    def workspace(self) -> str:
        return str(self._host.world.folder)

    @property
    def workspace_id(self) -> str:
        return "workspace"

    @property
    def folder(self) -> str:
        return (self._host._here.info.folder if self.id else "") or self.workspace

    async def status(self, text: str) -> None:
        self._host._here.status[self._host.plugin] = " ".join(text.split())

    async def plan(self) -> PlanState | None:
        return self._given.get("plan")

    async def turn(self) -> TurnState | None:
        return self._given.get("turn")

    async def rewound_at(self) -> str:
        return self._host._here.rewound_at

    async def flows(self) -> tuple[FlowInfo, ...]:
        return tuple(self._given.get("flows") or ())

    async def about(self, conversation: str) -> ConversationInfo:
        return self._host._reach(conversation).info


class _Context:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    async def size(self) -> ContextSize:
        words = " ".join(message.text for message in (await self.view()).messages).split()
        return ContextSize(tokens=len(words))

    async def view(self) -> ModelView:
        self._host._here  # noqa: B018 - refuses a view opened outside a conversation
        if self._host.world.view is None:
            raise HostError(HostReason.context_unknown, "this conversation has no context yet")
        return self._host.world.view

    async def retire(self, ids: Sequence[str]) -> None:
        await self._change(tuple(ids), lambda view: view.drop(tuple(ids)))

    async def replace(self, id: str, text: str) -> None:  # noqa: A002
        await self._change((id,), lambda view: view.replace(id, text))

    async def _change(self, ids: tuple[str, ...], change: Callable[[ModelView], ModelView]) -> None:
        view = await self.view()
        there = {name for message in view.messages for name in message.ids}
        if missing := [name for name in ids if name not in there]:
            raise HostError(
                HostReason.context_unknown, f"the context has no record {', '.join(missing)}"
            )
        try:
            self._host.world.view = replace(change(view), changes=())
        except ViewError as exc:
            raise HostError(HostReason.invalid, str(exc)) from exc

    async def compact(self, focus: str = "") -> None:
        view = await self.view()
        said = f"Summary of {len(view.messages)} messages" + (f" about {focus}" if focus else "")
        part = TextPart(f"summary-{uuid4().hex[:8]}", said)
        self._host.world.view = ModelView((ViewMessage(ViewRole.user, (part,)),), view.system)


class _Book(RecordBook):
    def __init__(self, host: FakeHost) -> None:
        super().__init__(
            host.plugin, host.conversation, call=host._during, turn=host._turn, step=host._step
        )
        self.world = host.world
        self.host = host

    def load(self, conversation: str) -> Sequence[KeptRecord]:
        return self.world.records.get((self.plugin, conversation), [])

    def store(self, rows: Sequence[KeptRecord]) -> None:
        self.world.records.setdefault((self.plugin, self.conversation), []).extend(rows)

    def tree(self) -> Collection[str]:
        root = self.world.conversations[self.conversation].root
        return [name for name, other in self.world.conversations.items() if other.root == root]

    def workspace(self) -> Collection[str]:
        return [name for plugin, name in self.world.records if plugin == self.plugin]

    def in_workspace(self, conversation: str) -> bool:
        return conversation in self.world.conversations

    def groups_of(self, conversation: str) -> Collection[str]:
        return dict.fromkeys(row.record.group for row in self.load(conversation))

    def holders(self, group: str) -> Collection[str]:
        return [name for name in self.workspace() if group in self.groups_of(name)]

    def rewound(self, row: KeptRecord) -> bool:
        written = self.world.conversations[row.record.conversation]
        return (
            row.record.call in written.undone
            or (bool(row.turn) and row.turn in written.undone)
            or bool(written.cleared_at and row.record.created_at < written.cleared_at)
        )

    def call_rewound(self, ref: str) -> bool:
        return any(ref in other.undone for other in self.world.conversations.values())

    def check_reference(self, ref: str) -> None:
        if ref.startswith(ARTIFACT_PREFIX):
            _Artifacts(self.host).found(ref)
        else:
            _Calls(self.host).found(ref)

    @contextmanager
    def writing(self) -> Iterator[None]:
        yield


class _Records:
    def __init__(self, host: FakeHost) -> None:
        self._book = _Book(host)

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
        new = NewRecord(kind, body, tuple(links), group, key)
        return (await self.append_all([new], revision=revision))[0]

    async def append_all(
        self, records: Sequence[NewRecord], *, revision: str = ""
    ) -> tuple[Record, ...]:
        return self._book.append_all(records, revision=revision)

    async def query(self, kind: str | Sequence[str] = (), **asked: Any) -> RecordPage:
        return self._book.query(kind, **asked)

    async def tail(self, kind: str | Sequence[str] = (), **asked: Any) -> tuple[Record, ...]:
        return self._book.tail(kind, **asked)

    async def get(self, id: str) -> Record:  # noqa: A002
        return self._book.get(id)

    async def groups(
        self,
        kind: str = "",
        *,
        scope: RecordScope = RecordScope.workspace,
        conversation: str = "",
    ) -> tuple[RecordGroup, ...]:
        return self._book.groups(kind, scope=scope, conversation=conversation)


class _Calls:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    def found(self, ref: str) -> CallRecord:
        """:meth:`clio.host.Calls.resolve`, which a record's link is checked with too."""

        here = self._host._here  # refuses a view opened outside a conversation
        name = (
            ref if ref.startswith(CALL_PREFIX) else f"{CALL_PREFIX}{self._host.conversation}/{ref}"
        )
        world = self._host.world
        for conversation in world.below(self._host.conversation):
            other = world.conversations[conversation]
            for call in other.calls:
                if call.ref == name and call.ref not in other.undone:
                    return call
        elsewhere = any(call.ref == name for o in world.conversations.values() for call in o.calls)
        if elsewhere and name not in here.undone:
            raise HostError(
                HostReason.call_outside,
                f"{ref} is a call of another branch: neither this conversation nor its "
                "subagents made it",
            )
        raise HostError(HostReason.call_unknown, f"{ref} is no recorded call")

    async def resolve(self, ref: str) -> CallRecord:
        return self.found(ref)

    async def field(self, ref: str, path: str) -> Any:
        names = path_names(path)
        call = self.found(ref)
        if call.status is CallStatus.running:
            raise HostError(HostReason.call_running, f"{call.ref} is still running")
        value = call.result
        for name in names:
            value = step_into(value, name, path=path, ref=call.ref)
        return plain(value, path)

    async def turn_calls(self) -> tuple[CallRecord, ...]:
        turn = await _Session(self._host).turn()
        return await self.query(since=turn.started_at if turn is not None else "")

    async def query(
        self, *, since: str = "", tool: str = "", conversation: str = ""
    ) -> tuple[CallRecord, ...]:
        other = self._host._reach(conversation)
        return tuple(
            call
            for call in other.calls
            if call.ref not in other.undone
            and (not since or call.started_at >= since)
            and (not tool or call.tool == tool)
        )

    async def view_rows(self, view: str, *, conversation: str = "") -> tuple[ViewRows, ...]:
        other = self._host._reach(conversation)
        newest: dict[tuple[str, str], ViewRows] = {}
        for rows in other.view_rows:
            if rows.view == view and rows.call not in other.undone:
                newest[rows.group, rows.key] = rows
        return tuple(newest.values())


class _Tools:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    @property
    def _tools(self) -> Mapping[str, Tool]:
        return self._host.world.given.get("tools") or {}

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> CallRecord:
        self._host._here  # noqa: B018 - refuses a view opened outside a conversation
        if name not in self._tools:
            raise HostError(HostReason.tool_unknown, f"the conversation has no tool {name!r}")
        given = dict(arguments or {})
        try:
            result = await _called(self._tools[name], **given)
        except PermissionError as exc:
            self._host.record_call(name, None, given, status=CallStatus.refused)
            raise HostError(HostReason.tool_refused, str(exc)) from exc
        except Exception as exc:
            self._host.record_call(name, str(exc), given, status=CallStatus.failed)
            raise HostError(HostReason.tool_failed, f"{name}: {exc}") from exc
        ref = self._host.record_call(name, result, given, origin=CallOrigin.plugin)
        return _Calls(self._host).found(ref)

    async def listed(self) -> tuple[ToolInfo, ...]:
        return tuple(
            ToolInfo(name=name, description=inspect.getdoc(tool) or "")
            for name, tool in self._tools.items()
        )

    async def original(self, arguments: Mapping[str, Any]) -> Any:
        original = self._host.world.given.get("original")
        if original is None:
            raise HostError(HostReason.tool_unknown, "this tool replaces none")
        return await _called(original, **dict(arguments))


async def _called(function: Any, *args: Any, **kwargs: Any) -> Any:
    value = function(*args, **kwargs) if callable(function) else function
    return await value if inspect.isawaitable(value) else value


class _Processes:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
        timeout: float | None = None,
    ) -> ProcessResult:
        running = self._started(argv, cwd, env)
        running.feed(stdin)
        try:
            return await running.wait(timeout)
        except BaseException:
            await running.stop()
            raise

    async def start(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
    ) -> ProgramRun:
        running = self._started(argv, cwd, env)
        if stdin:
            await running.write(stdin)
        return running

    def _started(self, argv: Sequence[str], cwd: str, env: Mapping[str, str] | None) -> ProgramRun:
        command = check_argv(argv)
        folder = self._host.world.folder / cwd
        clean = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
        try:
            process = subprocess.Popen(  # noqa: S603 - a test's own program
                command,
                cwd=folder,
                env={**clean, **(env or {})},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise not_started(command, exc) from exc
        return ProgramRun(process, process.kill)


class _Questions:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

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
        if not question.strip():
            raise HostError(HostReason.invalid, "a question needs its text")
        yes = yes_options(options, approves)
        here, world = self._host._here, self._host.world
        if key and (known := world.asked.get((self._host.conversation, key))) is not None:
            return known
        handle = f"task_{uuid4().hex[:8]}"
        task = TaskHandle(
            id=handle,
            name=question,
            state=TaskState.waiting,
            sort=TaskSort.question,
            call=self._host._during,
            conversation=self._host.conversation,
            about=tuple(about),
            question=question,
            options=tuple(options) or ("Yes", "No"),
            started_at=_now(),
        )
        here.tasks[handle] = task
        if world.answers:
            given = world.answers.pop(0)
            given = await _called(given, question) if callable(given) else given
            answer = (
                given
                if isinstance(given, Answer)
                else Answer(choice=str(given), responder="person")
            )
            answer = replace(answer, approved=answer.choice in yes)
        else:
            allowed = bool(yes) and unattended is not Unattended.deny
            answer = Answer(
                choice=yes[0] if allowed else "", answered_by=AnsweredBy.policy, approved=allowed
            )
        here.tasks[handle] = replace(task, state=TaskState.completed, ended_at=_now())
        if key:
            world.asked[self._host.conversation, key] = answer
        return answer


class _Models:
    def __init__(self, host: FakeHost) -> None:
        self._given: Mapping[str, Any] = host.world.given.get("models") or {}

    async def complete(self, role: str, request: str | CompletionRequest) -> Completed:
        if role not in self._given:
            raise HostError(HostReason.role_unknown, f"the plugin's class lists no role {role!r}")
        asked = CompletionRequest(request) if isinstance(request, str) else request
        answer = await _called(self._given[role], asked)
        done = (
            answer if isinstance(answer, Completed) else Completed(text=str(answer), model="fake")
        )
        if not asked.labels:
            return done
        label = done.label or done.text.strip()
        if label not in asked.labels:
            raise HostError(HostReason.model_failed, f"the model answered {label!r}, no label")
        return replace(done, label=label)


class _Artifacts:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    @property
    def _all(self) -> list[ArtifactVersion]:
        return self._host.world.artifacts

    def found(self, ref: str) -> ArtifactVersion:
        """:meth:`clio.host.Artifacts.get`."""

        name, _, version = ref.removeprefix(ARTIFACT_PREFIX).partition("@")
        path = str(self._host.world.folder / name)
        rows = [row for row in self._all if name in (row.id, row.name) or row.path == path]
        if version:
            rows = [row for row in rows if str(row.version) == version]
        if not rows:
            raise HostError(HostReason.artifact_unknown, f"{ref!r} is no artifact here")
        return rows[-1]

    async def register(
        self, path: str, *, role: str = "", produced_by: str = ""
    ) -> ArtifactVersion:
        self._host._here  # noqa: B018 - refuses a view opened outside a conversation
        folder = self._host.world.folder.resolve()
        target = (folder / path).resolve()
        if not target.is_relative_to(folder):
            raise HostError(HostReason.path_outside, f"{path} is outside the workspace")
        if not target.is_file():
            raise HostError(HostReason.artifact_unknown, f"there is no file {path}")
        if produced_by:
            _Calls(self._host).found(produced_by)
        return self._kept(target, role=role, produced_by=produced_by)

    def _kept(
        self, target: Path, *, role: str = "", kind: str = "", produced_by: str = ""
    ) -> ArtifactVersion:
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        earlier = [row for row in self._all if row.path == str(target)]
        if earlier and earlier[-1].sha256 == digest:
            return earlier[-1]
        made = ArtifactVersion(
            id=earlier[0].id if earlier else f"artifact_{uuid4().hex[:12]}",
            version=len(earlier) + 1,
            name=target.relative_to(self._host.world.folder.resolve()).as_posix(),
            path=str(target),
            kind=kind,
            role=role,
            sha256=digest,
            conversation=self._host.conversation,
            created_at=_now(),
        )
        self._all.append(made)
        if produced_by:
            self._edge(produced_by, ArtifactEdge.generated, made)
        return made

    def _edge(self, call: str, edge: ArtifactEdge, made: ArtifactVersion) -> None:
        use = ArtifactUse(edge, made.sha256, made.id, made.version, made.path)
        for other in self._host.world.conversations.values():
            other.calls = [
                replace(row, artifacts=(*row.artifacts, use)) if row.ref == call else row
                for row in other.calls
            ]

    async def create(self, name: str, content: str | bytes, *, kind: str = "") -> ArtifactVersion:
        self._host._here  # noqa: B018 - refuses a view opened outside a conversation
        folder = self._host.world.folder.resolve()
        target = (folder / name).resolve()
        if not name or not target.is_relative_to(folder):
            raise HostError(HostReason.path_outside, f"{name} is outside the workspace")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)
        return self._kept(target, kind=kind)

    async def create_table(self, name: str, rows: Sequence[Mapping[str, Any]]) -> ArtifactVersion:
        check_table(name, rows)
        if not name.lower().endswith(".csv"):
            raise HostError(HostReason.invalid, f"{name}: FakeHost writes tables as .csv only")
        text = io.StringIO(newline="")
        columns = dict.fromkeys(key for row in rows for key in row)
        writer = csv.DictWriter(text, fieldnames=list(columns))
        writer.writeheader()
        writer.writerows(rows)
        return await self.create(name, text.getvalue(), kind="dataset")

    async def transform(
        self, inputs: Sequence[str], outputs: Sequence[str], *, call: str = ""
    ) -> None:
        made = [self.found(ref) for ref in outputs]
        used = [self.found(ref) for ref in inputs]
        ref = call or self._host._during
        if not ref:
            raise HostError(HostReason.call_unknown, "say which call made them: call='call:...'")
        _Calls(self._host).found(ref)
        for row in used:
            self._edge(ref, ArtifactEdge.used, row)
        for row in made:
            self._edge(ref, ArtifactEdge.generated, row)

    async def get(self, ref: str) -> ArtifactVersion:
        return self.found(ref)

    async def query(
        self, *, kind: str = "", path: str = "", conversation: str = ""
    ) -> tuple[ArtifactVersion, ...]:
        rows: Iterable[ArtifactVersion] = self._all
        if path:
            target = str((self._host.world.folder / path).resolve())
            rows = [row for row in rows if row.path == target]
        else:
            rows = {row.id: row for row in rows}.values()
        return tuple(
            row
            for row in rows
            if (not kind or row.kind == kind)
            and (not conversation or row.conversation == conversation)
        )

    async def read(self, ref: str) -> bytes:
        row = self.found(ref)
        try:
            data = Path(row.path).read_bytes()
        except OSError as exc:
            raise HostError(HostReason.artifact_unknown, f"{ref} is gone: {exc}") from exc
        if hashlib.sha256(data).hexdigest() != row.sha256:
            raise HostError(HostReason.artifact_unknown, f"{ref} changed since it was kept")
        return data


class _Tasks:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    def _found(self, task: str | TaskHandle) -> tuple[_Conversation, TaskHandle]:
        name = task if isinstance(task, str) else task.id
        world = self._host.world
        for conversation in world.below(self._host.conversation) if self._host.conversation else ():
            other = world.conversations[conversation]
            if name in other.tasks:
                return other, other.tasks[name]
        raise HostError(HostReason.task_unknown, f"{name!r} is no task of this conversation")

    def _begun(self, name: str, sort: TaskSort, work: Callable[[], Awaitable[Any]]) -> TaskHandle:
        here = self._host._here
        for known in here.tasks.values():
            if known.sort is sort and known.name == name and not known.state.ended:
                return known
        handle = TaskHandle(
            id=f"task_{uuid4().hex[:8]}",
            name=name,
            state=TaskState.running,
            sort=sort,
            call=self._host._during,
            conversation=self._host.conversation,
            started_at=_now(),
        )
        here.tasks[handle.id] = handle

        async def run() -> None:
            _WORK.set(handle.id)
            end: dict[str, Any]
            try:
                end = {"state": TaskState.completed, "result": plain(await work(), "the result")}
            except asyncio.CancelledError:
                end = {"state": TaskState.cancelled}
            except Exception as exc:  # noqa: BLE001 - it is what the task says
                end = {"state": TaskState.failed, "error": str(exc) or type(exc).__name__}
            here.tasks[handle.id] = replace(here.tasks[handle.id], ended_at=_now(), **end)

        self._host.world.running[handle.id] = asyncio.get_running_loop().create_task(run())
        return handle

    async def background(self, name: str, work: Callable[[], Awaitable[Any]]) -> TaskHandle:
        return self._begun(name, TaskSort.plugin, work)

    async def progress(self, text: str) -> None:
        here = self._host._here
        if _WORK.get() not in here.tasks:
            raise HostError(HostReason.task_unknown, "no work of host.tasks.background runs here")
        here.tasks[_WORK.get()] = replace(here.tasks[_WORK.get()], progress=text)

    async def start_subagent(
        self, subagent: str, task: str, *, with_messages: bool = False
    ) -> TaskHandle:
        given = self._host.world.given.get("subagents") or {}
        if subagent not in given:
            raise HostError(HostReason.subagent_unknown, f"the plugin has no subagent {subagent!r}")
        return self._begun(subagent, TaskSort.subagent, lambda: _called(given[subagent], task))

    async def query(
        self, *, sort: TaskSort | None = None, running: bool = False, conversation: str = ""
    ) -> tuple[TaskHandle, ...]:
        world = self._host.world
        if conversation:
            members = [self._host._reach(conversation)]
        else:
            self._host._here  # noqa: B018 - refuses a view opened outside a conversation
            members = [world.conversations[name] for name in world.below(self._host.conversation)]
        rows = [task for other in members for task in other.tasks.values()]
        return tuple(
            sorted(
                (
                    task
                    for task in rows
                    if (sort is None or task.sort is sort) and not (running and task.state.ended)
                ),
                key=lambda task: task.started_at,
            )
        )

    async def observe(self, task: str | TaskHandle) -> TaskHandle:
        return self._found(task)[1]

    async def wait(self, task: str | TaskHandle, timeout: float | None = None) -> TaskHandle:
        name = self._found(task)[1].id
        if (running := self._host.world.running.get(name)) is not None:
            await asyncio.wait([running], timeout=timeout)
        return self._found(name)[1]

    async def cancel(self, task: str | TaskHandle) -> TaskHandle:
        name = self._found(task)[1].id
        if (running := self._host.world.running.get(name)) is not None and not running.done():
            running.cancel()
            await asyncio.wait([running])
        other, known = self._found(name)
        if not known.state.ended:  # cancelled before it began, or only given
            other.tasks[name] = replace(known, state=TaskState.cancelled, ended_at=_now())
        return other.tasks[name]


class _Settings:
    def __init__(self, host: FakeHost) -> None:
        self._given: Mapping[str, Any] = host.world.given.get("settings") or {}

    async def get(self, key: str) -> Any:
        if key not in self._given:
            raise HostError(HostReason.setting_unknown, f"the plugin's class lists no {key!r}")
        return self._given[key]


class _Paths:
    def __init__(self, host: FakeHost) -> None:
        self._host = host

    async def scratch(self) -> Path:
        self._host._here  # noqa: B018 - refuses a view opened outside a conversation
        return self._made("scratch", self._host.conversation)

    async def data(self) -> Path:
        return self._made("data")

    def _made(self, *names: str) -> Path:
        folder = self._host.world.root.joinpath(".clio-fake", self._host.plugin, *names)
        folder.mkdir(parents=True, exist_ok=True)
        return folder


class _Web:
    def __init__(self, host: FakeHost) -> None:
        self._given: Mapping[str, Any] = host.world.given.get("web") or {}
        self._access = host.access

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
        method = web_method(self._access, method)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise HostError(HostReason.invalid, f"{url!r} is no http:// or https:// address")
        if parts.netloc not in self._given:
            raise HostError(HostReason.host_not_allowed, f"{parts.netloc} is not declared")
        answer = await _called(self._given[parts.netloc], method, parts.path, sign_in)
        if isinstance(answer, WebResponse):
            return answer
        return WebResponse(200, body=json.dumps(answer).encode(), url=url)


class _File:
    def __init__(self, host: FakeHost) -> None:
        self._host = host
        self._given: Mapping[str, bytes] = host.world.given.get("file") or {}

    def _named(self, name: str = "") -> str:
        if not self._given:
            raise HostError(HostReason.file_unavailable, "no file is open")
        wanted = name or next(iter(self._given))
        if wanted not in self._given:
            raise HostError(HostReason.file_unavailable, f"{name!r} is no companion of the file")
        return wanted

    async def info(self) -> FileInfo:
        name = self._named()
        return FileInfo(name, len(self._given[name]))

    async def companions(self) -> tuple[FileInfo, ...]:
        opened = self._named()
        return tuple(FileInfo(n, len(data)) for n, data in self._given.items() if n != opened)

    async def read(self, start: int = 0, length: int | None = None, *, name: str = "") -> bytes:
        data = self._given[self._named(name)]
        return data[start : None if length is None else start + length]

    async def path(self, name: str = "") -> Path:
        wanted = self._named(name)
        folder = self._host.world.root / ".clio-fake" / "open"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / wanted).write_bytes(self._given[wanted])
        return folder / wanted

    async def linked(self, target: str, *, beside: Path | None = None, ask: bool = True) -> Path:
        del ask  # nobody is there to be asked
        folder = self._host.world.root.resolve()
        found = ((beside.parent if beside else folder) / target).resolve()
        if not found.is_relative_to(folder):
            raise HostError(HostReason.path_outside, f"{target} is outside the workspace")
        if not found.is_file():
            raise HostError(HostReason.file_unavailable, f"{target} is not there")
        return found


_PARTS: Mapping[Capability, Callable[[FakeHost], Any]] = {
    Capability.session: _Session,
    Capability.context: _Context,
    Capability.records: _Records,
    Capability.calls: _Calls,
    Capability.tools: _Tools,
    Capability.processes: _Processes,
    Capability.questions: _Questions,
    Capability.models: _Models,
    Capability.artifacts: _Artifacts,
    Capability.tasks: _Tasks,
    Capability.settings: _Settings,
    Capability.paths: _Paths,
    Capability.web: _Web,
    Capability.file: _File,
}

__all__ = ["FakeHost"]
