"""The plugin card as data: what a plugin can see, change, stop and reach.

:func:`card` works the lines out from a :class:`~.declaration.PluginDeclaration`. A line is a
kind and values. It holds no sentence: the app writes one in the person's language, and
``plugin check`` prints one. The author's own words (titles and descriptions) are in the
lines as the author wrote them, to be shown as such.

:func:`difference` compares the lines of two versions. What the card shows is what a change
is asked about, so a change with an empty difference changed only code or text the card does
not describe. The plugin's own title, author and description are not lines.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from pydantic import BaseModel, ConfigDict, Field

from clio._npm import parse_npm
from clio.versions import PluginRef
from clio_agent.client.names import Action
from clio_agent.plugins.declaration import (
    AnyPart,
    Capability,
    Connection,
    DataPart,
    HookPart,
    McpServerPart,
    MentionPart,
    PartKind,
    PeerPart,
    PeerProtocol,
    PluginDeclaration,
    PluginKind,
    Point,
    Power,
    RuntimeId,
    Shows,
    SignInPart,
    TabPart,
    ToolPart,
    ViewerPart,
)
from clio_agent.plugins.findings import Finding
from clio_agent.plugins.network_hosts import HostPlace, place_of, split_host
from clio_agent.plugins.server_variables import identities_of
from clio_agent.plugins.servers import Identity


class LineKind(StrEnum):
    """The kinds of line, in the order the card has them."""

    #: Can see.
    sees = "sees"
    #: Can change, add to, answer for or start.
    changes = "changes"
    #: Can stop or question.
    stops = "stops"
    #: Goes online to.
    online = "online"
    #: A tool that runs without asking.
    runs = "runs"
    #: A tool in place of another.
    replaces = "replaces"
    #: A program that is started on this computer.
    starts = "starts"
    #: Hands work to an agent outside CLIO.
    hands_work = "hands_work"
    #: Uses a secret of the person's.
    secret = "secret"
    #: Signs in to other machines as the person.
    identity = "identity"
    #: Uses a connection the person has saved.
    connection = "connection"
    #: Sends one of the two along with requests of its code, which never has it.
    sign_in = "sign_in"
    #: Installs a Python package.
    installs = "installs"
    #: Installs an npm package, for its pages and its Node.js programs.
    installs_npm = "installs_npm"
    #: Downloads a program.
    downloads = "downloads"
    #: Needs another plugin, or holds it.
    requires = "requires"
    #: Uses a part of CLIO from its code, and the context engine (clio-core) where its data is.
    uses = "uses"
    #: One behavior, with the author's words and every fact about it.
    behavior = "behavior"
    #: Adds a tab, a page or a viewer.
    view = "view"
    #: Adds to what @ can name in the message box.
    names = "names"
    #: Adds any other part.
    adds = "adds"
    #: Runs with the person's own access to this computer.
    own_access = "own_access"
    #: Runs in the sandbox of the agent's commands, not in one of its own.
    shares_sandbox = "shares_sandbox"
    #: Arrived with the files of a project.
    project = "project"


class Subject(StrEnum):
    """What a plugin sees, changes or stops."""

    message = "message"
    reply = "reply"
    tool_call = "tool_call"
    tool_result = "tool_result"
    #: The agent's instructions.
    instructions = "instructions"
    #: The tools the agent has.
    tools = "tools"
    #: What is sent to the model.
    model_request = "model_request"
    #: Which model answers.
    model = "model"
    #: What the agent reads beside the conversation.
    context = "context"
    #: The agent's work on one message.
    turn = "turn"
    #: The shortening of a long conversation, and the summary it leaves.
    compaction = "compaction"
    subagent_task = "subagent_task"
    subagent_answer = "subagent_answer"
    #: That a conversation started, ended or was branched.
    conversation = "conversation"
    background_task = "background_task"
    artifact = "artifact"
    #: A file the person opens in its viewer.
    file = "file"


class ViewKind(StrEnum):
    """Where a view appears."""

    tab = "tab"
    page = "page"
    viewer = "viewer"


class _Line(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    def key(self) -> tuple[Any, ...]:
        """What the line is about: the same line of another version has the same key."""

        raise NotImplementedError


class _Filtered(_Line):
    """A line about calls: of every tool, or only of those named or matched."""

    subject: Subject
    #: Tools by name. With ``tool_patterns`` empty too: every tool, or no matter of tools.
    tools: tuple[str, ...] = ()
    #: Regular expressions over tool names.
    tool_patterns: tuple[str, ...] = ()


class SeesLine(_Filtered):
    """**Can see** ``subject``."""

    kind: Literal[LineKind.sees] = LineKind.sees

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.subject)


class ChangesLine(_Filtered):
    """**Can change** ``subject``, in the way ``power`` names.

    ``answer`` stands in for what gives ``subject``: for ``tool_result`` the tool, for
    ``reply`` the model, for ``turn`` the agent. ``shows`` says for a reply whether the person
    sees it before or after the change.
    """

    kind: Literal[LineKind.changes] = LineKind.changes
    power: Power
    shows: Shows | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.subject, self.power, self.shows)


class StopsLine(_Filtered):
    """**Can stop** (``deny``) or **question** (``ask``) ``subject``."""

    kind: Literal[LineKind.stops] = LineKind.stops
    power: Literal[Power.deny, Power.ask]

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.subject, self.power)


class OnlineLine(_Line):
    """**Goes online to** ``host``: its code and pages, or its MCP server ``server``.

    ``place`` tells a host on the internet from this computer and the person's own network,
    which the card words as lines of their own.
    """

    kind: Literal[LineKind.online] = LineKind.online
    host: str
    #: The port it states; ``None`` for the usual one.
    port: int | None = None
    place: HostPlace
    server: str = ""

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.host, self.port, self.server)


class RunsLine(_Line):
    """**Runs without asking** the tool ``name``, or every tool of the MCP server ``name``."""

    kind: Literal[LineKind.runs] = LineKind.runs
    part: Literal[PartKind.tool, PartKind.mcp_server] = PartKind.tool
    name: str
    title: str = ""
    #: The MCP server a tool belongs to; empty for one of the plugin's own.
    server: str = ""
    #: It says that it changes files (``True``) or only reads (``False``); ``None``: neither.
    can_change: bool | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.part, self.name, self.server)


class ReplacesLine(_Line):
    """``tool`` runs in place of ``replaced``."""

    kind: Literal[LineKind.replaces] = LineKind.replaces
    tool: str
    replaced: str

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.tool)


class StartsLine(_Line):
    """**Starts** a program: an MCP server, or the command of a ``hooks.json`` behavior."""

    kind: Literal[LineKind.starts] = LineKind.starts
    part: Literal[PartKind.mcp_server, PartKind.hook]
    name: str
    #: The program, then its arguments.
    command: tuple[str, ...]

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.part, self.name)


class HandsWorkLine(_Line):
    """**Hands work to** the peer ``name``."""

    kind: Literal[LineKind.hands_work] = LineKind.hands_work
    name: str
    title: str = ""
    protocol: PeerProtocol
    #: Where an A2A peer is, without anything secret; empty: an address the person chooses.
    address: str = ""
    host: str = ""
    #: The program of an ACP peer and its arguments.
    command: tuple[str, ...] = ()
    #: The plugin's function that starts it, in place of ``command``.
    launcher: str = ""

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name)


class SecretLine(_Line):
    """**Uses** the person's secret ``name`` with the server or peer ``holder``."""

    kind: Literal[LineKind.secret] = LineKind.secret
    name: str
    part: Literal[PartKind.mcp_server, PartKind.peer]
    holder: str
    #: Where it is sent; empty for a program on this computer.
    host: str = ""

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name, self.part, self.holder)


