"""What a plugin declares, read from its files without running them.

:class:`PluginDeclaration` is the result of reading a class, a folder or a released package.
The packager writes a package from it, the card and the difference between two versions are
made from it (:mod:`clio_agent.plugins.card`), and a worker is told what to look up by it. It
is plain data: ``model_dump(mode="json")`` and ``model_validate`` give the same object back.

Every part says where it was read. What a part's function does is not in here; what it may
do is. A secret is named, and its value is nowhere. A value that cannot be right (an address
that is none, a reference to no plugin) is refused here with ``ValueError``: the reader leaves
it out and adds a finding, so whoever holds a declaration can rely on it.

The words an author writes (:class:`Point`, :class:`Power`, :class:`Shows`,
:class:`Capability`, :class:`RuntimeId`, :class:`RoleKind`) are names of ``clio``. They are
repeated here with the same values, because the server reads them as text from a file it does
not import.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from pydantic import BaseModel, ConfigDict, Field, field_validator

from clio._npm import parse_npm
from clio.subagent import Derive, Effects
from clio.tools import Callers
from clio.versions import PluginRef
from clio_agent.client.names import Action
from clio_agent.plugins.findings import Finding
from clio_agent.plugins.network_hosts import check_host


class PluginKind(StrEnum):
    """What a package is."""

    plugin = "plugin"
    #: Only a list of other plugins.
    pack = "pack"


class PartKind(StrEnum):
    """The kinds of part a plugin can bring."""

    tool = "tool"
    hook = "hook"
    command = "command"
    skill = "skill"
    reminder = "reminder"
    role = "role"
    setting = "setting"
    sign_in = "sign_in"
    subagent = "subagent"
    flow = "flow"
    peer = "peer"
    mcp_server = "mcp_server"
    tab = "tab"
    viewer = "viewer"
    data = "data"
    mention = "mention"
    kernel_binding = "kernel_binding"


class Point(StrEnum):
    """The points of the agent's loop a hook can be on (``clio.On``)."""

    session_start = "session_start"
    session_fork = "session_fork"
    session_end = "session_end"
    prompt_submit = "prompt_submit"
    prompt_expansion = "prompt_expansion"
    turn_start = "turn_start"
    before_model = "before_model"
    after_model = "after_model"
    model_failed = "model_failed"
    tool_call = "tool_call"
    tool_result = "tool_result"
    #: The released name of ``step_end``.
    tool_batch = "tool_batch"
    step_end = "step_end"
    pre_compact = "pre_compact"
    post_compact = "post_compact"
    subagent_start = "subagent_start"
    subagent_stop = "subagent_stop"
    stop = "stop"
    answer = "answer"
    turn_settled = "turn_settled"


class Power(StrEnum):
    """What a hook may do: the words of ``may=``, each the name of its ``hook.<name>()``."""

    deny = "deny"
    ask = "ask"
    change = "change"
    answer = "answer"
    add = "add"
    route = "route"
    again = "again"
    compact = "compact"
    finish = "finish"
    follow_up = "follow_up"
    note = "note"
    check = "check"
    revise = "revise"


class Shows(StrEnum):
    """When the person sees a reply that a hook may change (``shows=``)."""

    #: The reply is held until the hook has run.
    after = "after"
    #: The reply is shown as it comes, and replaced afterwards.
    live = "live"


class Capability(StrEnum):
    """What a plugin's code and pages use of CLIO (``clio.host.Capability``)."""

    session = "session"
    context = "context"
    records = "records"
    calls = "calls"
    tools = "tools"
    processes = "processes"
    questions = "questions"
    models = "models"
    artifacts = "artifacts"
    tasks = "tasks"
    settings = "settings"
    paths = "paths"
    web = "web"
    #: In a viewer's data function only: the open file and its companions.
    file = "file"
    #: In a page, as those after it: connections that go to any computer (WebRTC).
    live_connections = "live_connections"
    microphone = "microphone"
    camera = "camera"
    answer = "answer"
    thinking = "thinking"
    send_messages = "send_messages"
    save_changes = "save_changes"


