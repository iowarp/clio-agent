"""Runnable peer classes: the ones a plugin on the server declares, and a script's own.

A plugin's class says what the peer is; where an A2A one is, and the token it takes, is the
operator's to say, so :meth:`ExternalAgent.declaration` refuses both. A script's own class
(:func:`defined_by_script`) says everything itself, and travels as data with the agent that
uses it (:meth:`ExternalAgent.script_declaration`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, ClassVar
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
)

from clio.agent import Agent, _first_sentence
from clio.errors import AgentDefinitionError
from clio.names import ChangeKind, ServerWord, Status, named
from clio.secret import Secret
from clio.settings import Approval
from clio.versions import valid_plugin_id


class PeerProtocol(StrEnum):
    """How CLIO talks to a peer. The base class of the peer sets it."""

    acp = "acp"
    a2a = "a2a"


class PeerWorkspace(StrEnum):
    """Where a peer works."""

    #: In the conversation's own folder.
    cwd = "cwd"
    #: In a Git worktree made for the conversation, on a branch of its own.
    worktree = "worktree"


class CommandStatus(ServerWord):
    """How far a peer got with a command. ``completed`` does not say it succeeded."""

    pending = "pending"
    in_progress = "in_progress"
    completed = "completed"
    failed = "failed"


def is_clio_coder(
    *,
    id: str,
    profile: str,
    command: str,
    args: tuple[str, ...],
    launcher: Mapping[str, str],
    workspace_mode: str,
) -> bool:
    """Match the built-in coding launcher, not its trust or permission to use a provider."""

    return (
        id == profile == command == "clio-coder"
        and args == ("acp",)
        and launcher == {"module": "clio_coder.launcher", "attr": "CoderLauncher"}
        and workspace_mode == "worktree"
    )


class CodeTask(BaseModel):
    """An assignment for a coding peer, done in a Git worktree on a branch of its own."""

    model_config = ConfigDict(extra="forbid", strict=True)

    #: What to do.
    task: str = Field(min_length=1)
    #: The conversation's title.
    title: str = ""
    #: The repository, which must be the workspace's own. Default: that one.
    repo_path: str = ""
    #: The last part of the new branch's name. Default: a name made up for it.
    branch_name: str = ""
    #: The branch or commit to start from. Default: the one checked out.
    base_ref: str | None = None
    #: Narrows what the run allows, such as ``Approval.ask`` in an unattended run. To allow
    #: more, give ``approval=`` to the run.
    approval_mode: Approval | None = None
    #: More to follow, added to ``task``.
    instructions: str = ""
    #: The files it is about.
    files: list[str] = Field(default_factory=list)
    #: What the peer should know.
    context: list[str] = Field(default_factory=list)
    #: What it must keep to.
    constraints: list[str] = Field(default_factory=list)
    #: Commands that must pass, which the peer is told to run as written.
    acceptance: list[str] = Field(default_factory=list)

    @field_validator("approval_mode", mode="before")
    @classmethod
    def _approval(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None:
            return None
        if value in ("bypass", Approval.ai_review):
            raise ValueError(
                f"a task cannot set {str(value)!r}. It may only narrow what its run allows, "
                "with Approval.ask or Approval.auto_edits: for anything else leave "
                "approval_mode out and give approval= to the run"
            )
        return value if info.mode == "json" else named("CodeTask.approval_mode", value, Approval)

    def check_approval(self, session: str) -> None:
        """Refuse an ``approval_mode`` the server would drop.

        Args:
            session: What the conversation asks about, as the server has it: an
                :class:`Approval`, or ``bypass`` where nobody is asked.

        Raises:
            ValueError: The task would allow more than the conversation does.
        """

        if self.approval_mode in (None, Approval.ask) or session in ("bypass", self.approval_mode):
            return
        raise ValueError(
            f"CodeTask.approval_mode is Approval.{self.approval_mode.name}, which allows more "
            f"than its run does ({session!r}). A task may only narrow what its run allows: leave "
            f"approval_mode out and give approval=Approval.{self.approval_mode.name} to the run"
        )


#: Both sides of a merge conflict, as ``git status`` writes them: no single kind of change.
_UNMERGED = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})


def _change_kind(letters: str) -> ChangeKind:
    """The kind of change git's status letters stand for; other text is kept as it came."""

    if letters in _UNMERGED or not letters or set(letters) - set("MTADRC?"):
        return ChangeKind(letters)
    if letters.endswith("D"):
        return ChangeKind.deleted
    if letters[0] in "AC?":
        return ChangeKind.created
    return ChangeKind.renamed if "R" in letters else ChangeKind.modified


