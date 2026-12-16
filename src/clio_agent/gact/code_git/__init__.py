"""Git-native worktree, diff, revert, landing, commit, push, and PR helpers."""

from __future__ import annotations

from clio_agent.gact.code_git.diff import (
    ChangedFile,
    WorktreeDiff,
    WorktreeStatus,
    revert_files,
    thread_base,
    worktree_diff,
    worktree_status,
)
from clio_agent.gact.code_git.landing import (
    CommitSummary,
    LandResult,
    UnlandedWork,
    land_branch,
    unlanded_work,
)
from clio_agent.gact.code_git.object_store import (
    CommitFence,
    absorb_thread_objects,
    commit_fence,
)
from clio_agent.gact.code_git.publish import (
    CommitResult,
    PullRequestResult,
    PushResult,
    commit_worktree,
    create_pull_request,
    push_branch,
)
from clio_agent.gact.code_git.threads import (
    ThreadRetirement,
    bind_folder,
    bind_repository,
    bind_workspace_folder,
    retire_thread,
)
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    RepoInspection,
    WorktreeInfo,
    WorktreeRecord,
    create_worktree,
    inspect_repo,
    new_thread_branch,
    remove_worktree,
    resolve_repo_root,
)

__all__ = [
    "ChangedFile",
    "CodeGitError",
    "CommitResult",
    "CommitSummary",
    "LandResult",
    "PullRequestResult",
    "PushResult",
    "RepoInspection",
    "ThreadRetirement",
    "UnlandedWork",
    "WorktreeDiff",
    "WorktreeInfo",
    "WorktreeRecord",
    "CommitFence",
    "absorb_thread_objects",
    "commit_fence",
    "new_thread_branch",
    "WorktreeStatus",
    "bind_folder",
    "bind_repository",
    "bind_workspace_folder",
    "commit_worktree",
    "create_pull_request",
    "create_worktree",
    "inspect_repo",
    "land_branch",
    "push_branch",
    "remove_worktree",
    "resolve_repo_root",
    "retire_thread",
    "revert_files",
    "thread_base",
    "unlanded_work",
    "worktree_diff",
    "worktree_status",
]
