"""Real git status, unified diff, and file-level revert helpers for worktrees."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from clio_agent import conf
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    _decode,
    _run_git,
    resolve_repo_root,
)

_BINARY_PROBE_BYTES = 8192


@dataclass(frozen=True)
class ChangedFile:
    """Per-file change summary combining porcelain status and diff numstat."""

    path: str
    status: str
    staged: bool
    unstaged: bool
    untracked: bool
    insertions: int
    deletions: int


@dataclass(frozen=True)
class WorktreeStatus:
    """Structured working-tree status for a worktree."""

    worktree_path: Path
    head_commit: str
    branch: str
    base_commit: str | None
    dirty: bool
    files: list[ChangedFile]


@dataclass(frozen=True)
class WorktreeDiff:
    """Real unified git diff for a worktree, including optional untracked files."""

    worktree_path: Path
    base_ref: str
    diff_text: str
    truncated: bool
    total_bytes: int
    files: list[ChangedFile]


def _git_checked(
    cwd: Path,
    args: Sequence[str],
    reason: str,
    message: str,
    *,
    input_bytes: bytes | None = None,
    timeout_s: float | None = None,
    env_overlay: dict[str, str] | None = None,
) -> tuple[bytes, bytes]:
    rc, out, err = _run_git(
        cwd, args, input_bytes=input_bytes, timeout_s=timeout_s, env_overlay=env_overlay
    )
    if rc != 0:
        raise CodeGitError(reason, message, {"cwd": str(cwd), "stderr": _decode(err)})
    return out, err


def _nonempty_lines(raw: bytes) -> list[str]:
    return [
        line.strip() for line in raw.decode("utf-8", errors="replace").splitlines() if line.strip()
    ]


def _validate_relative_path(worktree_root: Path, raw_path: str) -> str:
    if not raw_path or "\x00" in raw_path:
        raise CodeGitError("invalid_path", f"Invalid path: {raw_path!r}", {"path": raw_path})
    candidate_rel = Path(raw_path)
    # Engines name files by absolute path (ACP requires it); one inside the worktree is a file of it.
    if candidate_rel.is_absolute():
        for root in (worktree_root, worktree_root.resolve()):
            if candidate_rel != root and candidate_rel.is_relative_to(root):
                candidate_rel = candidate_rel.relative_to(root)
                break
    if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
        raise CodeGitError(
            "invalid_path",
            f"Path must be relative and stay inside worktree: {raw_path!r}",
            {"path": raw_path, "worktree_path": str(worktree_root)},
        )
    resolved = (worktree_root / candidate_rel).resolve()
    if resolved != worktree_root and not resolved.is_relative_to(worktree_root):
        raise CodeGitError(
            "invalid_path",
            f"Path escapes worktree via symlink or traversal: {raw_path!r}",
            {"path": raw_path, "resolved": str(resolved), "worktree_path": str(worktree_root)},
        )
    return candidate_rel.as_posix()


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str]]:
    """Parse ``git status --porcelain=v1 -z`` into ``[(xy_status, path), ...]``."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        idx += 1
        if not token:
            continue
        text = token.decode("utf-8", errors="replace")
        if len(text) < 4:
            continue
        xy, path = text[:2], text[3:]
        if xy[0] in {"R", "C"} or xy[1] in {"R", "C"}:
            idx += 1
        entries.append((xy, path))
    return entries


def _parse_numstat(raw: bytes) -> dict[str, tuple[int, int]]:
    stats: dict[str, tuple[int, int]] = {}
    for line in raw.decode("utf-8", errors="replace").splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            ins_raw, del_raw, path = parts
            stats[path] = (
                int(ins_raw) if ins_raw.isdigit() else 0,
                int(del_raw) if del_raw.isdigit() else 0,
            )
    return stats


def _untracked_numstat(wt_root: Path, rel_path: str) -> tuple[int, int]:
    """Line counts for a new file, which ``git diff`` against a commit leaves out.

    Counted here rather than by a git process per file: a thread can add thousands.
    A binary file counts no lines, as git's numstat reports it.
    """
    abs_file = wt_root / rel_path
    if not abs_file.is_file() or _is_binary_file(abs_file):
        return (0, 0)
    lines = 0
    last = b"\n"
    try:
        with abs_file.open("rb") as handle:
            while chunk := handle.read(1 << 16):
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return (0, 0)
    return (lines + (last != b"\n"), 0)


