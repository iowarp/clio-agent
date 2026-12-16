"""Git-native repository inspection and worktree lifecycle helpers."""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio_agent.runtime.git_executable import GitUnavailableError, git_timeout_s, resolve_git

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


class CodeGitError(RuntimeError):
    """Typed error raised by code_git operations with a structured reason."""

    def __init__(
        self,
        reason: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details: dict[str, Any] = dict(details) if details is not None else {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class WorktreeRecord:
    """One entry from ``git worktree list --porcelain``."""

    path: Path
    head: str
    branch: str
    bare: bool
    detached: bool


@dataclass(frozen=True)
class RepoInspection:
    """Snapshot of a git repository's HEAD, dirty state, branches, and worktrees."""

    repo_root: Path
    head_commit: str
    branch: str
    dirty: bool
    branches: list[str]
    worktrees: list[WorktreeRecord]


@dataclass(frozen=True)
class WorktreeInfo:
    """Metadata for a newly created secondary git worktree."""

    repo_root: Path
    worktree_path: Path
    branch: str
    base_commit: str


def thread_object_store(worktree: Path) -> Path | None:
    """The object store a fenced engine writes in the linked worktree ``worktree``, if any.

    It is ``objects`` inside the worktree's own git dir, made by
    :func:`~clio_agent.gact.code_git.object_store.commit_fence`.
    """
    dotgit = worktree / ".git"
    if not dotgit.is_file():
        return None
    text = dotgit.read_text(encoding="utf-8", errors="replace").strip()
    if not text.startswith("gitdir:"):
        return None
    store = (worktree / text.removeprefix("gitdir:").strip()) / "objects"
    return store if store.is_dir() else None


def _git_env(cwd: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    store = thread_object_store(cwd) if cwd is not None else None
    if store is not None:
        # CLIO reads the engine's not yet absorbed objects; its own writes go to the shared store.
        listed = env.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "")
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(
            filter(None, [listed, str(store)])
        )
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""
    env["GCM_INTERACTIVE"] = "never"
    return env


def git_command(args: Sequence[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """The argv and environment running ``args`` with the git CLIO resolves (a bundled
    git on a machine without one)."""
    try:
        git = resolve_git()
    except GitUnavailableError as exc:
        raise CodeGitError("git_not_found", str(exc), {"args": list(args)}) from exc
    return git.command(*args), git.env(env) or env


def _run_git(
    cwd: Path,
    args: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    timeout_s: float | None = None,
    env_overlay: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    """Run git non-interactively and return ``(returncode, stdout, stderr)``."""
    if timeout_s is None:
        timeout_s = git_timeout_s()
    cmd, env = git_command(args, {**_git_env(cwd), **(env_overlay or {})})
    try:
        if input_bytes is None:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout_s,
                check=False,
            )
        else:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=env,
                input=input_bytes,
                capture_output=True,
                timeout=timeout_s,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise CodeGitError(
            "git_timeout",
            f"git {args[0] if args else ''} timed out after {timeout_s}s",
            {"args": list(args), "cwd": str(cwd), "timeout_s": timeout_s},
        ) from exc
    except FileNotFoundError as exc:
        # The same error names a missing working folder: a thread's worktree removed
        # under it (by `clio uninstall` or by hand) is not a missing git.
        if not cwd.is_dir():
            raise CodeGitError(
                "code_worktree_missing",
                f"this Code thread's folder no longer exists on disk: {cwd}",
                {"args": list(args), "path": str(cwd)},
            ) from exc
        raise CodeGitError(
            "git_not_found",
            "git executable not found on PATH",
            {"args": list(args), "cwd": str(cwd)},
        ) from exc
    return proc.returncode, proc.stdout, proc.stderr


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


def require_git_identity(cwd: Path) -> None:
    """Refuse a commit git would reject because it does not know who is committing.

    A fresh machine often has no ``user.name``/``user.email``; git's own check
    (``git var``) is asked rather than its localized commit error being parsed.
    """
    for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        rc, _, err = _run_git(cwd, ["var", ident])
        if rc != 0:
            raise CodeGitError(
                "git_identity_missing",
                "Git does not know who you are, so it cannot record a commit. Set your name "
                'and email once: git config --global user.name "Your Name" and '
                'git config --global user.email "you@example.com".',
                {"cwd": str(cwd), "stderr": _decode(err)},
            )


def _moved_repository(folder: Path) -> Path | None:
    """The repository a linked worktree belongs to, when that repository is gone from disk."""
    try:
        link = (folder / ".git").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not link.startswith("gitdir:"):
        return None
    gitdir = folder / link.removeprefix("gitdir:").strip()
    if gitdir.exists() or gitdir.parent.name != "worktrees":
        return None
    common = gitdir.parent.parent
    return common.parent if common.name == ".git" else common


def resolve_repo_root(path: Path) -> Path:
    """Resolve the git repository toplevel for ``path``, read as typed (``~``, spaces)."""
    path = Path(str(path).strip()).expanduser()
    target = path.parent if path.is_file() else path
    if not target.exists() or not target.is_dir():
        raise CodeGitError(
            "not_a_git_repo",
            f"Path does not exist or is not a directory: {path}",
            {"path": str(path)},
        )
    rc, out, err = _run_git(target, ["rev-parse", "--show-toplevel"])
    if rc != 0:
        moved = _moved_repository(target)
        if moved is not None:
            raise CodeGitError(
                "not_a_git_repo",
                f"The repository this folder belongs to is no longer at {moved}. Move it back "
                "there to keep working here.",
                {"path": str(path), "repository": str(moved), "stderr": _decode(err)},
            )
        raise CodeGitError(
            "not_a_git_repo",
            f"Not inside a git repository: {path}",
            {"path": str(path), "stderr": _decode(err)},
        )
    top = _decode(out)
    if not top:
        raise CodeGitError(
            "not_a_git_repo",
            f"git rev-parse returned empty toplevel for {path}",
            {"path": str(path)},
        )
    return Path(top).resolve()


def new_thread_branch() -> str:
    """A new thread's branch, alone in a ref directory of its own (``clio/code-<id>/work``).

    :func:`~clio_agent.gact.code_git.object_store.commit_fence` can then grant that directory without granting any other
    branch's ref.
    """
    return f"clio/code-{uuid.uuid4().hex[:8]}/work"


def _parse_worktree_porcelain(raw: str) -> list[WorktreeRecord]:
    records: list[WorktreeRecord] = []
    current_path: Path | None = None
    head = ""
    branch = ""
    bare = False
    detached = False

    def _flush() -> None:
        nonlocal current_path, head, branch, bare, detached
        if current_path is not None:
            records.append(
                WorktreeRecord(
                    path=current_path,
                    head=head,
                    branch=branch,
                    bare=bare,
                    detached=detached,
                )
            )
        current_path = None
        head = ""
        branch = ""
        bare = False
        detached = False

    for line in raw.splitlines():
        if not line.strip():
            _flush()
            continue
        if line.startswith("worktree "):
            _flush()
            current_path = Path(line[len("worktree ") :].strip()).resolve()
        elif line.startswith("HEAD "):
            head = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            branch = ref.removeprefix("refs/heads/")
        elif line == "bare":
            bare = True
        elif line == "detached":
            detached = True
    _flush()
    return records


def _list_worktrees(repo_root: Path) -> list[WorktreeRecord]:
    rc, out, err = _run_git(repo_root, ["worktree", "list", "--porcelain"])
    if rc != 0:
        raise CodeGitError(
            "worktree_list_failed",
            "Failed to list git worktrees",
            {"repo_root": str(repo_root), "stderr": _decode(err)},
        )
    return _parse_worktree_porcelain(out.decode("utf-8", errors="replace"))


def inspect_repo(path: Path) -> RepoInspection:
    """Inspect a git repository's HEAD, branch, dirty flag, branches, and worktrees."""
    repo_root = resolve_repo_root(path)

    rc_head, out_head, _ = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    head_commit = _decode(out_head) if rc_head == 0 else ""

    rc_branch, out_branch, _ = _run_git(repo_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = _decode(out_branch) if rc_branch == 0 else ""

    rc_status, out_status, err_status = _run_git(repo_root, ["status", "--porcelain=v1", "-z"])
    if rc_status != 0:
        raise CodeGitError(
            "git_status_failed",
            "Failed to inspect repository status",
            {"repo_root": str(repo_root), "stderr": _decode(err_status)},
        )
    dirty = bool(out_status)

    rc_branches, out_branches, err_branches = _run_git(
        repo_root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
    )
    if rc_branches != 0:
        raise CodeGitError(
            "git_branches_failed",
            "Failed to list local branches",
            {"repo_root": str(repo_root), "stderr": _decode(err_branches)},
        )
    branches = [
        line.strip()
        for line in out_branches.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]

    worktrees = _list_worktrees(repo_root)
    return RepoInspection(
        repo_root=repo_root,
        head_commit=head_commit,
        branch=branch,
        dirty=dirty,
        branches=branches,
        worktrees=worktrees,
    )


def _validate_branch_name(repo_root: Path, branch_name: str) -> None:
    if not branch_name or branch_name.startswith("-"):
        raise CodeGitError(
            "invalid_branch_name",
            f"Invalid branch name: {branch_name!r}",
            {"branch_name": branch_name},
        )
    rc, _, err = _run_git(repo_root, ["check-ref-format", "--branch", branch_name])
    if rc != 0:
        raise CodeGitError(
            "invalid_branch_name",
            f"Branch name failed git check-ref-format: {branch_name!r}",
            {"branch_name": branch_name, "stderr": _decode(err)},
        )


def _safe_worktree_child(worktree_root: Path, raw_name: str) -> Path:
    root_resolved = worktree_root.resolve()
    sanitized = _SAFE_SLUG_RE.sub("-", raw_name.replace("/", "-").replace("\\", "-")).strip(".-")
    if not sanitized or sanitized in {".", ".."}:
        raise CodeGitError(
            "invalid_worktree_path",
            f"Cannot derive a safe worktree directory name from {raw_name!r}",
            {"raw_name": raw_name, "worktree_root": str(root_resolved)},
        )
    candidate = (root_resolved / sanitized).resolve()
    if candidate == root_resolved or not candidate.is_relative_to(root_resolved):
        raise CodeGitError(
            "invalid_worktree_path",
            f"Worktree path escapes worktree_root: {candidate}",
            {"candidate": str(candidate), "worktree_root": str(root_resolved)},
        )
    return candidate


def create_worktree(
    repo_path: Path,
    worktree_root: Path,
    *,
    branch_name: str,
    base_ref: str | None = None,
    slug: str | None = None,
    use_existing_branch: bool = False,
) -> WorktreeInfo:
    """Create a secondary git worktree under ``worktree_root``."""
    repo_root = resolve_repo_root(repo_path)
    _validate_branch_name(repo_root, branch_name)

    ref_to_resolve = base_ref if base_ref is not None else "HEAD"
    rc_base, out_base, err_base = _run_git(
        repo_root,
        ["rev-parse", "--verify", f"{ref_to_resolve}^{{commit}}"],
    )
    if rc_base != 0:
        rc_any, out_any, _ = _run_git(repo_root, ["rev-list", "-n", "1", "--all"])
        if rc_any == 0 and not _decode(out_any):
            raise CodeGitError(
                "repo_has_no_commits",
                "This repository has no commits yet, so a separate branch has nothing to "
                "start from. Make a first commit, or work in the checkout itself.",
                {"base_ref": ref_to_resolve},
            )
        raise CodeGitError(
            "invalid_base_ref",
            f"Failed to resolve base ref {ref_to_resolve!r}",
            {"base_ref": ref_to_resolve, "stderr": _decode(err_base)},
        )
    base_commit = _decode(out_base)

    worktree_root.mkdir(parents=True, exist_ok=True)
    wt_path = _safe_worktree_child(worktree_root, slug if slug is not None else branch_name)
    if wt_path.exists():
        raise CodeGitError(
            "worktree_path_exists",
            f"Target worktree path already exists: {wt_path}",
            {"worktree_path": str(wt_path)},
        )

    if use_existing_branch:
        add_args = ["worktree", "add", str(wt_path), branch_name]
    else:
        add_args = ["worktree", "add", "-b", branch_name, str(wt_path), base_commit]

    rc_add, _, err_add = _run_git(repo_root, add_args)
    if rc_add != 0:
        raise CodeGitError(
            "worktree_create_failed",
            f"Failed to create git worktree at {wt_path}",
            {
                "repo_root": str(repo_root),
                "worktree_path": str(wt_path),
                "branch_name": branch_name,
                "base_commit": base_commit,
                "stderr": _decode(err_add),
            },
        )
    return WorktreeInfo(
        repo_root=repo_root,
        worktree_path=wt_path.resolve(),
        branch=branch_name,
        base_commit=base_commit,
    )


def remove_worktree(
    repo_path: Path,
    worktree_path: Path,
    *,
    branch_name: str | None = None,
    force: bool = False,
    delete_branch: bool = False,
) -> None:
    """Remove a registered secondary git worktree (never the main checkout)."""
    repo_root = resolve_repo_root(repo_path)
    target = worktree_path.resolve()
    worktrees = _list_worktrees(repo_root)
    if not worktrees:
        raise CodeGitError(
            "unknown_worktree",
            f"No worktrees registered for repository {repo_root}",
            {"repo_root": str(repo_root), "worktree_path": str(target)},
        )

    main_worktree = worktrees[0].path.resolve()
    if target == main_worktree or target == repo_root:
        raise CodeGitError(
            "cannot_remove_main_worktree",
            f"Refusing to remove main repository checkout: {target}",
            {"repo_root": str(repo_root), "worktree_path": str(target)},
        )

    matched = next((r for r in worktrees[1:] if r.path.resolve() == target), None)
    if matched is None and target.exists():
        raise CodeGitError(
            "unknown_worktree",
            f"Path is not a registered secondary worktree: {target}",
            {"repo_root": str(repo_root), "worktree_path": str(target)},
        )
    if target.exists():
        remove_args = ["worktree", "remove", *(["--force"] if force else []), str(target)]
        rc_rm, _, err_rm = _run_git(repo_root, remove_args)
        if rc_rm != 0:
            raise CodeGitError(
                "worktree_remove_failed",
                f"Failed to remove worktree {target}",
                {"worktree_path": str(target), "stderr": _decode(err_rm)},
            )
    # A directory deleted outside git leaves a stale registration that prune clears.
    _run_git(repo_root, ["worktree", "prune"])

    if delete_branch:
        branch_to_delete = branch_name or (matched.branch if matched is not None else "")
        if branch_to_delete:
            rc_br, _, err_br = _run_git(repo_root, ["branch", "-D", branch_to_delete])
            if rc_br != 0:
                raise CodeGitError(
                    "branch_delete_failed",
                    f"Failed to delete branch {branch_to_delete!r}",
                    {"branch_name": branch_to_delete, "stderr": _decode(err_br)},
                )