class CodeFile(BaseModel):
    """A file a coding peer changed, as Git sees it in the peer's worktree."""

    #: Where it is, from the top of the repository.
    path: str
    #: What happened to it.
    status: ChangeKind
    #: How many lines were added.
    additions: int
    #: How many lines were removed.
    deletions: int

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: Any) -> Any:
        if isinstance(value, ChangeKind) or not isinstance(value, str):
            return value
        return _change_kind(value)


class CodeCommand(BaseModel):
    """A command a coding peer ran. Without an exit code it is not known to have worked."""

    #: The command, as it was run.
    command: str
    #: How far the peer got with it.
    status: CommandStatus
    #: Its exit code, or ``None`` when the peer gave none.
    exit_code: int | None
    #: The end of what it printed.
    output: str


class CodeCommit(BaseModel):
    """A commit a coding peer made."""

    #: Its full hash.
    sha: str
    #: The first line of its message.
    subject: str


class CodeReport(BaseModel):
    """What a coding peer did, as CLIO saw it: its commands and Git, not the peer's own claim."""

    model_config = ConfigDict(extra="allow")

    #: How the peer's turn ended.
    status: Status
    #: The peer's conversation.
    session_id: str
    #: A Markdown link that opens the conversation in the app.
    link: str
    #: What the peer answered.
    reply: str
    #: The conversation's title.
    title: str
    #: Why the turn failed; empty when it did not.
    message: str
    #: What the conversation asked about, or ``bypass`` when nobody was asked.
    approval_mode: str
    #: The latest messages the peer was sent, each cut to 600 characters.
    requests: list[str]
    #: The repository it was started from.
    repo_root: str
    #: The folder of its worktree, on the server's machine.
    worktree_path: str
    #: The branch its changes are on.
    branch: str
    #: The branch it started from.
    base_branch: str
    #: The commit it started from.
    base_commit: str
    #: The latest commit of its branch.
    head_commit: str
    #: The files that changed since the start, committed or not; at most 60.
    files: list[CodeFile]
    #: How many files changed, those left out of ``files`` too.
    files_total: int
    #: How many lines were added in all of them.
    additions: int
    #: How many lines were removed in all of them.
    deletions: int
    #: The changes as a unified diff.
    diff: str
    #: Whether ``diff`` was cut because it is long.
    diff_truncated: bool
    #: Why Git could not be read, so that the files and commits are missing; else empty.
    changes_unavailable: str
    #: The commits made since the start; at most 20.
    commits: list[CodeCommit]
    #: The latest commands the peer ran; at most 12.
    commands: list[CodeCommand]
    #: The commands the task asked to pass. Read ``commands`` for whether they ran.
    acceptance: list[str]


def _word[Word: StrEnum](cls: type, attribute: str, words: type[Word]) -> None:
    """Make a peer's own ``attribute`` a name. Plugins may write it as text."""

    value = vars(cls).get(attribute)
    if value is None or isinstance(value, words):
        return
    if value not in words._value2member_map_:
        listed = ", ".join(f"{words.__name__}.{word.name}" for word in words)
        raise AgentDefinitionError(f"{cls.__name__}.{attribute} is {value!r}, not one of {listed}")
    setattr(cls, attribute, words(value))


#: What a class may not say for a peer: a plugin's has it from the operator, and a script's
#: own says ``card`` and ``auth``.
_OPERATORS = ("url", "card", "headers", "auth", "token")
#: The name of an environment variable.
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Names of this machine, to which a token may be sent without TLS.
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


def card_problem(card: Any, *, with_token: bool = False) -> str:
    """Why ``card`` cannot be an A2A peer's address, or ``""``.

    Args:
        card: The address of its agent card, or of the server that has one.
        with_token: A token is sent there, so the way must be private.
    """

    if not isinstance(card, str) or not card.strip():
        return "is empty; give the address of its agent card, such as https://host/agent"
    try:
        parsed = urlsplit(card.strip())
        usable = bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        return "is not an address"
    if parsed.scheme not in {"http", "https"} or not usable:
        return "is not an http:// or https:// address"
    if parsed.username is not None or parsed.query or parsed.fragment:
        return "has a user name, a query or a fragment. Give the address alone, and a token as auth"
    if with_token and parsed.scheme != "https" and parsed.hostname not in LOOPBACK:
        return "is http://, where a token could be read on its way. Use https://"
    return ""