def _committed_letters(wt_root: Path, base_commit: str) -> dict[str, str]:
    """Git's own status letter (A, M, D, T) for each file changed since ``base_commit``."""
    out, _ = _git_checked(
        wt_root,
        ["diff", "--name-status", "--no-renames", "-z", base_commit],
        "git_diff_failed",
        f"git diff --name-status failed in {wt_root}",
    )
    fields = out.decode("utf-8", errors="replace").split("\0")
    return {path: letter[:1] for letter, path in zip(fields[::2], fields[1::2], strict=False)}


def thread_base(
    worktree_path: Path, base_commit: str | None, base_branch: str | None
) -> str | None:
    """The commit a thread's changes are measured from: where it last met its base branch.

    A thread starts at ``base_commit``. Merging the base branch into the thread moves that
    point to the merge base, so the base branch's own commits stop reading as the thread's
    work, as a pull request shows them. A squash land records the thread head as
    ``base_commit``; the base branch never contains it, so that recorded point stays.
    """
    if not base_commit or not base_branch:
        return base_commit
    rc, out, _ = _run_git(worktree_path, ["merge-base", "HEAD", base_branch])
    met = _decode(out) if rc == 0 else ""
    if not met or met == base_commit:
        return base_commit
    rc_anc, _, _ = _run_git(worktree_path, ["merge-base", "--is-ancestor", base_commit, met])
    return met if rc_anc == 0 else base_commit


def _has_head_commit(wt_root: Path) -> tuple[bool, str]:
    rc, out, _ = _run_git(wt_root, ["rev-parse", "--verify", "HEAD"])
    return (True, _decode(out)) if rc == 0 else (False, "")