class IdentityLine(_Line):
    """**Signs in to other machines as you** with your SSH agent or Kerberos ticket: the
    server ``holder`` can use it for any machine that knows the person."""

    kind: Literal[LineKind.identity] = LineKind.identity
    identity: Identity
    #: The MCP server that has it.
    holder: str

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.identity, self.holder)


class SignInLine(_Line):
    """**Uses your saved connection** ``connection`` with ``hosts``, or a secret the person
    gives this plugin for them. CLIO sends it; the plugin's code never has it."""

    kind: Literal[LineKind.sign_in] = LineKind.sign_in
    name: str
    title: str = ""
    #: The person's saved connection; ``None``: a secret of the plugin's own.
    connection: Connection | None = None
    #: What the connection is called; empty without one.
    connection_title: str = ""
    hosts: tuple[str, ...]
    #: Its views read from the hosts with it too, without a tool being called.
    views: bool = False

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name)


class ConnectionLine(_Line):
    """**Uses** the connection ``connection`` the person has saved, as the server ``name``."""

    kind: Literal[LineKind.connection] = LineKind.connection
    name: str
    connection: str

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name)


class InstallsLine(_Line):
    """**Installs** a Python package."""

    kind: Literal[LineKind.installs] = LineKind.installs
    package: str
    #: The whole PEP 508 text.
    requirement: str

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.requirement)


