"""The internal plugin record every source format is loaded into.

Plugin files, native Agent Plugins packages and imported Claude Code plugins all become a
:class:`PluginRecord`. The record is plain data (JSON round-trippable): it is what install
stores, what resolution reads and what the UI lists. Making it runs nothing of the plugin: a
part that is Python (a tool, a hook, a command's function, a flow) is named by its file and
the name in it, and :mod:`clio_agent.plugins.code` imports it when an accepted plugin runs it.
Such a ``module`` starts in the folder the plugin's Python is in
(:attr:`clio_agent.plugins.source.PluginSource.python_root`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from clio._rules import SCRIPT_MARKETPLACE

Severity = Literal["error", "warning"]
#: The ``code`` of a plugin that only a newer CLIO can read.
NEEDS_NEWER_CLIO = "plugin_needs_newer_clio"
#: The names of CLIO's own marketplaces: what ships inside it, and its default marketplace. A
#: name says whose a plugin is, so the plugin store gives the second to one source alone, the one
#: CLIO itself installs as its default (:meth:`~.store.PluginStore.install`), and nobody can
#: install the first.
BUILTIN_MARKETPLACE = "clio-builtin"
DEFAULT_MARKETPLACE = "clio"
PRODUCT_MARKETPLACES = frozenset({BUILTIN_MARKETPLACE, DEFAULT_MARKETPLACE})
FRAGMENT_SECTIONS = ("guidelines", "rendering", "capabilities", "domain")
#: A fragment's ``when.session``: empty (every session), ``root`` or ``delegated``.
FRAGMENT_SESSIONS = frozenset({"", "root", "delegated"})
#: The conditions a prompt fragment's ``when`` may hold.
FRAGMENT_WHEN_KEYS = frozenset({"tools", "plugins", "session", "providers", "models"})


@dataclass(frozen=True)
class Diagnostic:
    """A typed load, import or resolution finding."""

    severity: Severity
    code: str
    message: str
    plugin: str = ""
    #: Where it is (:class:`clio_agent.plugins.findings.Finding`): the file, relative to the
    #: plugin's folder, and the line in it. Empty and 0 when the row does not say.
    file: str = ""
    line: int = 0
    #: What to do about it.
    fix: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __str__(self) -> str:
        where = f"{self.plugin}: " if self.plugin else ""
        return f"{where}{self.message} [{self.code}]"


@dataclass(frozen=True)
class SkillRecord:
    id: str
    description: str
    #: Its ``SKILL.md``; empty for one a plugin file holds as ``text``.
    path: str
    text: str = ""


@dataclass(frozen=True)
class ToolRecord:
    """A tool the plugin contributes: a CLIO built-in it claims, a Python tool, or one
    whose function stays in the script that brought the plugin."""

    name: str
    kind: Literal["native", "python", "script"]
    module: str = ""
    attr: str = ""
    description: str = ""
    title: str = ""
    read_only: bool = False
    #: A call of it is no work of its own.
    bookkeeping: bool = False
    defer: bool | None = None
    #: Declared ``direct`` / ``code`` / ``both``; None: not declared.
    callers: str | None = None
    #: Declared default permission ``allow`` / ``ask`` / ``deny``; None: not declared.
    permission: str | None = None
    #: A script's tool only: its arguments' JSON schema.
    input_schema: dict[str, Any] | None = None
    #: The most seconds a call of a Python or script tool may take.
    timeout_s: float | None = None
    #: The tool it stands in for, as ``<plugin>.<tool>``.
    replaces: str = ""
    #: The parameter whose value a call's row shows after the title; empty: CLIO chooses.
    subject: str = ""


@dataclass(frozen=True)
class HookRecord:
    """A hook: an SDK ``@hook`` function, a command from an imported hooks file, or a
    function that stays in the script that brought the plugin."""

    id: str
    event: str
    kind: Literal["python", "command", "script"]
    module: str = ""
    attr: str = ""
    command: str = ""
    args: tuple[str, ...] = ()
    tools: str = ""
    timeout_ms: int = 30000
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    fail_closed: bool = False
    #: ``claude-code``: a ``hooks/hooks.json`` command, run on Claude Code's wire.
    dialect: str = ""
    #: A script's hook only: ``refuse`` or ``skip`` when the script is not running.
    offline: str = ""
    #: Its name in the interface.
    title: str = ""
    #: The words of what it may do; ``None``: its author did not say.
    may: tuple[str, ...] | None = None
    #: The most seconds one run of a function may take. A command has ``timeout_ms``.
    timeout: float | None = None
    #: The purposes of a model request it runs for.
    purposes: tuple[str, ...] = ()
    #: How a reply is shown until it has run (``after``, ``live``); empty: not said.
    shows: str = ""
    #: The server's variables a command is given: names, never values.
    env: tuple[str, ...] = ()


@dataclass(frozen=True)
class SubagentRecord:
    id: str
    description: str
    prompt: str
    plugins: tuple[str, ...]
    tools: tuple[str, ...] | None = None
    prefers: dict[str, Any] = field(default_factory=dict)
    flow: str = "react"
    max_iters: int = 0
    structured_outputs: dict[str, Any] = field(default_factory=dict)
    internal: bool = False
    #: ``caller``: the plugins are the delegating agent's resolution.
    derive: str = ""
    #: ``read``: the child runs under the read-only profile.
    effects: str = ""


@dataclass(frozen=True)
class FlowRecord:
    id: str
    module: str
    attr: str
    description: str = ""
    #: The railroad its author drew of what it does (``Flow.shape``), for the person.
    shape: str = ""


@dataclass(frozen=True)
class FragmentRecord:
    id: str
    section: str
    body: str
    path: str
    when_tools: tuple[str, ...] = ()
    when_plugins: tuple[str, ...] = ()
    generate: str = ""
    #: ``root`` or ``delegated``: the sessions it reaches; empty means both.
    when_session: str = ""
    #: Provider ids (``claude_code``, ``anthropic``) whose turns it reaches; empty means all.
    when_providers: tuple[str, ...] = ()
    #: Model id patterns (``claude-opus-*``) whose turns it reaches; empty means all.
    when_models: tuple[str, ...] = ()

    @property
    def tokens(self) -> int:
        """A deterministic size estimate: about four characters per token."""

        return (len(self.body) + 3) // 4


@dataclass(frozen=True)
class CommandRecord:
    """A command the person types: a prompt in the file ``path``, or a function."""

    id: str
    description: str
    path: str
    #: The subfolder of ``commands/`` the file sits in (``frontend``), shown beside its name.
    label: str = ""
    #: A built-in handler the file names (core plugin only).
    handler: str = ""
    aliases: tuple[str, ...] = ()
    #: One that runs a function: where that is, its title, and what may follow its name.
    module: str = ""
    attr: str = ""
    title: str = ""
    arguments: str = ""


@dataclass(frozen=True)
class ReminderRecord:
    """Text the agent is given when ``event`` happens: a ``Reminder`` of the class.

    A package's own ``injections/`` folder is read by :mod:`clio_agent.injections`.
    """

    id: str
    event: str
    text: str
    title: str = ""
    description: str = ""


@dataclass(frozen=True)
class RoleRecord:
    """A model the plugin's code calls."""

    id: str
    title: str
    description: str
    #: ``text`` or ``classifier``.
    kind: str = "text"
    prefers: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SettingRecord:
    """A value the person sets on the plugin's page."""

    id: str
    title: str
    description: str
    default: bool | int | float | str