def _current_branch(wt_root: Path) -> str:
    rc, out, _ = _run_git(wt_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    return _decode(out) if rc == 0 else ""


def _is_binary_file(file_path: Path) -> bool:
    try:
        with file_path.open("rb") as handle:
            return b"\x00" in handle.read(_BINARY_PROBE_BYTES)
    except OSError:
        return True


def worktree_status(
    worktree_path: Path,
    *,
    base_commit: str | None = None,
) -> WorktreeStatus:
    """Return structured status and numstat for ``worktree_path``."""
    wt_root = resolve_repo_root(worktree_path)
    has_head, head_commit = _has_head_commit(wt_root)
    branch = _current_branch(wt_root)

    # -uall lists each file in a new directory, so its contents read as the thread's work.
    out_st, _ = _git_checked(
        wt_root,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        "git_status_failed",
        f"git status failed in {wt_root}",
    )
    porcelain_entries = _parse_porcelain_z(out_st)

    numstat_args = ["diff", "--numstat"]
    if base_commit is not None:
        numstat_args.append(base_commit)
    elif has_head:
        numstat_args.append("HEAD")
    rc_num, out_num, _ = _run_git(wt_root, numstat_args)
    numstats = _parse_numstat(out_num) if rc_num == 0 else {}

    files: list[ChangedFile] = []
    seen: set[str] = set()
    for xy, rel_path in porcelain_entries:
        seen.add(rel_path)
        untracked = xy == "??"
        ins, dels = numstats.get(rel_path) or (
            _untracked_numstat(wt_root, rel_path) if untracked else (0, 0)
        )
        staged = not untracked and xy[0] not in {" ", "?"}
        unstaged = not untracked and xy[1] not in {" ", "?"}
        files.append(
            ChangedFile(rel_path, xy.strip() or "M", staged, unstaged, untracked, ins, dels)
        )

    if base_commit is not None:
        letters = _committed_letters(wt_root, base_commit)
        for rel_path, (ins, dels) in numstats.items():
            if rel_path not in seen:
                letter = letters.get(rel_path, "M")
                files.append(ChangedFile(rel_path, letter, False, False, False, ins, dels))

    return WorktreeStatus(wt_root, head_commit, branch, base_commit, bool(porcelain_entries), files)


def worktree_diff(
    worktree_path: Path,
    *,
    base_commit: str | None = None,
    path: str | None = None,
    include_untracked: bool = True,
    max_bytes: int | None = None,
) -> WorktreeDiff:
    """Compute a real unified git diff (capturing tool and shell edits)."""
    if max_bytes is None:
        max_bytes = conf.resolve(
            "code.diff_max_bytes", env="CLIO_CODE_DIFF_MAX_BYTES", default=512_000, cast=conf.as_int
        )
        if max_bytes < 1:
            raise ValueError(f"code.diff_max_bytes must be a positive integer, not {max_bytes}")
    limit = max(0, max_bytes)
    wt_root = resolve_repo_root(worktree_path)
    rel_filter = _validate_relative_path(wt_root, path) if path is not None else None
    has_head, _ = _has_head_commit(wt_root)
    base_ref = base_commit if base_commit is not None else ("HEAD" if has_head else "")

    diff_args = ["diff"]
    if base_ref:
        diff_args.append(base_ref)
    if rel_filter is not None:
        diff_args.extend(["--", rel_filter])
    out_diff, _ = _git_checked(
        wt_root, diff_args, "git_diff_failed", f"git diff failed in {wt_root}"
    )

    files = worktree_status(wt_root, base_commit=base_commit).files
    if rel_filter is not None:
        prefix = f"{rel_filter}/"
        files = [f for f in files if f.path == rel_filter or f.path.startswith(prefix)]

    chunks: list[bytes] = [out_diff] if out_diff else []
    total_bytes = len(out_diff)
    if include_untracked:
        for item in files:
            if not item.untracked:
                continue
            abs_file = (wt_root / item.path).resolve()
            if not abs_file.is_file() or _is_binary_file(abs_file):
                continue
            if total_bytes > limit:
                # Past what is shown; count the file without a git process for it.
                total_bytes += abs_file.stat().st_size
                continue
            rc_un, out_un, _ = _run_git(
                wt_root, ["diff", "--no-index", "--", os.devnull, item.path]
            )
            if rc_un in {0, 1} and out_un:
                chunks.append(out_un)
                total_bytes += len(out_un)

    combined = b"".join(chunks)
    truncated = total_bytes > limit
    bounded = combined[:limit] if truncated else combined
    return WorktreeDiff(
        wt_root, base_ref, bounded.decode("utf-8", errors="replace"), truncated, total_bytes, files
    )


def revert_files(
    worktree_path: Path,
    paths: Sequence[str] | None = None,
) -> list[str]:
    """Revert tracked modifications (and specified untracked files) inside ``worktree_path``."""
    wt_root = resolve_repo_root(worktree_path)
    status = worktree_status(wt_root)

    if paths is None:
        tracked_dirty = [f.path for f in status.files if not f.untracked]
        if not tracked_dirty:
            return []
        has_head, _ = _has_head_commit(wt_root)
        if has_head:
            _git_checked(
                wt_root,
                ["reset", "HEAD", "--", "."],
                "revert_failed",
                f"git reset failed in {wt_root}",
            )
            _git_checked(
                wt_root,
                ["checkout", "HEAD", "--", "."],
                "revert_failed",
                f"git checkout failed in {wt_root}",
            )
        else:
            _git_checked(
                wt_root,
                ["checkout", "--", "."],
                "revert_failed",
                f"git checkout failed in {wt_root}",
            )
        return tracked_dirty

    validated = [_validate_relative_path(wt_root, raw) for raw in paths]
    if not validated:
        return []

    untracked_set = {f.path for f in status.files if f.untracked}
    tracked_targets: list[str] = []
    untracked_targets: list[str] = []
    for rel in validated:
        if rel in untracked_set:
            untracked_targets.append(rel)
            continue
        rc_ls, _, _ = _run_git(wt_root, ["ls-files", "--error-unmatch", "--", rel])
        if rc_ls == 0:
            tracked_targets.append(rel)
        elif (wt_root / rel).exists():
            untracked_targets.append(rel)

    reverted: list[str] = []
    if tracked_targets:
        _git_checked(
            wt_root,
            ["checkout", "HEAD", "--", *tracked_targets],
            "revert_failed",
            "Failed to revert tracked paths",
        )
        reverted.extend(tracked_targets)

    for rel in untracked_targets:
        target = wt_root / rel
        if target.is_file() or target.is_symlink():
            target.unlink()
            reverted.append(rel)
    return reverted
