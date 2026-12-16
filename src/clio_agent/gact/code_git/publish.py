"""Commit, push, and pull-request controls for a Code thread worktree."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from clio_agent.gact.code_git.diff import (
    _current_branch,
    _git_checked,
    _has_head_commit,
    _nonempty_lines,
    _validate_relative_path,
)
from clio_agent.gact.code_git.object_store import absorb_thread_objects
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    _decode,
    _run_git,
    _validate_branch_name,
    require_git_identity,
    resolve_repo_root,
)

_SCP_REMOTE_RE = re.compile(r"^(?:[^@/]+@)?([^:/]{2,}):(?!//)")


_PUBLISH_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class CommitResult:
    """Outcome of committing staged changes inside a worktree."""

    worktree_path: Path
    commit_sha: str
    branch: str
    message: str
    files_changed: list[str]


@dataclass(frozen=True)
class PushResult:
    """Outcome of pushing a worktree branch to a remote."""

    worktree_path: Path
    remote: str
    branch: str
    output: str


@dataclass(frozen=True)
class PullRequestResult:
    """Outcome of creating a pull request via the ``gh`` CLI."""

    worktree_path: Path
    url: str
    title: str
    base: str | None
    draft: bool


def commit_worktree(
    worktree_path: Path,
    *,
    message: str,
    paths: Sequence[str] | None = None,
    stage_all: bool = True,
) -> CommitResult:
    """Stage and commit changes inside ``worktree_path``."""
    wt_root = resolve_repo_root(worktree_path)
    absorb_thread_objects(wt_root)
    if not message or not message.strip():
        raise CodeGitError(
            "empty_commit_message",
            "Commit message must be non-empty",
            {"worktree_path": str(wt_root)},
        )
    require_git_identity(wt_root)

    if paths is not None:
        validated = [_validate_relative_path(wt_root, raw) for raw in paths]
        if validated:
            _git_checked(
                wt_root,
                ["add", "--", *validated],
                "stage_failed",
                "Failed to stage specified paths",
            )
    elif stage_all:
        _git_checked(
            wt_root, ["add", "-A"], "stage_failed", "Failed to stage changes with git add -A"
        )

    out_cached, _ = _git_checked(
        wt_root,
        ["diff", "--cached", "--name-only"],
        "git_diff_failed",
        "Failed to inspect staged files",
    )
    staged_files = _nonempty_lines(out_cached)
    if not staged_files:
        raise CodeGitError(
            "nothing_to_commit", "No staged changes to commit", {"worktree_path": str(wt_root)}
        )

    rc, out, err = _run_git(wt_root, ["commit", "-m", message])
    if rc != 0:
        # Usually a hook refusing the commit: its own words are what the person acts on.
        said = _decode(err) or _decode(out)
        raise CodeGitError(
            "commit_failed",
            f"git refused the commit: {said}" if said else "git refused the commit",
            {"cwd": str(wt_root), "stderr": _decode(err), "stdout": _decode(out)},
        )
    _, commit_sha = _has_head_commit(wt_root)
    return CommitResult(wt_root, commit_sha, _current_branch(wt_root), message, staged_files)


def push_branch(
    worktree_path: Path,
    *,
    remote: str = "origin",
    branch: str | None = None,
    set_upstream: bool = True,
) -> PushResult:
    """Push a worktree branch to ``remote`` (never force-pushing)."""
    wt_root = resolve_repo_root(worktree_path)
    if not remote or remote.startswith("-"):
        raise CodeGitError(
            "invalid_remote", f"Invalid git remote name: {remote!r}", {"remote": remote}
        )
    rc_rem, out_rem, _ = _run_git(wt_root, ["remote"])
    remotes = set(_nonempty_lines(out_rem))
    if rc_rem != 0 or remote not in remotes:
        raise CodeGitError(
            "unknown_remote",
            f"Git remote {remote!r} is not configured",
            {"remote": remote, "available_remotes": sorted(remotes)},
        )

    target_branch = branch if branch is not None else _current_branch(wt_root)
    if not target_branch:
        raise CodeGitError(
            "detached_head",
            "Cannot push from a detached HEAD without a branch",
            {"worktree_path": str(wt_root)},
        )
    _validate_branch_name(wt_root, target_branch)

    push_args = (
        ["push", "-u", remote, target_branch] if set_upstream else ["push", remote, target_branch]
    )
    out_push, err_push = _git_checked(
        wt_root,
        push_args,
        "push_failed",
        f"Failed to push {target_branch!r} to {remote!r}",
        timeout_s=_PUBLISH_TIMEOUT_S,
    )
    combined = "\n".join(part for part in (_decode(out_push), _decode(err_push)) if part)
    return PushResult(wt_root, remote, target_branch, combined)


def _remote_host(url: str) -> str:
    """The network host of a git remote URL, empty for a local path or ``file://`` remote."""
    parsed = urlsplit(url)
    if parsed.scheme in {"https", "http", "ssh", "git"}:
        return parsed.hostname or ""
    scp = _SCP_REMOTE_RE.match(url) if not parsed.scheme else None
    return scp.group(1) if scp else ""


