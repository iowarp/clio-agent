"""The typed contract across the Agent and Code boundary."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

CodePosture = Literal["ask", "auto-edits", "bypass"]
CODE_POSTURES: tuple[CodePosture, ...] = ("ask", "auto-edits", "bypass")
_RANK = {"ask": 0, "ai-review": 0, "auto-edits": 1, "spotter-ai": 1, "bypass": 2}
_TITLE_CHARS = 60


def capped_posture(requested: str | None, parent: str) -> CodePosture:
    ceiling = _RANK.get(parent, 0)
    return CODE_POSTURES[min(_RANK.get(requested or parent, ceiling), ceiling)]


class CodeTask(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    task: str = Field(default="", validation_alias=AliasChoices("task", "prompt"))
    title: str = ""
    repo_path: str = ""
    branch_name: str = ""
    base_ref: str | None = None
    create_worktree: bool = True
    acceptance: list[str] = Field(default_factory=list)
    context: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    approval_mode: CodePosture | None = None

    def thread_title(self, fallback: str) -> str:
        if self.title.strip():
            return self.title.strip()
        first = next((line.strip() for line in self.task.splitlines() if line.strip()), "")
        return (
            (first[: _TITLE_CHARS - 3].rstrip() + "...")
            if len(first) > _TITLE_CHARS
            else (first or fallback)
        )

    def brief(self, source: Any) -> dict[str, Any]:
        return {
            "source_session_id": str(getattr(source, "id", "") or ""),
            "source_title": str(getattr(source, "title", "") or ""),
            "objective": self.task,
            **{
                k: [t for t in (str(x).strip() for x in getattr(self, k)) if t]
                for k in ("acceptance", "context", "files", "constraints")
            },
        }


class CodeFile(BaseModel):
    path: str
    status: str
    additions: int = 0
    deletions: int = 0


class CodeCommit(BaseModel):
    sha: str
    subject: str = ""


class CodeCommand(BaseModel):
    command: str
    status: str = ""
    exit_code: int | None = None
    output: str = ""


class CodeReport(BaseModel):
    """What a Code thread brings back: reply, posture, worktree changes, commits, commands."""

    status: Literal["completed", "failed", "cancelled"] = "completed"
    reply: str = ""
    session_id: str
    link: str = ""
    title: str = ""
    approval_mode: str = ""
    repo_root: str = ""
    worktree_path: str = ""
    branch: str = ""
    base_branch: str = ""
    base_commit: str = ""
    head_commit: str = ""
    files: list[CodeFile] = Field(default_factory=list)
    files_total: int = 0
    additions: int = 0
    deletions: int = 0
    commits: list[CodeCommit] = Field(default_factory=list)
    commands: list[CodeCommand] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    requests: list[str] = Field(default_factory=list)
    diff: str = ""
    diff_truncated: bool = False
    changes_unavailable: str = ""
