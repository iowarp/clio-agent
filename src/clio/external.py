"""Runnable peer declarations. Only a trusted server plugin supplies the transport."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from clio.agent import Agent, AgentDefinitionError
from clio.versions import valid_plugin_id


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
    """An isolated coding assignment. Paths and permissions stay under the caller's authority."""

    model_config = ConfigDict(extra="forbid", strict=True)

    task: str = Field(min_length=1)
    title: str = ""
    repo_path: str = ""
    branch_name: str = ""
    base_ref: str | None = None
    create_worktree: Literal[True] = True
    approval_mode: Literal["ask", "auto-edits", "bypass"] | None = None
    instructions: str = ""
    files: list[str] = Field(default_factory=list)
    context: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)


class CodeFile(BaseModel):
    """A file as observed in the peer's checkout."""

    path: str
    status: str
    additions: int
    deletions: int


class CodeCommand(BaseModel):
    """An observed command. A missing exit status is not success."""

    command: str
    status: str
    exit_code: int | None
    output: str


class CodeCommit(BaseModel):
    """A commit since the coding assignment's base."""

    sha: str
    subject: str


class CodeReport(BaseModel):
    """The launcher's observed report, not a model's reconstruction of the reply."""

    model_config = ConfigDict(extra="allow")

    status: str
    session_id: str
    link: str
    reply: str
    title: str
    message: str
    approval_mode: str
    requests: list[str]
    repo_root: str
    worktree_path: str
    branch: str
    base_branch: str
    base_commit: str
    head_commit: str
    files: list[CodeFile]
    files_total: int
    additions: int
    deletions: int
    diff: str
    diff_truncated: bool
    changes_unavailable: str
    commits: list[CodeCommit]
    commands: list[CodeCommand]
    acceptance: list[str]


class ExternalAgent(Agent):
    """A plugin-owned peer, runnable with the same settings and sessions as an Agent.

    Declare one concrete subclass in ``ai.iowarp.clio/peers``. ``subagent`` is its
    optional alias for delegation. Scripts select a peer, never send a launcher,
    endpoint or credential to install on the server.
    """

    without = [plugin for plugin in Agent.plugins if plugin != "core"]
    protocol: ClassVar[str] = ""
    title: ClassVar[str] = ""
    subagent: ClassVar[str] = ""
    task_type: ClassVar[type[Any] | None] = None
    report_type: ClassVar[type[Any] | None] = None
    model_proxy: ClassVar[bool] = False
    mcp_bridge: ClassVar[bool] = False
    workspace_mode: ClassVar[str] = "cwd"
    surfaces: ClassVar[tuple[str, ...]] = ()
    profile: ClassVar[str] = "generic"
    client_capabilities: ClassVar[dict[str, Any]] = {}

    @classmethod
    def _complete_identity(cls) -> None:
        # A script specializing a concrete peer changes settings, not the peer it selects.
        parent = cls.__base__
        if parent is not None and issubclass(parent, Agent) and getattr(parent, "protocol", None):
            if "id" not in vars(cls) and not parent.__derived_id__:
                cls.id = parent.id
            elif "id" in vars(cls) and "plugins" not in vars(cls):
                cls.plugins = [cls.id]
        super()._complete_identity()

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
            "protocol": cls.protocol,
            "title": cls.title or cls.id,
            "description": description,
            "profile": cls.profile,
            "model_proxy": cls.model_proxy,
            "mcp_bridge": cls.mcp_bridge,
            "workspace_mode": cls.workspace_mode,
            "surfaces": list(cls.surfaces),
            "client_capabilities": dict(cls.client_capabilities),
        }
        if cls.subagent:
            record["subagent"] = {"id": cls.subagent, "description": description}
        if issubclass(cls, AcpExternalAgent) and cls.protocol == "acp":
            if not cls.command.strip() and not cls.launcher.get("module"):
                raise AgentDefinitionError(f"{cls.__name__} needs command or launcher.module")
            if cls.command:
                record.update(command=cls.command, args=list(cls.args))
            if cls.launcher:
                record["launcher"] = dict(cls.launcher)
        elif issubclass(cls, A2aExternalAgent) and cls.protocol == "a2a":
            record["skills"] = list(cls.required_skills)
        else:
            raise AgentDefinitionError("Use AcpExternalAgent or A2aExternalAgent")
        return record

    @classmethod
    def task_input(cls, value: Any) -> tuple[str, dict[str, Any] | None]:
        """Separate the display text from a structured assignment, before journaling."""

        if isinstance(value, str):
            return value, None
        if cls.task_type is None:
            raise TypeError(f"{cls.__name__} takes a text prompt")
        adapter = TypeAdapter(cls.task_type)
        payload = adapter.dump_python(
            adapter.validate_python(value), mode="json", exclude_none=True
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("task"), str):
            raise ValueError(f"{cls.__name__} needs a structured assignment with a text task")
        return payload["task"], payload


class AcpExternalAgent(ExternalAgent):
    """A trusted local ACP command or launcher."""

    protocol = "acp"
    command: ClassVar[str] = ""
    args: ClassVar[tuple[str, ...]] = ()
    launcher: ClassVar[dict[str, str]] = {}


class A2aExternalAgent(ExternalAgent):
    """A remote A2A peer whose address and credentials the server operator binds by id."""

    protocol = "a2a"
    required_skills: ClassVar[tuple[str, ...]] = ()