class InstallsNpmLine(_Line):
    """**Installs** an npm package, and with it those it needs."""

    kind: Literal[LineKind.installs_npm] = LineKind.installs_npm
    package: str
    version: str

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.package)


class DownloadsLine(_Line):
    """**Downloads** a program the first time it is needed."""

    kind: Literal[LineKind.downloads] = LineKind.downloads
    runtime: RuntimeId
    #: About how much, on this system; ``None``: not known.
    size_bytes: int | None = None

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.runtime)


class RequiresLine(_Line):
    """Brings another plugin: one it needs, or a member of the pack."""

    kind: Literal[LineKind.requires] = LineKind.requires
    plugin: str
    #: The versions it takes; empty for any.
    range: str = ""
    #: The marketplace it must be from; empty for any that has it.
    marketplace: str = ""
    member: bool = False

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.plugin, self.member)


class UsesLine(_Line):
    """Uses one capability of ``PluginHost``."""

    kind: Literal[LineKind.uses] = LineKind.uses
    capability: Capability

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.capability)


class BehaviorLine(_Line):
    """One behavior. ``title`` and ``description`` are the author's words."""

    kind: Literal[LineKind.behavior] = LineKind.behavior
    name: str
    title: str = ""
    description: str = ""
    point: Point
    powers: tuple[Power, ...] = ()
    declares_powers: bool = True
    tools: tuple[str, ...] = ()
    tool_pattern: str = ""
    purposes: tuple[str, ...] = ()
    shows: Shows | None = None
    fail_closed: bool = False

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name)


class ViewLine(_Line):
    """**Adds** a tab, a page or a viewer."""

    kind: Literal[LineKind.view] = LineKind.view
    view: ViewKind
    name: str
    title: str = ""
    #: The title in other languages, by language tag.
    titles: dict[str, str] = Field(default_factory=dict)
    #: What a viewer opens, and what it reads beside it.
    files: tuple[str, ...] = ()
    companions: tuple[str, ...] = ()

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.view, self.name)


class NamesLine(_Line):
    """**Adds** to what ``@`` can name: places in ``files``, or with none things of its own."""

    kind: Literal[LineKind.names] = LineKind.names
    name: str
    title: str = ""
    #: The title in other languages, by language tag.
    titles: dict[str, str] = Field(default_factory=dict)
    files: tuple[str, ...] = ()

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.name)


class AddsLine(_Line):
    """**Adds** a part no other line is about."""

    kind: Literal[LineKind.adds] = LineKind.adds
    part: PartKind
    name: str
    title: str = ""

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.part, self.name)


class OwnAccessLine(_Line):
    """Runs with the person's own access: the part ``name``, or all of it when empty."""

    kind: Literal[LineKind.own_access] = LineKind.own_access
    part: PartKind | None = None
    name: str = ""

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.part, self.name)


class SharesSandboxLine(_Line):
    """The part ``name`` runs in the sandbox of the agent's commands, where the plugin's other
    parts have one each: it reads what they can, and looks up any computer's name. While it runs
    they can read what the plugin keeps in its data folder, sign-ins included."""

    kind: Literal[LineKind.shares_sandbox] = LineKind.shares_sandbox
    part: PartKind
    name: str
    #: It is given a sign-in or a secret, which the agent's commands and the other programs
    #: there can read while it runs.
    signs_in: bool = False

    def key(self) -> tuple[Any, ...]:
        return (self.kind, self.part, self.name)


class ProjectLine(_Line):
    """**In this project**, from its files."""

    kind: Literal[LineKind.project] = LineKind.project

    def key(self) -> tuple[Any, ...]:
        return (self.kind,)