def token_variable(agent_id: str, peer_id: str) -> str:
    """The variable that holds the token of the peer ``peer_id`` that ``agent_id`` brings.

    Both sides work it out from the ids, so a definition cannot name another variable of the
    server's. CLIO hides ``CLIO_SECRET_`` names from the commands an agent runs.
    """

    text = f"CLIO_SECRET_SCRIPT_{agent_id}_PEER_{peer_id}_TOKEN"
    return "".join(char if char.isalnum() else "_" for char in text).upper()


def _peer_classes(cls: type) -> list[type]:
    """``cls`` and the peer classes below it, without the bases this module defines."""

    return [
        klass
        for klass in cls.__mro__
        if issubclass(klass, ExternalAgent) and klass.__module__ != __name__
    ]


def defined_by_script(cls: type) -> bool:
    """Whether ``cls`` says itself where its peer is, and names no plugin that would.

    Such a class is a script's own peer: an A2A class with a ``card``, or an ACP class with a
    ``command``. One that names ``plugins``, as those of :mod:`clio.marketplace.default` do,
    or a launcher, selects a peer that a plugin on the server declares.
    """

    if cls.__module__ == __name__ or not issubclass(cls, ExternalAgent):
        return False  # the bases define no peer
    if any(klass.__dict__.get("plugins") for klass in _peer_classes(cls)):
        return False
    if issubclass(cls, A2aExternalAgent):
        return bool(cls.card)
    return issubclass(cls, AcpExternalAgent) and bool(cls.command) and not cls.launcher