class RuntimeId(StrEnum):
    """The programs CLIO installs for a plugin's tools (``clio.Runtime``)."""

    chromium = "chromium"
    tectonic = "tectonic"
    documents = "documents"
    ripgrep = "ripgrep"
    github_cli = "github_cli"


class RoleKind(StrEnum):
    """What the model of a role gives back."""

    text = "text"
    #: One label of a fixed set.
    classifier = "classifier"


class PeerProtocol(StrEnum):
    """How CLIO talks to a peer (``clio.external.PeerProtocol``)."""

    #: A program on this computer.
    acp = "acp"
    #: An agent at an address.
    a2a = "a2a"


def _checked_address(text: str) -> str:
    """``text`` if it is empty or an http(s) address with a host."""

    if text:
        parts = urlsplit(text)  # ValueError for a malformed one
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"{text!r} is not an http:// or https:// address")
    return text


class _Data(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Part(_Data):
    """What every part says of itself."""

    #: The name the rest of CLIO knows it by; unique among the parts of its kind.
    name: str
    #: The author's words for a person. Empty: show ``name``.
    title: str = ""
    description: str = ""
    #: What it may do (``may=``). Only a hook has any.
    powers: tuple[Power, ...] = ()
    #: The file it was read from, relative to the plugin's folder, with ``/``.
    file: str = ""
    #: The line of its definition, from 1; 0 when it has none.
    line: int = 0
    #: The top-level name in ``file`` that holds its function or class; empty for data.
    attr: str = ""


class ToolPart(Part):
    """A tool: a function with ``@tool``, or a built-in claimed with ``native_tool``."""

    kind: Literal[PartKind.tool] = PartKind.tool
    #: It claims CLIO's own tool ``name``; the plugin has no code for it.
    native: bool = False
    #: ``True``: it changes nothing; ``False``: it changes files; ``None``: not said.
    read_only: bool | None = None
    #: It only keeps records, asks the person or waits: a call of it is no work of its own.
    bookkeeping: bool = False
    #: The default permission it declares; ``None``: from ``read_only``.
    permission: Action | None = None
    callers: Callers | None = None
    defer: bool | None = None
    #: The most seconds one call may take; ``None``: no limit.
    timeout_s: float | None = None
    #: The tool it stands in for, as ``<plugin>.<tool>``.
    replaces: str = ""
    #: The parameter whose value a call's row shows after the title; empty: CLIO chooses.
    subject: str = ""


class HookPart(Part):
    """A behavior: a function with ``@hook``, or a command of a ``hooks.json``."""

    kind: Literal[PartKind.hook] = PartKind.hook
    point: Point
    #: ``False``: written before ``may=`` existed; ``powers`` are those released hooks have.
    declares_powers: bool = True
    #: The tools it is for, by name. With ``tool_pattern`` empty too: every tool.
    tools: tuple[str, ...] = ()
    #: A regular expression over tool names, when the author wrote one.
    tool_pattern: str = ""
    #: The model requests it runs on: ``agent``, ``compaction``, ... or a role's name.
    purposes: tuple[str, ...] = ()
    #: Only for one that may change a reply.
    shows: Shows | None = None
    #: ``None``: the author did not say. It counts as ``False``.
    fail_closed: bool | None = None
    #: The seconds it declares for one run; ``None``: no limit.
    timeout_s: float | None = None
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    #: The program and its arguments, for one of ``hooks.json``.
    command: tuple[str, ...] = ()
    #: The variables of CLIO's own environment that program is given, which may hold secrets.
    env: tuple[str, ...] = ()


class CommandPart(Part):
    """A command the person types. With ``attr`` it runs a function, else it is a prompt."""

    kind: Literal[PartKind.command] = PartKind.command
    aliases: tuple[str, ...] = ()
    #: What the person may write after its name, as its help shows it.
    arguments: str = ""


class SkillPart(Part):
    """A skill: a folder of the plugin, or text in the class (``Skill.text``)."""

    kind: Literal[PartKind.skill] = PartKind.skill
    #: Its folder, relative to the plugin's.
    path: str = ""
    #: Its text, when the class holds it.
    text: str = ""


class ReminderPart(Part):
    """Text the agent is given when something happens."""

    kind: Literal[PartKind.reminder] = PartKind.reminder
    event: str
    text: str


class RolePart(Part):
    """A model the plugin's code calls. ``description`` says what for."""

    kind: Literal[PartKind.role] = PartKind.role
    role: RoleKind = RoleKind.text
    #: The model it suggests (:meth:`clio.model.Prefers.to_dict`).
    prefers: dict[str, Any] = Field(default_factory=dict)


class SettingPart(Part):
    """A value the person can set on the plugin's page."""

    kind: Literal[PartKind.setting] = PartKind.setting
    default: bool | int | float | str


class Connection(StrEnum):
    """A connection the person can save whose token or key a request can carry, by its id in
    the vault's catalog. A sign-in to a subscription is not among them: ``host.models`` uses it.
    """

    ndp = "ndp"
    globus = "globus"
    github = "github"
    google_drive = "google_drive"
    dropbox = "dropbox"
    box = "box"
    argonne = "argonne"
    anthropic = "anthropic"
    openai = "openai"
    gemini = "gemini"
    openrouter = "openrouter"
    mercury = "mercury"


class SignInPart(Part):
    """A sign-in CLIO adds to requests of ``host.web``, which the plugin's code never sees."""

    kind: Literal[PartKind.sign_in] = PartKind.sign_in
    #: The person's saved connection it uses; ``None``: a secret the person gives this plugin.
    connection: Connection | None = None
    #: The only hosts it is sent to, written as in ``network``.
    hosts: tuple[str, ...] = Field(min_length=1)
    #: The header that carries it, and the word before it there; empty for none.
    header: str = "Authorization"
    scheme: str = "Bearer"

    @field_validator("hosts")
    @classmethod
    def _hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(map(check_host, value))


class SubagentPart(Part):
    """An agent the plugin brings (:class:`clio.subagent.Subagent`)."""

    kind: Literal[PartKind.subagent] = PartKind.subagent
    prompt: str = ""
    #: The file that holds the prompt, relative to the plugin's folder, in place of ``prompt``.
    prompt_file: str = ""
    plugins: tuple[str, ...] = ()
    #: The tools it is limited to; ``None``: all of its plugins'.
    tools: tuple[str, ...] | None = None
    prefers: dict[str, Any] = Field(default_factory=dict)
    flow: str = "react"
    max_iters: int = 0
    structured_outputs: dict[str, Any] = Field(default_factory=dict)
    internal: bool = False
    derive: Derive | None = None
    effects: Effects | None = None


class FlowPart(Part):
    """A flow. It runs in the server."""

    kind: Literal[PartKind.flow] = PartKind.flow
    #: The drawing its author made of what it does.
    shape: str = ""


class PeerPart(Part):
    """An agent outside CLIO that work can be handed to."""

    kind: Literal[PartKind.peer] = PartKind.peer
    protocol: PeerProtocol
    #: Where an A2A peer is; empty when the person gives the address later.
    address: str = ""
    #: The program of an ACP peer and its arguments.
    command: tuple[str, ...] = ()
    #: The function that starts it, as ``<module>:<name>``. It runs in the server.
    launcher: str = ""
    #: The names of the secrets it is given.
    secrets: tuple[str, ...] = ()

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        return _checked_address(value)


class McpServerPart(Part):
    """An MCP server."""

    kind: Literal[PartKind.mcp_server] = PartKind.mcp_server
    #: Its entry of ``mcp.json``, with a secret written ``${NAME}``; or, for a connection the
    #: person has saved, ``{"type": "clio-connection", "connection": <its name>}``.
    entry: dict[str, Any]
    #: What ``servers.<name>`` of the manifest sets: ``defer``, ``permission``, ``tools``, ...
    settings: dict[str, Any] = Field(default_factory=dict)
    #: The names of the secrets it is given.
    secrets: tuple[str, ...] = ()
    #: The plugin's files it ships with (``McpServer.stdio(files=)``), relative to its folder.
    files: tuple[str, ...] = ()

    @field_validator("entry")
    @classmethod
    def _entry(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not any(value.get(key) for key in ("command", "url", "connection")):
            raise ValueError("an MCP server has a command, a url or a connection")
        _checked_address(str(value.get("url") or ""))
        return value

    @property
    def connection(self) -> str:
        """The saved connection of the person's it uses; empty for a server of its own."""

        return str(self.entry.get("connection") or "")

    @property
    def host(self) -> str:
        """The host it is reached at; empty for a program."""

        return (urlsplit(str(self.entry.get("url") or "")).hostname or "").lower()

    @property
    def port(self) -> int | None:
        """The port its address states; ``None`` when it states none."""

        try:
            return urlsplit(str(self.entry.get("url") or "")).port
        except ValueError:
            return None

    @property
    def command(self) -> tuple[str, ...]:
        """The program and its arguments; empty for one at an address."""

        program = str(self.entry.get("command") or "")
        return (program, *map(str, self.entry.get("args") or ())) if program else ()


class TabPart(Part):
    """A tab beside the conversation, or the plugin's page in the navigation.

    It shows a ``page`` of the plugin, or a ``resource`` of its MCP server ``server``.
    """

    kind: Literal[PartKind.tab] = PartKind.tab
    #: It is the plugin's page in the navigation, not a tab.
    navigation: bool = False
    #: The title in other languages, by language tag.
    titles: dict[str, str] = Field(default_factory=dict)
    icon: str = ""
    page: str = ""
    resource: str = ""
    #: Empty: the plugin's only server.
    server: str = ""
    #: The schemes of links that open it at the place they name.
    links: tuple[str, ...] = ()
    #: The data function that gives the rows behind each address a chart or table may name.
    sources: dict[str, str] = Field(default_factory=dict)


class ViewerPart(Part):
    """A page that opens files."""

    kind: Literal[PartKind.viewer] = PartKind.viewer
    titles: dict[str, str] = Field(default_factory=dict)
    icon: str = ""
    #: Patterns over the file's name, ignoring case: ``*.cif``.
    files: tuple[str, ...]
    #: Patterns of the files beside it that it reads too.
    companions: tuple[str, ...] = ()
    page: str
    #: It may propose a changed file, which the person saves.
    edits: bool = False
    #: It asks to open its files before the person picks a viewer. Heeded only from CLIO's own
    #: plugins (:mod:`clio_agent.gact.views.selection`).
    default: bool = False


class DataPart(Part):
    """A function with ``@view_data`` that a page reads. It changes nothing."""

    kind: Literal[PartKind.data] = PartKind.data


class MentionPart(Part):
    """What ``@`` can name (:class:`clio.mentions.Mention`)."""

    kind: Literal[PartKind.mention] = PartKind.mention
    #: The title in other languages, by language tag.
    titles: dict[str, str] = Field(default_factory=dict)
    icon: str = ""
    #: Patterns of the files it finds places in; empty: it names things of its own.
    files: tuple[str, ...] = ()
    #: The data functions that list what fits, and say what the picked one is.
    find: str
    describe: str


class KernelBindingPart(Part):
    """Python bound into ``run_code`` (``kernel_bindings`` of the manifest)."""

    kind: Literal[PartKind.kernel_binding] = PartKind.kernel_binding
    requires: tuple[str, ...] = ()
    #: The file whose ``@host_call`` functions answer it. They run in the server.
    host: str = ""


AnyPart = Annotated[
    ToolPart
    | HookPart
    | CommandPart
    | SkillPart
    | ReminderPart
    | RolePart
    | SettingPart
    | SignInPart
    | SubagentPart
    | FlowPart
    | PeerPart
    | McpServerPart
    | TabPart
    | ViewerPart
    | DataPart
    | MentionPart
    | KernelBindingPart,
    Field(discriminator="kind"),
]


class PluginDeclaration(_Data):
    """A plugin as its files state it."""

    id: str
    #: Empty: it has none yet, which only sharing needs.
    version: str = ""
    kind: PluginKind = PluginKind.plugin
    title: str = ""
    description: str = ""
    author: str = ""
    license: str = ""
    homepage: str = ""
    keywords: tuple[str, ...] = ()
    category: str = ""
    #: The systems it runs on; empty for all.
    platforms: tuple[str, ...] = ()
    #: The plugins it needs, as references: ``pdf@^1``.
    requires: tuple[str, ...] = ()
    #: What a pack holds.
    members: tuple[str, ...] = ()
    #: What the model must support, and what it would like (:mod:`clio.model`).
    model: dict[str, Any] = Field(default_factory=dict)
    prefers: dict[str, Any] = Field(default_factory=dict)
    #: Text added to the agent's prompt.
    instructions: str = ""
    #: Folders with A2UI catalogs, or ids of built-in ones.
    catalogs: tuple[str, ...] = ()
    #: In the order the author listed them.
    parts: tuple[AnyPart, ...] = ()
    #: The hosts its code and pages may reach (:mod:`.network_hosts`), this computer and the
    #: person's network included. Empty: none.
    network: tuple[str, ...] = ()
    capabilities: tuple[Capability, ...] = ()
    #: The providers whose accounts of the person's its servers sign in with.
    accounts: tuple[str, ...] = ()
    #: Python packages, as PEP 508 text.
    requirements: tuple[str, ...] = ()
    #: The npm packages its pages and its Node.js programs import, as ``name@version``.
    npm_requirements: tuple[str, ...] = ()
    runtimes: tuple[RuntimeId, ...] = ()
    #: What the read found wrong.
    findings: tuple[Finding, ...] = ()

    @field_validator("requires", "members")
    @classmethod
    def _plugins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(str(PluginRef.parse(ref)) for ref in value)

    @field_validator("requirements")
    @classmethod
    def _packages(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for text in value:
            Requirement(text)  # InvalidRequirement is a ValueError
        return value

    @field_validator("npm_requirements")
    @classmethod
    def _npm_packages(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        found = [parse_npm(text) for text in value]
        if len({package.name for package in found}) != len(found):
            raise ValueError("an npm package is there twice")
        return tuple(map(str, found))

    def of[P: Part](self, kind: type[P]) -> tuple[P, ...]:
        """The parts of one kind, by their class: ``declaration.of(ToolPart)``."""

        return tuple(part for part in self.parts if isinstance(part, kind))

    @property
    def secrets(self) -> tuple[str, ...]:
        """The names of the secrets its servers and peers are given, each once."""

        servers = [part.secrets for part in self.of(McpServerPart)]
        peers = [part.secrets for part in self.of(PeerPart)]
        return tuple(dict.fromkeys(name for names in (*servers, *peers) for name in names))

    @property
    def in_server(self) -> tuple[FlowPart | PeerPart | KernelBindingPart, ...]:
        """The parts whose code runs in the server whatever plugin they are from.

        No fence holds them, so every change to such a plugin's code asks.
        """

        return (
            *self.of(FlowPart),
            *(part for part in self.of(PeerPart) if part.launcher),
            *(part for part in self.of(KernelBindingPart) if part.host),
        )