CardLine = Annotated[
    SeesLine
    | ChangesLine
    | StopsLine
    | OnlineLine
    | RunsLine
    | ReplacesLine
    | StartsLine
    | HandsWorkLine
    | SecretLine
    | IdentityLine
    | ConnectionLine
    | SignInLine
    | InstallsLine
    | InstallsNpmLine
    | DownloadsLine
    | RequiresLine
    | UsesLine
    | BehaviorLine
    | ViewLine
    | NamesLine
    | AddsLine
    | OwnAccessLine
    | SharesSandboxLine
    | ProjectLine,
    Field(discriminator="kind"),
]


class CardSetting(BaseModel):
    """What the card depends on beside the plugin: where it is from and this computer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: CLIO's own: built in, or of its pinned marketplace. Its code runs in the server.
    pinned: bool = False
    #: This computer can confine a worker. Without that, every tool asks.
    can_confine: bool = True
    #: Whether this computer runs a program, by its command line, beside the agent's commands
    #: and not in a container of its own.
    outside_containers: Callable[[tuple[str, ...]], bool] = lambda _argv: False
    #: It arrived with the files of the workspace.
    project: bool = False
    #: About how much each runtime downloads on this system.
    download_bytes: Mapping[RuntimeId, int] = Field(default_factory=dict)


class Card(BaseModel):
    """One plugin, as a person reads about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    version: str = ""
    kind: PluginKind = PluginKind.plugin
    #: The author's words.
    title: str = ""
    author: str = ""
    description: str = ""
    #: CLIO holds all of its code to what the lines say. Only then may the app say what the
    #: plugin can *not* do, such as "Goes online nowhere".
    confined: bool
    lines: tuple[CardLine, ...] = ()
    findings: tuple[Finding, ...] = ()


class ChangedLine(BaseModel):
    """One line that says something else now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: CardLine
    after: CardLine


class CardDifference(BaseModel):
    """What the card of one version shows and that of another does not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    old_version: str = ""
    new_version: str = ""
    added: tuple[CardLine, ...] = ()
    removed: tuple[CardLine, ...] = ()
    changed: tuple[ChangedLine, ...] = ()

    @property
    def empty(self) -> bool:
        """Nothing the card shows has changed."""

        return not (self.added or self.removed or self.changed)


#: What passes a point, so what a hook there sees whatever it does.
_SEES: Mapping[Point, tuple[Subject, ...]] = {
    Point.session_start: (Subject.conversation,),
    Point.session_fork: (Subject.conversation,),
    Point.session_end: (Subject.conversation,),
    Point.prompt_submit: (Subject.message,),
    Point.prompt_expansion: (Subject.message,),
    Point.turn_start: (Subject.message, Subject.instructions, Subject.tools),
    Point.before_model: (
        Subject.message,
        Subject.reply,
        Subject.tool_call,
        Subject.tool_result,
        Subject.instructions,
    ),
    Point.after_model: (Subject.reply, Subject.tool_call),
    Point.model_failed: (Subject.model,),
    Point.tool_call: (Subject.tool_call,),
    Point.tool_result: (Subject.tool_call, Subject.tool_result),
    Point.tool_batch: (Subject.reply, Subject.tool_call, Subject.tool_result),
    Point.step_end: (Subject.reply, Subject.tool_call, Subject.tool_result),
    Point.pre_compact: (
        Subject.message,
        Subject.reply,
        Subject.tool_call,
        Subject.tool_result,
        Subject.compaction,
    ),
    Point.post_compact: (Subject.compaction,),
    Point.subagent_start: (Subject.subagent_task,),
    Point.subagent_stop: (Subject.subagent_answer,),
    Point.stop: (Subject.reply,),
    Point.answer: (Subject.reply,),
    Point.turn_settled: (Subject.message, Subject.reply),
}
#: What ``change`` replaces at a point.
_CHANGES: Mapping[Point, tuple[Subject, ...]] = {
    Point.prompt_submit: (Subject.message,),
    Point.prompt_expansion: (Subject.message,),
    Point.turn_start: (Subject.instructions, Subject.tools),
    Point.before_model: (Subject.model_request,),
    Point.after_model: (Subject.reply,),
    Point.tool_call: (Subject.tool_call,),
    Point.tool_result: (Subject.tool_result,),
    Point.pre_compact: (Subject.compaction,),
    Point.subagent_start: (Subject.subagent_task,),
    Point.subagent_stop: (Subject.subagent_answer,),
    Point.answer: (Subject.reply,),
}
#: What ``answer`` gives at a point, in place of the agent, the model or the tool.
_ANSWERS: Mapping[Point, Subject] = {
    Point.prompt_submit: Subject.turn,
    Point.before_model: Subject.reply,
    Point.tool_call: Subject.tool_result,
}
#: What ``deny`` and ``ask`` hold up at a point.
_STOPS: Mapping[Point, Subject] = {
    Point.session_fork: Subject.conversation,
    Point.prompt_submit: Subject.message,
    Point.prompt_expansion: Subject.message,
    Point.before_model: Subject.model_request,
    Point.tool_call: Subject.tool_call,
    Point.pre_compact: Subject.compaction,
    Point.subagent_start: Subject.subagent_task,
    Point.subagent_stop: Subject.subagent_answer,
    Point.stop: Subject.turn,
}
#: What the other powers touch, wherever they are used.
_TOUCHES: Mapping[Power, Subject] = {
    Power.add: Subject.context,
    Power.route: Subject.model,
    Power.again: Subject.model_request,
    Power.compact: Subject.compaction,
    Power.finish: Subject.turn,
    Power.follow_up: Subject.turn,
    Power.note: Subject.reply,
    Power.check: Subject.reply,
    Power.revise: Subject.reply,
}
#: What a capability lets the plugin's code see. The others show it only what is its own.
_REVEALS: Mapping[Capability, tuple[Subject, ...]] = {
    Capability.session: (Subject.conversation,),
    Capability.context: (
        Subject.message,
        Subject.reply,
        Subject.tool_call,
        Subject.tool_result,
    ),
    Capability.calls: (Subject.tool_call, Subject.tool_result),
    Capability.artifacts: (Subject.artifact,),
    Capability.tasks: (Subject.background_task,),
    Capability.file: (Subject.file,),
}
#: The points whose hooks are about one tool's call, so that ``tools`` narrows them.
_TOOL_POINTS = frozenset({Point.tool_call, Point.tool_result})


