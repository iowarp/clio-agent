"""Runnable peer declarations. Only a trusted server plugin supplies the transport."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
)

from clio.agent import Agent, AgentDefinitionError, _first_sentence
from clio.settings import Approval
from clio.versions import valid_plugin_id
from clio_agent.client.names import ChangeKind, ServerWord, Status, named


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


class ExternalAgent(Agent):
    """A plugin-owned peer, run and continued like an Agent.

    A peer takes fewer settings than an agent: :mod:`clio.peer_settings` refuses the ones it
    cannot honour before a session is made.

    Declare one concrete subclass in ``ai.iowarp.clio/peers``. ``subagent`` is its
    optional alias for delegation. Scripts select a peer, never send a launcher,
    endpoint or credential to install on the server.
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
        if parent is not None and issubclass(parent, Agent) and getattr(parent, "protocol", None):
            if "id" not in vars(cls) and not parent.__derived_id__:
                cls.id = parent.id
            elif "id" in vars(cls) and "plugins" not in vars(cls):
                cls.plugins = [cls.id]
        super()._complete_identity()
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
        for key in ("url", "card", "headers", "auth", "token", "env"):
            if hasattr(cls, key):
                raise AgentDefinitionError(f"{cls.__name__}.{key} belongs to the operator")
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
        if issubclass(cls, AcpExternalAgent) and cls.protocol == PeerProtocol.acp:
            if not cls.command.strip() and not cls.launcher.get("module"):
                raise AgentDefinitionError(f"{cls.__name__} needs command or launcher.module")
            if cls.command:
                record.update(command=cls.command, args=list(cls.args))
            if cls.launcher:
                record["launcher"] = dict(cls.launcher)
        elif issubclass(cls, A2aExternalAgent) and cls.protocol == PeerProtocol.a2a:
            record["skills"] = list(cls.required_skills)
        else:
            raise AgentDefinitionError("Use AcpExternalAgent or A2aExternalAgent")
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


class AcpExternalAgent(ExternalAgent):
    """A trusted local ACP command or launcher."""

    protocol = PeerProtocol.acp
    command: ClassVar[str] = ""
    args: ClassVar[tuple[str, ...]] = ()
    launcher: ClassVar[dict[str, str]] = {}


class A2aExternalAgent(ExternalAgent):
    """A remote A2A peer whose address and credentials the server operator binds by id."""

    protocol = PeerProtocol.a2a
    required_skills: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def _check_definition(cls) -> None:
        super()._check_definition()
        for attribute in ("task_type", "report_type"):
            if getattr(cls, attribute) is not None:
                raise AgentDefinitionError(
                    f"{cls.__name__} sets {attribute}, which an A2A peer cannot have: CLIO sends "
                    "it text and reads text back. Leave it out, and read result.text"
                )