class ExternalAgent(Agent):
    """A peer: an agent outside CLIO's own loop, run and continued like an Agent.

    A peer takes fewer settings than an agent: :mod:`clio.peer_settings` refuses the ones it
    cannot honour before a session is made.

    A script defines its own with :class:`A2aExternalAgent` or :class:`AcpExternalAgent`:
    its ``id`` comes from the class name, its description from the docstring, and the name an
    agent delegates to it by, ``subagent``, is the id unless the class sets one.

    A plugin declares concrete subclasses too, as many as it brings, in its class's ``peers``
    or in ``ai.iowarp.clio/peers``, each with an ``id``; its ``subagent`` is optional.
    """

    without = [plugin for plugin in Agent.plugins if plugin != "core"]
    protocol: ClassVar[PeerProtocol | str] = ""
    title: ClassVar[str] = ""
    subagent: ClassVar[str] = ""
    task_type: ClassVar[type[Any] | None] = None
    report_type: ClassVar[type[Any] | None] = None
    model_proxy: ClassVar[bool] = False
    mcp_bridge: ClassVar[bool] = False
    workspace_mode: ClassVar[PeerWorkspace | str] = PeerWorkspace.cwd
    surfaces: ClassVar[tuple[str, ...]] = ()
    profile: ClassVar[str] = "generic"
    client_capabilities: ClassVar[dict[str, Any]] = {}
    #: Whether ``subagent`` is the id because no class wrote one.
    __derived_subagent__: ClassVar[bool] = False

    @classmethod
    def _complete_identity(cls) -> None:
        own = vars(cls)
        if own.get("protocol"):
            _word(cls, "protocol", PeerProtocol)
        _word(cls, "workspace_mode", PeerWorkspace)
        # A written id is a peer; without one it is a base for peers, or settings for one.
        is_peer, named_here, has_role = "id" in own, "name" in own, "role" in own
        # A script specializing a concrete peer changes settings, not the peer it selects.
        parent = cls.__base__
        scripts = defined_by_script(cls)
        if parent is not None and issubclass(parent, Agent) and getattr(parent, "protocol", None):
            selects = not parent.__derived_id__
            if defined_by_script(parent):  # another address or program is another peer
                selects = "card" not in own and "command" not in own
            if "id" not in vars(cls) and selects:
                cls.id = parent.id
            elif "id" in vars(cls) and "plugins" not in vars(cls) and not scripts:
                cls.plugins = [cls.id]
        super()._complete_identity()
        if "subagent" in own:
            cls.__derived_subagent__ = False
        elif scripts and (cls.__derived_subagent__ or not cls.subagent):
            cls.subagent, cls.__derived_subagent__ = str(cls.id), True
        if is_peer and not named_here:
            cls.name = cls.title or cls.__name__
        if is_peer and not has_role:
            cls.role = _first_sentence(cls.description or cls.__doc__ or "")

    @classmethod
    def declaration(cls) -> dict[str, Any]:
        """Return the plain record kept by the trusted plugin loader."""

        if cls.__derived_id__ or not valid_plugin_id(cls.id):
            raise AgentDefinitionError(f"{cls.__name__} needs an explicit peer id")
        if cls.subagent and (cls.subagent == "self" or not valid_plugin_id(cls.subagent)):
            raise AgentDefinitionError(f"{cls.__name__} has an invalid subagent alias")
        for key in _OPERATORS:
            if getattr(cls, key, None):
                raise AgentDefinitionError(f"{cls.__name__}.{key} belongs to the operator")
        record = cls._declared()
        if issubclass(cls, AcpExternalAgent) and cls.protocol == PeerProtocol.acp:
            if not cls.command.strip() and not cls.launcher.get("module"):
                raise AgentDefinitionError(f"{cls.__name__} needs command or launcher.module")
            if cls.command:
                record.update(command=cls.command, args=list(cls.args))
            if cls.launcher:
                record["launcher"] = dict(cls.launcher)
            if cls.env:
                record["env"] = list(cls.env)
        elif issubclass(cls, A2aExternalAgent) and cls.protocol == PeerProtocol.a2a:
            record["skills"] = list(cls.required_skills)
        else:
            raise AgentDefinitionError("Use AcpExternalAgent or A2aExternalAgent")
        return record

    @classmethod
    def script_declaration(cls) -> dict[str, Any]:
        """The record of a script's own peer, sent with the agent that uses it.

        It says that a token is needed and never holds one: the value goes with each
        session (:mod:`clio.run_inputs`).

        Raises:
            AgentDefinitionError: The class is no script's own peer, or sets what one cannot
                have.
        """

        name = cls.__name__
        if not defined_by_script(cls) or not valid_plugin_id(str(cls.id)):
            raise AgentDefinitionError(f"{name} is not a peer that a script defines")
        if cls.subagent == "self" or not valid_plugin_id(cls.subagent):
            raise AgentDefinitionError(
                f"{name}.subagent is {cls.subagent!r}; use lowercase letters, digits and hyphens"
            )
        for attribute in ("task_type", "report_type"):
            if getattr(cls, attribute) is not None:
                raise AgentDefinitionError(
                    f"{name} sets {attribute}, which needs a plugin's launcher. CLIO sends this "
                    "peer text and reads text back: leave it out, and read result.text"
                )
        record = {**cls._declared(), "title": cls.title or cls.name}
        if issubclass(cls, A2aExternalAgent):
            return {
                **record,
                "card": cls.card.strip(),
                "auth": cls.auth is not None,
                "skills": list(cls.required_skills),
            }
        assert issubclass(cls, AcpExternalAgent)
        named = {"env": list(cls.env)} if cls.env else {}
        return {**record, "command": cls.command.strip(), "args": list(cls.args), **named}

    @classmethod
    def _declared(cls) -> dict[str, Any]:
        """What the record of any peer has."""

        description = cls.description or (cls.__doc__ or "").strip()
        record: dict[str, Any] = {
            "id": cls.id,
            "protocol": str(cls.protocol),
            "title": cls.title or cls.id,
            "description": description,
            "profile": cls.profile,
            "model_proxy": cls.model_proxy,
            "mcp_bridge": cls.mcp_bridge,
            "workspace_mode": str(cls.workspace_mode),
            "surfaces": list(cls.surfaces),
            "client_capabilities": dict(cls.client_capabilities),
        }
        if cls.subagent:
            record["subagent"] = {"id": cls.subagent, "description": description}
        return record

    @classmethod
    def task_input(cls, value: Any, *, approval: str = "") -> tuple[str, dict[str, Any] | None]:
        """Separate the display text from a structured assignment, before journaling.

        ``approval`` is what the conversation asks about, where it is known: a task that
        would allow more than that is refused.
        """

        if isinstance(value, str):
            return value, None
        if cls.task_type is None:
            raise TypeError(f"{cls.__name__} takes a text prompt")
        adapter = TypeAdapter(cls.task_type)
        task = adapter.validate_python(value)
        if approval and isinstance(task, CodeTask):
            task.check_approval(approval)
        payload = adapter.dump_python(task, mode="json", exclude_none=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("task"), str):
            raise ValueError(f"{cls.__name__} needs a structured assignment with a text task")
        return payload["task"], payload


def _texts(cls: type, attribute: str) -> None:
    """Refuse a list of texts that is one text, or holds something else."""

    value = getattr(cls, attribute)
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise AgentDefinitionError(
            f"{cls.__name__}.{attribute} takes a tuple of text, such as ('one',); got {value!r}"
        )