def card(declaration: PluginDeclaration, setting: CardSetting | None = None) -> Card:
    """The card of ``declaration``.

    Args:
        declaration: The plugin, as it was read.
        setting: Where it is from and what this computer can do. Default: a plugin of
            nobody CLIO knows, on a computer that can confine it.
    """

    setting = setting or CardSetting()
    lines = _merged(
        line for lines in (_access(declaration, setting), _parts(declaration)) for line in lines
    )
    order = {kind: index for index, kind in enumerate(LineKind)}
    return Card(
        id=declaration.id,
        version=declaration.version,
        kind=declaration.kind,
        title=declaration.title,
        author=declaration.author,
        description=declaration.description,
        confined=setting.can_confine
        and not setting.pinned
        and not declaration.in_server
        and not any(isinstance(line, SharesSandboxLine) for line in lines),
        lines=tuple(sorted(lines, key=lambda line: order[line.kind])),
        findings=declaration.findings,
    )


def sign_in_lines(declaration: PluginDeclaration) -> tuple[SignInLine, ...]:
    """The line of each sign-in, which a question about trust shows without the whole card."""

    from clio_agent.vault.catalog import default_catalog  # noqa: PLC0415

    known = default_catalog()
    views = Capability.web in declaration.capabilities and bool(declaration.of(DataPart))
    return tuple(
        SignInLine(
            name=part.name,
            title=part.title,
            connection=part.connection,
            connection_title=known.require(part.connection).title if part.connection else "",
            hosts=part.hosts,
            views=views,
        )
        for part in declaration.of(SignInPart)
    )


def difference(
    old: PluginDeclaration, new: PluginDeclaration, setting: CardSetting | None = None
) -> CardDifference:
    """What the card of ``new`` shows and that of ``old`` does not, and the reverse."""

    before = {line.key(): line for line in card(old, setting).lines}
    after = {line.key(): line for line in card(new, setting).lines}
    return CardDifference(
        id=new.id,
        old_version=old.version,
        new_version=new.version,
        added=tuple(line for key, line in after.items() if key not in before),
        removed=tuple(line for key, line in before.items() if key not in after),
        changed=tuple(
            ChangedLine(before=before[key], after=line)
            for key, line in after.items()
            if key in before and before[key] != line
        ),
    )


