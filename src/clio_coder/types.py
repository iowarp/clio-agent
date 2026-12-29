"""Core types for the standalone ``clio_coder`` package.

``clio_coder`` owns the coding agent (fx launcher, packaging, WSL2 bridge,
worktree/diff/landing git ops, and task brief/report models). Only the connected
Windows guest integration requires the ``clio_agent`` runtime.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

#: This package's version, as in its ``pyproject.toml``. CLIO starts no older coder.
VERSION = "0.2.0"

TerminalStatus = Literal["completed", "failed", "cancelled", "unavailable", "refused"]


class CoderError(RuntimeError):
    """Structured error raised by ``clio_coder`` with a machine-readable reason."""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        fix: str = "",
        details: dict[str, Any] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.fix = fix
        merged = dict(details or {})
        merged.update(extra)
        self.details = merged

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "reason": self.reason,
            "message": str(self),
            "details": dict(self.details),
        }
        if self.fix:
            out["fix"] = self.fix
        return out


@dataclass(frozen=True)
class CodingTask:
    """Structured brief passed to clio-coder for a delegated or direct task."""

    goal: str
    repo_root: str
    worktree_path: str = ""
    branch: str = ""
    base_branch: str = ""
    constraints: tuple[str, ...] = ()
    verification: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommandEvidence:
    command: str
    exit_code: int
    summary: str = ""


@dataclass(frozen=True)
class CodingReport:
    """Truthful terminal report for a coding task.

    ``status`` is required with no default — callers must pass the real terminal
    outcome so a failed, cancelled, or unavailable run can never default to
    ``"completed"``.
    """

    status: TerminalStatus
    summary: str
    session_id: str = ""
    worktree_path: str = ""
    branch: str = ""
    base_branch: str = ""
    files: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    commands: tuple[CommandEvidence, ...] = ()
    truncated: bool = False
    error_reason: str = ""
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "session_id": self.session_id,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "base_branch": self.base_branch,
            "files": list(self.files),
            "commits": list(self.commits),
            "commands": [
                {"command": c.command, "exit_code": c.exit_code, "summary": c.summary}
                for c in self.commands
            ],
            "truncated": self.truncated,
            **({"error_reason": self.error_reason} if self.error_reason else {}),
            **({"error_message": self.error_message} if self.error_message else {}),
        }


@dataclass(frozen=True)
class ChangedFile:
    path: str
    status: str
    staged: bool
    unstaged: bool
    untracked: bool
    insertions: int
    deletions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "status": self.status,
            "staged": self.staged,
            "unstaged": self.unstaged,
            "untracked": self.untracked,
            "insertions": self.insertions,
            "deletions": self.deletions,
        }


@dataclass(frozen=True)
class RemoteRecord:
    name: str
    url: str
    host: str = ""
    hosted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            "host": self.host,
            "hosted": self.hosted,
        }


@dataclass(frozen=True)
class CommitRecord:
    sha: str
    short_sha: str
    subject: str
    author: str = ""
    authored_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha": self.sha,
            "short_sha": self.short_sha,
            "subject": self.subject,
            "author": self.author,
            "authored_at": self.authored_at,
        }


@dataclass(frozen=True)
class CommitResult:
    worktree_path: Path
    commit_sha: str
    branch: str
    message: str
    summary: str
    files_changed: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree_path),
            "commit_sha": self.commit_sha,
            "branch": self.branch,
            "message": self.message,
            "summary": self.summary,
            "files_changed": list(self.files_changed),
        }


@dataclass(frozen=True)
class PushResult:
    worktree_path: Path
    remote: str
    branch: str
    pushed: bool
    output: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree_path),
            "remote": self.remote,
            "branch": self.branch,
            "pushed": self.pushed,
            "output": self.output,
        }


@dataclass(frozen=True)
class PullRequestResult:
    worktree_path: Path
    url: str
    number: int | None
    title: str
    base: str
    draft: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree_path),
            "url": self.url,
            "number": self.number,
            "title": self.title,
            "base": self.base,
            "draft": self.draft,
        }


@dataclass(frozen=True)
class WorktreeRecord:
    path: Path
    head: str
    branch: str
    bare: bool
    detached: bool


@dataclass(frozen=True)
class RepoInspection:
    repo_root: Path
    head_commit: str
    branch: str
    dirty: bool
    branches: list[str]
    worktrees: list[WorktreeRecord]
    is_git_repo: bool = True
    path: Path | None = None
    detached: bool = False
    remotes: list[RemoteRecord] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_git_repo": self.is_git_repo,
            "path": str(self.path if self.path is not None else self.repo_root),
            "repo_root": str(self.repo_root) if self.is_git_repo else "",
            "head_commit": self.head_commit,
            "branch": self.branch,
            "detached": self.detached,
            "dirty": self.dirty,
            "branches": list(self.branches),
            "remotes": [r.to_dict() for r in self.remotes],
            "worktrees": [
                {
                    "path": str(w.path),
                    "head": w.head,
                    "branch": w.branch,
                    "bare": w.bare,
                    "detached": w.detached,
                }
                for w in self.worktrees
            ],
            "reason": self.reason,
        }


@dataclass(frozen=True)
class WorktreeInfo:
    repo_root: Path
    worktree_path: Path
    branch: str
    base_commit: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo_root": str(self.repo_root),
            "worktree_path": str(self.worktree_path),
            "branch": self.branch,
            "base_commit": self.base_commit,
        }


@dataclass(frozen=True)
class WorktreeStatus:
    worktree_path: Path
    head_commit: str
    branch: str
    base_commit: str | None
    dirty: bool
    files: list[ChangedFile]
    is_git_repo: bool = True
    repo_root: Path | None = None
    base_branch: str = ""
    detached: bool = False
    staged_count: int = 0
    unstaged_count: int = 0
    untracked_count: int = 0
    ahead: int = 0
    behind: int = 0
    remotes: list[RemoteRecord] = field(default_factory=list)
    commits: list[CommitRecord] = field(default_factory=list)
    commits_truncated: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_git_repo": self.is_git_repo,
            "reason": self.reason,
            "worktree_path": str(self.worktree_path),
            "repo_root": str(self.repo_root) if self.repo_root is not None else "",
            "head_commit": self.head_commit,
            "branch": self.branch,
            "detached": self.detached,
            "base_commit": self.base_commit,
            "base_branch": self.base_branch,
            "dirty": self.dirty,
            "staged_count": self.staged_count,
            "unstaged_count": self.unstaged_count,
            "untracked_count": self.untracked_count,
            "ahead": self.ahead,
            "behind": self.behind,
            "remotes": [r.to_dict() for r in self.remotes],
            "files": [f.to_dict() for f in self.files],
            "commits": [c.to_dict() for c in self.commits],
            "commits_truncated": self.commits_truncated,
        }


@dataclass(frozen=True)
class WorktreeDiff:
    worktree_path: Path
    base_ref: str
    diff_text: str
    truncated: bool
    total_bytes: int
    files: list[ChangedFile]

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree_path),
            "base_ref": self.base_ref,
            "diff_text": self.diff_text,
            "truncated": self.truncated,
            "total_bytes": self.total_bytes,
            "files": [f.to_dict() for f in self.files],
        }


@dataclass(frozen=True)
class CommitSummary:
    sha: str
    subject: str


LandStrategy = Literal["squash", "auto", "ff_only"]
LandOutcome = Literal[
    "squashed", "fast_forward", "merged", "up_to_date", "conflicts", "not_fast_forward"
]


@dataclass(frozen=True)
class LandResult:
    worktree_path: Path
    branch: str
    base_branch: str
    outcome: LandOutcome
    landed: bool
    base_before: str
    base_after: str
    commits: list[CommitSummary]
    conflicts: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    updated_checkout: str = ""
    thread_head: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": str(self.worktree_path),
            "branch": self.branch,
            "base_branch": self.base_branch,
            "outcome": self.outcome,
            "landed": self.landed,
            "base_before": self.base_before,
            "base_after": self.base_after,
            "commits": [{"sha": c.sha, "subject": c.subject} for c in self.commits],
            "conflicts": list(self.conflicts),
            "messages": list(self.messages),
            "updated_checkout": self.updated_checkout,
            "thread_head": self.thread_head,
        }