def _run_gh(gh_bin: str, args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [gh_bin, *args],
            cwd=cwd,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_PUBLISH_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"gh {args[0]} timed out after {exc.timeout:g}s"
        raise CodeGitError("gh_timeout", msg, {"worktree_path": str(cwd)}) from exc


def _gh_unavailable(cause: str, message: str, **details: str) -> CodeGitError:
    return CodeGitError("gh_unavailable", message, {"cause": cause, **details})


def create_pull_request(
    worktree_path: Path,
    *,
    title: str,
    body: str = "",
    base: str | None = None,
    draft: bool = False,
    remote: str = "origin",
) -> PullRequestResult:
    """Open a pull request for the worktree's branch with the GitHub CLI (``gh``).

    Raises ``gh_unavailable`` with a ``cause`` of ``not_installed``, ``remote_not_hosted``
    (the remote is a local path) or ``not_authenticated`` before anything is created.
    """
    wt_root = resolve_repo_root(worktree_path)
    if not title or not title.strip():
        raise CodeGitError(
            "empty_pr_title",
            "Pull request title must be non-empty",
            {"worktree_path": str(wt_root)},
        )
    branch = _current_branch(wt_root)
    if not branch:
        raise CodeGitError(
            "detached_head",
            "Cannot open a pull request from a detached HEAD",
            {"path": str(wt_root)},
        )
    gh_bin = shutil.which("gh")
    if gh_bin is None:
        raise _gh_unavailable("not_installed", "The GitHub CLI (gh) is not installed")
    rc_url, out_url, _ = _run_git(wt_root, ["remote", "get-url", remote])
    remote_url = _decode(out_url) if rc_url == 0 else ""
    if not remote_url:
        raise CodeGitError(
            "unknown_remote", f"Git remote {remote!r} is not configured", {"remote": remote}
        )
    host = _remote_host(remote_url)
    if not host:
        raise _gh_unavailable(
            "remote_not_hosted",
            f"Remote {remote!r} is a local repository, not a hosted one",
            remote=remote,
            remote_url=remote_url,
        )
    auth = _run_gh(gh_bin, ["auth", "status", "--hostname", host], wt_root)
    if auth.returncode != 0:
        raise _gh_unavailable(
            "not_authenticated",
            f"The GitHub CLI is not signed in to {host}",
            host=host,
            stderr=_decode(auth.stderr),
        )

    args = ["pr", "create", "--title", title, "--body", body, "--head", branch]
    if base is not None:
        args.extend(["--base", base])
    if draft:
        args.append("--draft")
    proc = _run_gh(gh_bin, args, wt_root)
    if proc.returncode != 0:
        raise CodeGitError(
            "pr_create_failed",
            "gh pr create failed",
            {"returncode": proc.returncode, "stderr": _decode(proc.stderr)},
        )
    lines = _nonempty_lines(proc.stdout)
    url = next((line for line in reversed(lines) if line.startswith(("https://", "http://"))), "")
    return PullRequestResult(wt_root, url or (lines[-1] if lines else ""), title, base, draft)