def _access(declaration: PluginDeclaration, setting: CardSetting) -> Iterable[CardLine]:
    """What it reaches as a whole, and where it runs."""

    for entry in declaration.network:
        host, port = split_host(entry)
        yield OnlineLine(host=host, port=port, place=place_of(entry))
    for text in declaration.requirements:
        yield InstallsLine(package=Requirement(text).name, requirement=text)
    for npm in map(parse_npm, declaration.npm_requirements):
        yield InstallsNpmLine(package=npm.name, version=npm.version)
    for runtime in declaration.runtimes:
        yield DownloadsLine(runtime=runtime, size_bytes=setting.download_bytes.get(runtime))
    for refs, member in ((declaration.requires, False), (declaration.members, True)):
        for ref in map(PluginRef.parse, refs):
            yield RequiresLine(
                plugin=ref.id, range=ref.range, marketplace=ref.marketplace, member=member
            )
    for capability in declaration.capabilities:
        yield UsesLine(capability=capability)
    if Capability.context in declaration.capabilities:
        yield ChangesLine(subject=Subject.context, power=Power.change)
    for capability in declaration.capabilities:
        for subject in _REVEALS.get(capability, ()):
            yield SeesLine(subject=subject)
    for tool in declaration.of(ToolPart):
        # Where a worker cannot be held to what a tool declares, the tool asks like any other.
        if (setting.can_confine or setting.pinned) and (
            tool.permission == Action.allow or (tool.read_only and tool.permission is None)
        ):
            yield RunsLine(name=tool.name, title=tool.title, can_change=_changes_files(tool))
    for server in declaration.of(McpServerPart):
        if server.settings.get("permission") == Action.allow:
            yield RunsLine(part=PartKind.mcp_server, name=server.name)
        for name, row in (server.settings.get("tools") or {}).items():
            if row.get("permission") == Action.allow:
                yield RunsLine(name=name, server=server.name)
    if not setting.pinned:
        if not setting.can_confine:
            yield OwnAccessLine()
        for part in declaration.in_server:
            yield OwnAccessLine(part=part.kind, name=part.name)
        if setting.can_confine:
            for program, signs_in in sharing_parts(declaration, setting.outside_containers):
                yield SharesSandboxLine(part=program.kind, name=program.name, signs_in=signs_in)
    if setting.project:
        yield ProjectLine()


def sharing_parts(
    declaration: PluginDeclaration, outside_containers: Callable[[tuple[str, ...]], bool]
) -> Iterable[tuple[AnyPart, bool]]:
    """The parts that run beside the agent's commands, each with whether it is given a sign-in
    or a secret."""

    for program, argv in _programs(declaration):
        if outside_containers(argv):
            if isinstance(program, McpServerPart):
                given = program.secrets or identities_of(program.entry) or declaration.accounts
            else:
                given = program.env if isinstance(program, HookPart) else ()
            yield program, bool(given)


def _programs(declaration: PluginDeclaration) -> Iterable[tuple[AnyPart, tuple[str, ...]]]:
    """The parts that are a program of their own, each with its command line."""

    for server in declaration.of(McpServerPart):
        if command := str(server.entry.get("command") or ""):
            yield server, (command, *map(str, server.entry.get("args") or ()))
    for hook in declaration.of(HookPart):
        if hook.command:
            yield hook, hook.command


def _changes_files(tool: ToolPart) -> bool | None:
    """Whether a tool changes files, as far as it is declared: by the tool, or by being, or
    standing in for, one of CLIO's that writes them. ``None``: nothing says."""

    from clio_agent.tools.fs_edit import FILE_WRITE_TOOLS  # noqa: PLC0415 - app layer

    if tool.read_only is not None:
        return not tool.read_only
    stands_for = tool.name if tool.native else tool.replaces.rpartition(".")[2]
    return True if stands_for in FILE_WRITE_TOOLS else None