@dataclass(frozen=True)
class TabRecord:
    """A tab, or the plugin's page in the navigation, that shows a page of the plugin.

    One that shows a resource of an MCP server is in ``PluginRecord.host``.
    """

    id: str
    title: str
    page: str
    navigation: bool = False
    titles: dict[str, str] = field(default_factory=dict)
    icon: str = ""
    #: The schemes of links that open it.
    links: tuple[str, ...] = ()
    #: The data function behind each scheme of a chart's or table's address.
    sources: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ViewerRecord:
    """A page that opens files."""

    id: str
    title: str
    page: str
    files: tuple[str, ...]
    companions: tuple[str, ...] = ()
    titles: dict[str, str] = field(default_factory=dict)
    icon: str = ""
    edits: bool = False
    default: bool = False


@dataclass(frozen=True)
class DataRecord:
    """A function a page of the plugin reads. A manifest names it without saying where it is."""

    id: str
    description: str = ""
    module: str = ""
    attr: str = ""


@dataclass(frozen=True)
class MentionRecord:
    """What ``@`` can name: places in ``files``, or with none things of its own."""

    id: str
    title: str
    #: The data functions that list what fits, and say what the picked one is.
    find: str
    describe: str
    files: tuple[str, ...] = ()
    titles: dict[str, str] = field(default_factory=dict)
    icon: str = ""