def _not_taken(cls: type, attributes: Mapping[str, str]) -> None:
    """Refuse what a script might write that the class would otherwise ignore."""

    for attribute, instead in attributes.items():
        if getattr(cls, attribute, None):
            raise AgentDefinitionError(f"{cls.__name__}.{attribute} is not used: {instead}")


class AcpExternalAgent(ExternalAgent):
    """A peer that is a program on CLIO's machine, spoken to over ACP.

    A script's own names the program. CLIO starts it on the machine CLIO runs on, inside the
    write fence::

        class Notebook(AcpExternalAgent):
            '''Publishes a notebook from the workspace.'''

            command = "notebook-agent"
            args = ("acp",)
            workspace_mode = PeerWorkspace.cwd
    """

    protocol = PeerProtocol.acp
    #: The program: its name on CLIO's ``PATH``, or its path there.
    command: ClassVar[str] = ""
    args: ClassVar[tuple[str, ...]] = ()
    #: The names of the variables it is given beside the basic ones (``PATH``, the account's
    #: folders, language, temp, proxy), such as ``("NOTEBOOK_KEY",)``. It inherits no other.
    #: A script's come from the script's environment; a plugin's are secrets the person gives.
    env: ClassVar[tuple[str, ...]] = ()
    launcher: ClassVar[dict[str, str]] = {}

    @classmethod
    def _check_definition(cls) -> None:
        super()._check_definition()
        _texts(cls, "args")
        _texts(cls, "env")
        if unusable := [name for name in cls.env if not _VARIABLE.fullmatch(name)]:
            raise AgentDefinitionError(
                f"{cls.__name__}.env takes names of variables, such as ('NOTEBOOK_KEY',); "
                f"got {unusable[0]!r}"
            )
        if defined_by_script(cls):
            _not_taken(
                cls,
                {
                    "card": "it is an A2A peer's. Build on A2aExternalAgent for an agent at an "
                    "address",
                    "auth": "a program signs in by itself",
                },
            )


class A2aExternalAgent(ExternalAgent):
    """A peer at an address, spoken to over A2A.

    A script's own says where its agent card is, and the token it takes, if any::

        class Weather(A2aExternalAgent):
            '''Gives the forecast for a city.'''

            card = "https://weather.example.org/.well-known/agent-card.json"
            auth = Secret.env("WEATHER_TOKEN")
            required_skills = ("forecast",)

    Without a docstring, an agent that may delegate to it is told what the card says it does,
    with its skills.

    Without ``card``, the class selects a peer that a plugin declares or a person added,
    whose address is set on the server.
    """

    protocol = PeerProtocol.a2a
    #: The address of its agent card, or of the server that has one at the usual place.
    card: ClassVar[str] = ""
    #: The bearer token it takes. It goes with each session, never with the definition.
    auth: ClassVar[Secret | None] = None
    #: The ids of skills its agent card must list.
    required_skills: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def _check_definition(cls) -> None:
        super()._check_definition()
        name = cls.__name__
        _texts(cls, "required_skills")
        if cls.auth is not None and not isinstance(cls.auth, Secret):
            raise AgentDefinitionError(
                f"{name}.auth takes a Secret, such as Secret.env('WEATHER_TOKEN')"
            )
        written = "card" in vars(cls) and cls.__module__ != __name__
        if (written or cls.card) and (
            problem := card_problem(cls.card, with_token=cls.auth is not None)
        ):
            raise AgentDefinitionError(f"{name}.card {problem}")
        if defined_by_script(cls):
            _not_taken(
                cls,
                {
                    "url": "write the address as card",
                    "token": "write it as auth = Secret.env(...)",
                    "headers": "a token goes in auth = Secret.env(...)",
                    "env": "it does not run on CLIO's machine",
                    "command": "it is an ACP peer's. Build on AcpExternalAgent for a program",
                },
            )
        elif cls.card or cls.auth is not None:
            where = "plugins" if cls.card else "no card"
            raise AgentDefinitionError(
                f"{name} has {where}, so its peer is one the server knows, and its address and "
                "token are set there. For an agent of your own, write card and leave plugins out"
            )
        for attribute in ("task_type", "report_type"):
            if getattr(cls, attribute) is not None:
                raise AgentDefinitionError(
                    f"{cls.__name__} sets {attribute}, which an A2A peer cannot have: CLIO sends "
                    "it text and reads text back. Leave it out, and read result.text"
                )