def _parts(declaration: PluginDeclaration) -> Iterable[CardLine]:
    """What each part does and brings, in the order they were listed."""

    yield from sign_in_lines(declaration)
    for_mentions = {
        name for part in declaration.of(MentionPart) for name in (part.find, part.describe)
    }
    for part in declaration.parts:
        match part:
            case HookPart():
                yield from _behavior(part)
            case McpServerPart():
                yield AddsLine(part=part.kind, name=part.name, title=part.title)
                if part.connection:
                    yield ConnectionLine(name=part.name, connection=part.connection)
                elif part.host:
                    yield OnlineLine(
                        host=part.host,
                        port=part.port,
                        place=place_of(part.host),
                        server=part.name,
                    )
                elif part.command:
                    yield StartsLine(part=part.kind, name=part.name, command=part.command)
                for name in part.secrets:
                    yield SecretLine(name=name, part=part.kind, holder=part.name, host=part.host)
                for identity in identities_of(part.entry):
                    yield IdentityLine(identity=identity, holder=part.name)
            case PeerPart():
                address, host = _address(part.address)
                yield HandsWorkLine(
                    name=part.name,
                    title=part.title,
                    protocol=part.protocol,
                    address=address,
                    host=host,
                    command=part.command,
                    launcher=part.launcher,
                )
                for name in part.secrets:
                    yield SecretLine(name=name, part=part.kind, holder=part.name, host=host)
            case TabPart():
                view = ViewKind.page if part.navigation else ViewKind.tab
                yield ViewLine(view=view, name=part.name, title=part.title, titles=part.titles)
            case ViewerPart():
                yield ViewLine(
                    view=ViewKind.viewer,
                    name=part.name,
                    title=part.title,
                    titles=part.titles,
                    files=part.files,
                    companions=part.companions,
                )
                yield SeesLine(subject=Subject.file)
                if part.edits:  # it proposes; the person's Save writes
                    yield ChangesLine(subject=Subject.file, power=Power.change)
            case MentionPart():
                yield NamesLine(
                    name=part.name, title=part.title, titles=part.titles, files=part.files
                )
            case DataPart(name=name) if name in for_mentions:
                continue  # what it is for is the mention's line
            case SignInPart():
                continue  # its line is above
            case _:
                yield AddsLine(part=part.kind, name=part.name, title=part.title)
                if isinstance(part, ToolPart) and part.replaces:
                    yield ReplacesLine(tool=part.name, replaced=part.replaces)


def _behavior(hook: HookPart) -> Iterable[CardLine]:
    calls: dict[str, Any] = {}
    if hook.point in _TOOL_POINTS:
        patterns = (hook.tool_pattern,) if hook.tool_pattern else ()
        calls = {"tools": hook.tools, "tool_patterns": patterns}
    for subject in _SEES[hook.point]:
        yield SeesLine(subject=subject, **calls)
    for power in hook.powers:
        if power in (Power.deny, Power.ask):
            if hook.point in _STOPS:
                yield StopsLine(subject=_STOPS[hook.point], power=power, **calls)
        elif power == Power.change:
            for subject in _CHANGES.get(hook.point, ()):
                shows = None
                if hook.point == Point.after_model:
                    shows = hook.shows or Shows.after
                yield ChangesLine(subject=subject, power=power, shows=shows, **calls)
        elif power == Power.answer:
            if hook.point in _ANSWERS:
                yield ChangesLine(subject=_ANSWERS[hook.point], power=power, **calls)
        else:
            yield ChangesLine(subject=_TOUCHES[power], power=power, **calls)
    if hook.command:
        yield StartsLine(part=hook.kind, name=hook.name, command=hook.command)
    yield BehaviorLine(
        name=hook.name,
        title=hook.title,
        description=hook.description,
        point=hook.point,
        powers=hook.powers,
        declares_powers=hook.declares_powers,
        tools=hook.tools,
        tool_pattern=hook.tool_pattern,
        purposes=hook.purposes,
        shows=hook.shows,
        fail_closed=bool(hook.fail_closed),
    )


def _merged(lines: Iterable[CardLine]) -> list[CardLine]:
    """One line per key. Two about calls become one about the calls of both."""

    kept: dict[tuple[Any, ...], CardLine] = {}
    for line in lines:
        key = line.key()
        known = kept.get(key)
        if known is None:
            kept[key] = line
        elif isinstance(line, _Filtered) and isinstance(known, _Filtered):
            every = not (line.tools or line.tool_patterns) or not (
                known.tools or known.tool_patterns
            )
            kept[key] = known.model_copy(
                update={
                    "tools": () if every else _both(known.tools, line.tools),
                    "tool_patterns": ()
                    if every
                    else _both(known.tool_patterns, line.tool_patterns),
                }
            )
    return list(kept.values())


def _both(one: tuple[str, ...], other: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*one, *other)))


def _address(text: str) -> tuple[str, str]:
    """An address and its host, without a user name or a query, which may hold a secret."""

    if not text:
        return "", ""
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    netloc = parts.netloc.rpartition("@")[2]
    return f"{parts.scheme}://{netloc}{parts.path}", host
