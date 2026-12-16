"""Land a Code thread's branch onto its base branch, and find work a delete would lose.

Landing moves committed work only. A clean merge is computed first with
``git merge-tree`` so a conflict is reported without touching any checkout or ref. The
landed commit is written from that tree; by default it squashes the thread into one
commit. When the base branch is checked out somewhere, that checkout fast-forwards to the
new commit so its files stay in step with the ref; otherwise the ref moves directly with
a compare-and-swap.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from clio_agent.gact.code_git.diff import _current_branch, _git_checked, _parse_porcelain_z
from clio_agent.gact.code_git.object_store import absorb_thread_objects
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    _decode,
    _list_worktrees,
    _run_git,
    _validate_branch_name,
    require_git_identity,
    resolve_repo_root,
)

LandStrategy = Literal["squash", "auto", "ff_only"]
LandOutcome = Literal[
    "squashed", "fast_forward", "merged", "up_to_date", "conflicts", "not_fast_forward"
]
_COMMIT_LIST_LIMIT = 200


@dataclass(frozen=True)
class CommitSummary:
    """One commit as a person reads it in a list."""

    sha: str
    subject: str


@dataclass(frozen=True)
class LandResult:
    """What landing a thread branch onto its base branch did, or why it did not."""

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
    #: Where the thread branch points after landing; the thread's diff is measured from it.
    thread_head: str = ""


@dataclass(frozen=True)
class UnlandedWork:
    """Changes in a thread worktree that exist nowhere else."""

    uncommitted: list[str]
    commits: list[CommitSummary]

    @property
    def empty(self) -> bool:
        return not self.uncommitted and not self.commits


def _rev(cwd: Path, ref: str) -> str:
    rc, out, _ = _run_git(cwd, ["rev-parse", "-q", "--verify", f"{ref}^{{commit}}"])
    return _decode(out) if rc == 0 else ""


def _commit_list(cwd: Path, *rev_args: str) -> list[CommitSummary]:
    out, _ = _git_checked(
        cwd,
        ["log", f"--max-count={_COMMIT_LIST_LIMIT}", "--format=%H%x00%s", *rev_args],
        "git_log_failed",
        "Failed to list commits",
    )
    summaries: list[CommitSummary] = []
    for line in out.decode("utf-8", errors="replace").splitlines():
        sha, _, subject = line.partition("\x00")
        if sha:
            summaries.append(CommitSummary(sha, subject))
    return summaries


def _uncommitted(wt_root: Path) -> list[str]:
    out, _ = _git_checked(
        wt_root, ["status", "--porcelain=v1", "-z"], "git_status_failed", "git status failed"
    )
    return [path for _, path in _parse_porcelain_z(out)]


def _merge_tree(cwd: Path, base: str, head: str) -> tuple[str, list[str], list[str]]:
    """``(tree, conflicted paths, git's messages)`` for merging ``head`` into ``base``."""
    rc, out, err = _run_git(cwd, ["merge-tree", "--write-tree", "--name-only", base, head])
    if rc not in (0, 1):
        raise CodeGitError(
            "merge_check_failed", "git merge-tree failed", {"stderr": _decode(err), "rc": rc}
        )
    text = out.decode("utf-8", errors="replace")
    head_part, _, message_part = text.partition("\n\n")
    lines = head_part.splitlines()
    tree = lines[0].strip() if lines else ""
    conflicts = sorted({line for line in lines[1:] if line}) if rc == 1 else []
    messages = [line for line in message_part.splitlines() if line.strip()]
    return tree, conflicts, messages


def _checkout_of(repo_dir: Path, branch: str) -> Path | None:
    for record in _list_worktrees(repo_dir):
        if record.branch == branch and not record.bare:
            return record.path
    return None


def _base_moved(base_branch: str, base_before: str, base_now: str) -> CodeGitError:
    return CodeGitError(
        "base_moved",
        f"Base branch {base_branch!r} moved while landing (another thread landed or a commit "
        "was made). Land again.",
        {"base_branch": base_branch, "base_before": base_before, "base_now": base_now},
    )


def _advance_checkout(checkout: Path, base_branch: str, base_before: str, new_tip: str) -> None:
    """Fast-forward the base checkout to ``new_tip`` so its files move with the ref."""
    rc, _, err = _run_git(checkout, ["merge", "--ff-only", new_tip])
    if rc != 0:
        base_now = _rev(checkout, "HEAD")
        if base_now != base_before:
            raise _base_moved(base_branch, base_before, base_now)
        _, lock_out, _ = _run_git(
            checkout, ["rev-parse", "--path-format=absolute", "--git-path", "index.lock"]
        )
        lock = Path(_decode(lock_out).strip() or checkout / ".git" / "index.lock")
        if lock.exists():  # another git holds the checkout, or one crashed and left its lock
            raise CodeGitError(
                "base_checkout_locked",
                f"Another git process holds the base branch's checkout at {checkout}. Wait "
                f"for it to finish, or delete {lock} if no git is running, then land again.",
                {"checkout": str(checkout), "lock": str(lock), "stderr": _decode(err)},
            )
        raise CodeGitError(
            "base_checkout_dirty",
            f"The checkout of the base branch at {checkout} refused the update",
            {"checkout": str(checkout), "stderr": _decode(err)},
        )


def squash_message(
    cwd: Path, *, title: str, branch: str, base: str, tree: str, commits: list[CommitSummary]
) -> str:
    """The landed commit's message: its subject, the diff stat and the thread's commit subjects.

    One commit lands under the subject its author wrote; several land under the thread title.
    """
    out, _ = _git_checked(
        cwd, ["diff", "--stat=100", base, tree], "git_diff_failed", "Failed to summarise the diff"
    )
    stat = out.decode("utf-8", errors="replace").rstrip()
    if len(commits) == 1 and commits[0].subject.strip():
        return "\n\n".join(part for part in (commits[0].subject.strip(), stat) if part)
    subjects = "\n".join(f"- {c.subject}" for c in reversed(commits))
    parts = [title.strip() or f"Land {branch}", stat, f"Commits on {branch}:\n{subjects}"]
    return "\n\n".join(part for part in parts if part)


def land_branch(
    worktree_path: Path,
    *,
    base_branch: str,
    strategy: LandStrategy = "squash",
    message: str | None = None,
    title: str = "",
) -> LandResult:
    """Land the committed work of ``worktree_path``'s branch onto ``base_branch``.

    ``squash`` (the default) writes one commit on the base with a message generated from
    ``title`` and the thread's commits, then moves the thread branch onto that commit so
    the thread continues from what landed. ``auto`` fast-forwards or merges; ``ff_only``
    refuses diverged history.
    """
    wt_root = resolve_repo_root(worktree_path)
    absorb_thread_objects(wt_root)
    branch = _current_branch(wt_root)
    if not branch:
        raise CodeGitError(
            "detached_head", "The thread worktree is not on a branch", {"path": str(wt_root)}
        )
    _validate_branch_name(wt_root, base_branch)
    if base_branch == branch:
        raise CodeGitError(
            "invalid_base_branch",
            "The base branch is the thread's own branch",
            {"branch": branch},
        )
    pending = _uncommitted(wt_root)
    if pending:
        raise CodeGitError(
            "uncommitted_changes",
            "Commit or revert the thread's changes before landing",
            {"files": pending},
        )
    base_before = _rev(wt_root, f"refs/heads/{base_branch}")
    if not base_before:
        raise CodeGitError(
            "unknown_base_branch",
            f"Base branch {base_branch!r} does not exist",
            {"base_branch": base_branch},
        )
    head = _rev(wt_root, "HEAD")
    commits = _commit_list(wt_root, f"{base_before}..{head}")

    refused = LandResult(
        wt_root, branch, base_branch, "up_to_date", False, base_before, base_before, commits
    )
    if not commits:
        return refused
    rc_ff, _, _ = _run_git(wt_root, ["merge-base", "--is-ancestor", base_before, head])
    fast_forward = rc_ff == 0
    if not fast_forward and strategy == "ff_only":
        return replace(refused, outcome="not_fast_forward")
    tree, conflicts, notes = _merge_tree(wt_root, base_before, head)
    if conflicts:
        return replace(refused, outcome="conflicts", conflicts=conflicts, messages=notes)
    text = message.strip() if message and message.strip() else ""
    outcome: LandOutcome = "squashed"
    if strategy == "squash":
        text = text or squash_message(
            wt_root, title=title, branch=branch, base=base_before, tree=tree, commits=commits
        )
        parents = ["-p", base_before]
    elif fast_forward:
        outcome, parents = "fast_forward", []
    else:
        text = text or f"Merge branch '{branch}' into {base_branch}"
        outcome, parents = "merged", ["-p", base_before, "-p", head]
    new_tip = head
    if parents:
        require_git_identity(wt_root)
        out, _ = _git_checked(
            wt_root,
            ["commit-tree", tree, *parents, "-m", text],
            "land_commit_failed",
            "Failed to write the landed commit",
        )
        new_tip = _decode(out)
    checkout = _checkout_of(wt_root, base_branch)
    if checkout is not None:
        _advance_checkout(checkout, base_branch, base_before, new_tip)
    else:
        ref = f"refs/heads/{base_branch}"
        rc, _, err = _run_git(
            wt_root, ["update-ref", "-m", f"clio: land {branch}", ref, new_tip, base_before]
        )
        if rc != 0:
            base_now = _rev(wt_root, ref)
            if base_now != base_before:
                raise _base_moved(base_branch, base_before, base_now)
            raise CodeGitError(
                "land_ref_update_failed",
                f"Failed to move base branch {base_branch!r}",
                {"cwd": str(wt_root), "stderr": _decode(err)},
            )
    messages: list[str] = []
    if outcome == "squashed":
        rc, _, err = _run_git(wt_root, ["reset", "--keep", new_tip])
        if rc != 0:
            messages.append(f"branch_not_moved: {_decode(err)}")
    return replace(
        refused,
        outcome=outcome,
        landed=True,
        base_after=_rev(wt_root, f"refs/heads/{base_branch}"),
        messages=messages,
        updated_checkout=str(checkout) if checkout else "",
        thread_head=_rev(wt_root, "HEAD"),
    )


def unlanded_work(
    repo_dir: Path, *, head_ref: str = "HEAD", base_ref: str = "", uncommitted: bool = True
) -> UnlandedWork:
    """Uncommitted files plus commits of ``head_ref`` reachable from neither base nor a remote."""
    root = resolve_repo_root(repo_dir)
    exclude = ["--not", "--remotes"]
    if base_ref and _rev(root, base_ref):
        exclude.insert(1, base_ref)
    commits = _commit_list(root, head_ref, *exclude) if _rev(root, head_ref) else []
    return UnlandedWork(_uncommitted(root) if uncommitted else [], commits)