@dataclass(frozen=True)
class WorkflowRecord:
    """A declared workflow (``ai.iowarp.clio/workflows/<id>.json``, :mod:`.workflows`)."""

    id: str
    description: str
    path: str
    #: ``{"name", "description", "required"}`` per input the steps' ``{name}`` use.
    inputs: tuple[dict[str, Any], ...] = ()
    #: The steps as :class:`clio.workflow.Workflow` validates them.
    steps: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class CatalogRecord:
    id: str
    path: str


@dataclass(frozen=True)
class KernelBindingRecord:
    """Python a plugin binds into ``run_code``'s kernel under ``name`` (read, never imported)."""

    name: str
    source: str
    text: str
    digest: str
    requires: tuple[str, ...] = ()
    #: Plugin Python (under ``ai.iowarp.clio/``) whose ``@host_call`` functions answer the
    #: binding's reserved calls in the server (trusted plugins only); empty: none.
    host: str = ""


def stored_peers(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The peers of a saved plugin: an installed one's record, or its row in a resolution a
    conversation is pinned to.

    One saved while a plugin brought a single peer has it alone, as ``external_agent`` in the
    record and ``peer`` in the resolution. It is read here, and the file stays as it is.
    """

    if peers := row.get("peers"):
        return list(peers)
    return [one] if (one := row.get("external_agent") or row.get("peer")) else []


@dataclass(frozen=True)
class PluginRecord:
    """Everything a plugin contributes, as data."""

    id: str
    version: str
    description: str
    kind: Literal["plugin", "pack"]
    format: Literal["agent-plugins", "claude-code"]
    root: str
    marketplace: str = ""
    requires: tuple[str, ...] = ()
    members: tuple[str, ...] = ()
    model: dict[str, Any] = field(default_factory=dict)
    prefers: dict[str, Any] = field(default_factory=dict)
    skills: tuple[SkillRecord, ...] = ()
    mcp_servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: tuple[ToolRecord, ...] = ()
    hooks: tuple[HookRecord, ...] = ()
    subagents: tuple[SubagentRecord, ...] = ()
    flows: tuple[FlowRecord, ...] = ()
    fragments: tuple[FragmentRecord, ...] = ()
    commands: tuple[CommandRecord, ...] = ()
    workflows: tuple[WorkflowRecord, ...] = ()
    catalogs: tuple[CatalogRecord, ...] = ()
    kernel_bindings: tuple[KernelBindingRecord, ...] = ()
    reminders: tuple[ReminderRecord, ...] = ()
    roles: tuple[RoleRecord, ...] = ()
    settings: tuple[SettingRecord, ...] = ()
    tabs: tuple[TabRecord, ...] = ()
    viewers: tuple[ViewerRecord, ...] = ()
    data: tuple[DataRecord, ...] = ()
    mentions: tuple[MentionRecord, ...] = ()
    #: The hosts its code and pages may reach; empty: none.
    network: tuple[str, ...] = ()
    #: What its code uses of ``PluginHost``, the Python packages it needs (PEP 508) and the
    #: programs CLIO installs for its tools.
    capabilities: tuple[str, ...] = ()
    requirements: tuple[str, ...] = ()
    #: The npm packages its pages and Node.js programs need, as ``name@version``.
    npm_requirements: tuple[str, ...] = ()
    runtimes: tuple[str, ...] = ()
    workflow_state: dict[str, Any] | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    executable_digest: str = ""
    text_digest: str = ""
    keywords: tuple[str, ...] = ()
    #: The category its manifest or marketplace entry declares (``plugin.json``
    #: ``category``, or a Claude Code marketplace's), else empty: what ``offer_plugin``
    #: searches by category (OL-D11).
    category: str = ""
    #: It has Python, and is not trusted yet: its parts are listed, and none of them runs.
    python_pending: bool = False
    #: Tool disclosure from the ``ai.iowarp.clio`` extension: ``defer`` for the whole
    #: plugin and ``servers`` (per MCP server: ``defer``, ``description``).
    disclosure: dict[str, Any] = field(default_factory=dict)
    #: The connector this plugin follows (``follows`` in ``ai.iowarp.clio``, CN9): it
    #: joins and leaves the person's additions with that connector and is not offered
    #: in plugin pickers.
    follows: str = ""
    #: Host semantics from the ``ai.iowarp.clio`` extension, normalized: ``tabs``
    #: (each naming its server), ``accounts`` and ``elicitation``. Empty when none.
    host: dict[str, Any] = field(default_factory=dict)
    #: The HTML files its tabs, left-bar page and viewers show. A page is code.
    pages: tuple[str, ...] = ()
    #: Host OS platforms this plugin supports (empty = all platforms).
    platforms: tuple[str, ...] = ()
    #: The external agents it brings, as :meth:`clio.ExternalAgent.declaration` says each. A
    #: script's own are complete (:func:`clio_agent.plugins.script_declarations.peer_record`).
    peers: tuple[dict[str, Any], ...] = ()

    def __post_init__(self) -> None:
        # A plugin whose one server is a known clio-kit server follows that server's
        # connector (LZ-D8): shown once with it, mounted only while it is on.
        # A server a script brings is the script's own, whatever program it runs.
        own = self.marketplace == SCRIPT_MARKETPLACE
        if not own and not self.follows and self.mcp_servers:
            from clio_agent.connectors.kit_entries import kit_follow  # noqa: PLC0415

            object.__setattr__(self, "follows", kit_follow(self.mcp_servers))

    @property
    def errors(self) -> list[Diagnostic]:
        return [row for row in self.diagnostics if row.severity == "error"]

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def has_executable_parts(self) -> bool:
        # Native packages declare tools, subagents and flows in Python.
        # A script's tools and hooks run in the script: the server runs nothing of them.
        tools = [tool for tool in self.tools if tool.kind != "script"]
        hooks = [hook for hook in self.hooks if hook.kind != "script"]
        # A kernel binding is Python too, although it is read as text and runs in the kernel.
        python = self.format == "agent-plugins" and bool(
            tools
            or self.subagents
            or self.kernel_bindings
            or self.data
            or any(command.attr for command in self.commands)
            or self.python_pending
        )
        parts = (self.mcp_servers, hooks, self.flows, python, self.peers, self.pages)
        return any(map(bool, parts))

    def npm_owner(self) -> dict[str, Any] | None:
        """Whose npm packages a program of it imports, for the row of that program; ``None``: it
        states none."""

        if not self.npm_requirements:
            return None
        return {
            "marketplace": self.marketplace,
            "plugin": self.id,
            "root": self.root,
            "requirements": list(self.npm_requirements),
        }

    def tool_names(self) -> list[str]:
        return [tool.name for tool in self.tools]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PluginRecord":
        """Read a stored record.

        A part that a newer CLIO stored with something this one does not know makes the plugin
        not valid (:data:`NEEDS_NEWER_CLIO`), and no other plugin of the store.
        """

        unknown: list[str] = []

        def rows(key: str, kind: type) -> tuple[Any, ...]:
            out = []
            for row in data.get(key) or []:
                values = dict(row)
                for name in (
                    "args",
                    "before",
                    "after",
                    "plugins",
                    "when_tools",
                    "when_plugins",
                    "when_providers",
                    "when_models",
                    "requires",
                    "aliases",
                    "inputs",
                    "steps",
                    "may",
                    "purposes",
                    "env",
                    "files",
                    "companions",
                ):
                    if name in values and isinstance(values[name], list):
                        values[name] = tuple(values[name])
                if kind is SubagentRecord and isinstance(values.get("tools"), list):
                    values["tools"] = tuple(values["tools"])
                try:
                    out.append(kind(**values))
                except TypeError:
                    unknown.append(key)
            return tuple(out)

        record = cls(
            id=data["id"],
            version=data.get("version") or "",
            description=data.get("description") or "",
            kind=data.get("kind") or "plugin",
            format=data.get("format") or "agent-plugins",
            root=data.get("root") or "",
            marketplace=data.get("marketplace") or "",
            requires=tuple(data.get("requires") or ()),
            members=tuple(data.get("members") or ()),
            model=dict(data.get("model") or {}),
            prefers=dict(data.get("prefers") or {}),
            skills=rows("skills", SkillRecord),
            mcp_servers={str(k): dict(v) for k, v in (data.get("mcp_servers") or {}).items()},
            tools=rows("tools", ToolRecord),
            hooks=rows("hooks", HookRecord),
            subagents=rows("subagents", SubagentRecord),
            flows=rows("flows", FlowRecord),
            fragments=rows("fragments", FragmentRecord),
            commands=rows("commands", CommandRecord),
            workflows=rows("workflows", WorkflowRecord),
            catalogs=rows("catalogs", CatalogRecord),
            kernel_bindings=rows("kernel_bindings", KernelBindingRecord),
            reminders=rows("reminders", ReminderRecord),
            roles=rows("roles", RoleRecord),
            settings=rows("settings", SettingRecord),
            tabs=rows("tabs", TabRecord),
            viewers=rows("viewers", ViewerRecord),
            data=rows("data", DataRecord),
            mentions=rows("mentions", MentionRecord),
            network=tuple(data.get("network") or ()),
            capabilities=tuple(data.get("capabilities") or ()),
            requirements=tuple(data.get("requirements") or ()),
            npm_requirements=tuple(data.get("npm_requirements") or ()),
            runtimes=tuple(data.get("runtimes") or ()),
            workflow_state=data.get("workflow_state"),
            diagnostics=rows("diagnostics", Diagnostic),
            executable_digest=data.get("executable_digest") or "",
            text_digest=data.get("text_digest") or "",
            keywords=tuple(data.get("keywords") or ()),
            category=str(data.get("category") or ""),
            python_pending=bool(data.get("python_pending")),
            disclosure=dict(data.get("disclosure") or {}),
            follows=str(data.get("follows") or ""),
            host=dict(data.get("host") or {}),
            pages=tuple(data.get("pages") or ()),
            platforms=tuple(data.get("platforms") or ()),
            peers=tuple(map(dict, stored_peers(data))),
        )
        if not unknown:
            return record
        wrong = Diagnostic(
            "error",
            NEEDS_NEWER_CLIO,
            f"A newer CLIO stored its {', '.join(dict.fromkeys(unknown))} in a form that this one "
            "does not know",
            record.id,
            fix="Update CLIO.",
        )
        return replace(record, diagnostics=(*record.diagnostics, wrong))
