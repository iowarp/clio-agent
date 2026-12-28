"""Worktree history, revert, commit, push, and pull-request capabilities for ``clio_coder``.

Owned by ``clio_coder`` so all coding-specific Git semantics stay behind the
launcher capability surface instead of leaking into shared CLIO core.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from clio_coder.git_ops import (
    _decode,
    _git_checked,
    _rev,
    _run_git,
    resolve_repo_root,
)
from clio_coder.types import (
    CoderError,
    CommitRecord,
    CommitResult,
    PullRequestResult,
    PushResult,
    RemoteRecord,
)

_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SCP_REMOTE_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")
_PR_URL_NUMBER_RE = re.compile(r"/(?:pull|pulls|merge_requests)/(\d+)(?:[/?#]|$)")
_GH_TIMEOUT_S = 60.0
_PUSH_TIMEOUT_S = 120.0


def validate_worktree_relpath(wt_root: Path, raw_path: str) -> str:
    """Normalize and fence a relative file path strictly inside ``wt_root``."""
    text = str(raw_path or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        raise CoderError("File path is required", reason="invalid_path", path=raw_path)
    if text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
        raise CoderError(
            "File path must be relative to the worktree",
            reason="invalid_path",
            path=raw_path,
        )
    posix = PurePosixPath(text)
    parts = [part for part in posix.parts if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts) or parts[0] == ".git":
        raise CoderError(
            f"Invalid worktree path: {raw_path!r}",
            reason="invalid_path",
            path=raw_path,
        )
    rel = "/".join(parts)
    root_resolved = wt_root.resolve()
    candidate = wt_root / Path(*parts)
    try:
        resolved_parent = candidate.parent.resolve()
        if not resolved_parent.is_relative_to(root_resolved):
            raise CoderError(
                f"Path escapes worktree: {raw_path!r}",
                reason="invalid_path",
                path=raw_path,
            )
        if candidate.exists() or candidate.is_symlink():
            if not candidate.is_symlink():
                resolved_target = candidate.resolve()
                if not resolved_target.is_relative_to(root_resolved):
                    raise CoderError(
                        f"Path escapes worktree: {raw_path!r}",
                        reason="invalid_path",
                        path=raw_path,
                    )
    except OSError as exc:
        raise CoderError(
            f"Path could not be validated: {raw_path!r}",
            reason="invalid_path",
            path=raw_path,
        ) from exc
    return rel


def _parse_remote_host(url: str) -> tuple[str, bool]:
    cleaned = url.strip()
    if not cleaned:
        return "", False
    if "://" in cleaned:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme.lower()
        if scheme == "file":
            return "", False
        host = (parsed.hostname or "").strip().lower()
        return host, bool(host and scheme in {"http", "https", "ssh", "git"})
    # Reject Windows drive paths (e.g. D:\repo) and local filesystem paths.
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return "", False
    if cleaned.startswith(("/", ".", "~")):
        return "", False
    match = _SCP_REMOTE_RE.match(cleaned)
    if match:
        host = match.group(1).strip().lower()
        return host, bool(host)
    return "", False


def list_remotes(cwd: Path) -> list[RemoteRecord]:
    """List configured push remotes with parsed host and hosted-service classification."""
    rc, out, _ = _run_git(cwd, ["remote", "-v"])
    if rc != 0:
        return []
    push_urls: dict[str, str] = {}
    fetch_urls: dict[str, str] = {}
    for line in out.decode("utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, url = parts[0], parts[1]
        kind = parts[2] if len(parts) > 2 else ""
        if kind == "(push)":
            push_urls[name] = url
        elif name not in fetch_urls:
            fetch_urls[name] = url
    records: list[RemoteRecord] = []
    for name in sorted(set(fetch_urls) | set(push_urls)):
        url = push_urls.get(name) or fetch_urls.get(name, "")
        host, hosted = _parse_remote_host(url)
        records.append(RemoteRecord(name=name, url=url, host=host, hosted=hosted))
    return records


def require_git_identity(cwd: Path) -> None:
    """Refuse commits when Git has no author/committer identity configured."""
    for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        rc, _, err = _run_git(cwd, ["var", ident])
        if rc != 0:
            raise CoderError(
                "Git author/committer identity is not configured.",
                reason="git_identity_missing",
                cwd=str(cwd),
                stderr=_decode(err),
            )


def thread_base(
    wt_root: Path,
    base_commit: str | None = None,
    base_branch: str | None = None,
    *,
    head_commit: str | None = None,
) -> str | None:
    """Resolve the effective comparison base for a session's branch.

    If ``base_branch`` was merged into HEAD after the recorded ``base_commit``,
    advance the diff/log base to ``merge-base(base_branch, HEAD)``. Otherwise
    preserve ``base_commit`` so squash landings and clean thread diffs stay accurate.
    """
    recorded = (base_commit or "").strip() or None
    branch = (base_branch or "").strip()
    if not branch:
        return recorded
    base_tip = _rev(wt_root, f"refs/heads/{branch}")
    head = head_commit if head_commit is not None else _rev(wt_root, "HEAD")
    if not base_tip or not head:
        return recorded
    if base_tip == head:
        mb = base_tip
    else:
        rc_mb, out_mb, _ = _run_git(wt_root, ["merge-base", base_tip, head])
        if rc_mb != 0:
            return recorded
        mb = _decode(out_mb)
        if not mb:
            return recorded
    if not recorded:
        return mb
    if mb == recorded:
        return recorded
    # Only advance if recorded is strictly an ancestor of the new merge-base.
    rc_anc, _, _ = _run_git(wt_root, ["merge-base", "--is-ancestor", recorded, mb])
    return mb if rc_anc == 0 else recorded


def ahead_behind(
    wt_root: Path,
    base_ref: str | None,
    *,
    head_commit: str | None = None,
) -> tuple[int, int]:
    """Return ``(ahead, behind)`` commit counts between ``base_ref`` and ``HEAD``."""
    ref = (base_ref or "").strip()
    if not ref:
        return (0, 0)
    head = head_commit if head_commit is not None else _rev(wt_root, "HEAD")
    if not head:
        return (0, 0)
    if ref == head:
        return (0, 0)
    rc, out, _ = _run_git(wt_root, ["rev-list", "--left-right", "--count", f"{ref}...HEAD"])
    if rc != 0:
        return (0, 0)
    parts = _decode(out).split()
    if len(parts) != 2:
        return (0, 0)
    try:
        behind = int(parts[0])
        ahead = int(parts[1])
        return (ahead, behind)
    except ValueError:
        return (0, 0)


def worktree_history(
    wt_root: Path,
    *,
    base_commit: str | None = None,
    limit: int = 50,
    head_commit: str | None = None,
) -> tuple[list[CommitRecord], bool]:
    """List commits in the worktree (bounded to ``limit``), newest first."""
    bounded = max(1, min(int(limit), 200))
    head = head_commit if head_commit is not None else _rev(wt_root, "HEAD")
    if not head:
        return ([], False)
    if base_commit and base_commit == head:
        return ([], False)
    rev_range = f"{base_commit}..HEAD" if base_commit and _rev(wt_root, base_commit) else "HEAD"
    rc, out, err = _run_git(
        wt_root,
        [
            "log",
            f"--max-count={bounded + 1}",
            "--format=%H%x00%h%x00%s%x00%an%x00%aI",
            rev_range,
        ],
    )
    if rc != 0:
        raise CoderError(
            "git log failed",
            reason="git_log_failed",
            cwd=str(wt_root),
            stderr=_decode(err),
        )
    records: list[CommitRecord] = []
    for line in out.decode("utf-8", errors="replace").splitlines():
        if not line:
            continue
        fields = line.split("\x00")
        if len(fields) < 5 or not fields[0]:
            continue
        records.append(
            CommitRecord(
                sha=fields[0],
                short_sha=fields[1],
                subject=fields[2],
                author=fields[3],
                authored_at=fields[4],
            )
        )
    truncated = len(records) > bounded
    return (records[:bounded], truncated)


def _parse_status_z(raw: bytes) -> list[tuple[str, str, str | None]]:
    """Parse ``git status --porcelain=v1 -z`` preserving ``(xy, path, orig_path)``."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    entries: list[tuple[str, str, str | None]] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok:
            continue
        text = tok.decode("utf-8", errors="replace")
        if len(text) < 4:
            continue
        xy, path = text[:2], text[3:]
        orig_path: str | None = None
        if xy[0] in {"R", "C"} or xy[1] in {"R", "C"}:
            if idx < len(tokens) and tokens[idx]:
                orig_path = tokens[idx].decode("utf-8", errors="replace")
            idx += 1
        entries.append((xy, path, orig_path))
    return entries


def _is_git_ignored(wt_root: Path, safe_rel: str) -> bool:
    """Return True if ``safe_rel`` matches Git ignore rules (fail closed on Git errors)."""
    rc, _, err = _run_git(wt_root, ["check-ignore", "--no-index", "-q", "--", safe_rel])
    if rc == 0:
        return True
    if rc == 1:
        return False
    raise CoderError(
        f"Failed to check ignore status for {safe_rel!r}",
        reason="revert_failed",
        path=safe_rel,
        stderr=_decode(err),
    )


def _path_in_head(wt_root: Path, safe_rel: str) -> bool:
    """Return True if ``safe_rel`` exists in ``HEAD`` (fail closed on unexpected Git errors)."""
    rc, _, err = _run_git(wt_root, ["cat-file", "-e", f"HEAD:{safe_rel}"])
    if rc == 0:
        return True
    stderr = _decode(err)
    # git cat-file -e exits 128 when the path does not exist in HEAD.
    if rc in {1, 128} and (
        not stderr
        or "does not exist" in stderr.lower()
        or "not a valid object name" in stderr.lower()
        or "exists on disk, but not in" in stderr.lower()
    ):
        return False
    raise CoderError(
        f"Failed to inspect HEAD for {safe_rel!r}",
        reason="revert_failed",
        path=safe_rel,
        stderr=stderr,
    )


def _remove_single_file(wt_root: Path, safe_rel: str) -> bool:
    """Unlink one non-directory file or symlink inside ``wt_root``; never deletes directories."""
    validated = validate_worktree_relpath(wt_root, safe_rel)
    target = wt_root / Path(*validated.split("/"))
    if target.is_symlink() or target.is_file():
        try:
            target.unlink()
        except OSError as exc:
            raise CoderError(
                f"Failed to remove file {validated!r}: {exc}",
                reason="revert_failed",
                path=validated,
            ) from exc
        return True
    if target.is_dir():
        raise CoderError(
            f"Refusing to recursively remove directory {validated!r}",
            reason="revert_failed",
            path=validated,
        )
    return False


def revert_files(
    worktree_path: Path | str,
    *,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
) -> list[str]:
    """Revert uncommitted changes for specified dirty paths or all dirty worktree files.

    Reconciles Revert All and Revert Selected identically for tracked modifications,
    deletions, staged additions, and staged renames/copies. Requires real dirty-file
    membership for selected paths, uses ``--literal-pathspecs``, never recursively
    deletes directories, protects ignored and unrelated files, and surfaces Git errors.
    """
    wt_root = resolve_repo_root(worktree_path)
    out_st = _git_checked(
        wt_root,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        "git_status_failed",
        "git status failed",
    )
    entries = _parse_status_z(out_st)
    untracked_set: set[str] = {
        validate_worktree_relpath(wt_root, rel) for xy, rel, _ in entries if xy == "??"
    }
    tracked_entries: list[tuple[str, str, str | None]] = []
    dirty_tracked_paths: set[str] = set()
    for xy, rel, orig in entries:
        if xy == "??":
            continue
        norm_rel = validate_worktree_relpath(wt_root, rel)
        # Only a rename pairs its source path with the entry; a copy (`C`) leaves
        # its source independent so reverting the copy never touches the source.
        paired_orig = (
            validate_worktree_relpath(wt_root, orig) if orig is not None and "R" in xy else None
        )
        tracked_entries.append((xy, norm_rel, paired_orig))
        dirty_tracked_paths.add(norm_rel)
        if paired_orig is not None:
            dirty_tracked_paths.add(paired_orig)
    all_dirty_paths = untracked_set | dirty_tracked_paths
    has_head = bool(_rev(wt_root, "HEAD"))

    selected_set: set[str] = set()
    if paths is None:
        target_tracked = list(tracked_entries)
        target_untracked = sorted(untracked_set) if include_untracked else []
    else:
        if len(paths) == 0:
            return []
        validated: list[str] = []
        seen: set[str] = set()
        for raw_path in paths:
            norm = validate_worktree_relpath(wt_root, raw_path)
            if norm not in seen:
                seen.add(norm)
                validated.append(norm)
        for rel in validated:
            if rel not in all_dirty_paths:
                raise CoderError(
                    f"Path has no uncommitted changes to revert: {rel!r}",
                    reason="invalid_path",
                    path=rel,
                )
        selected_set = set(validated)
        target_tracked = [
            (xy, rel, orig)
            for xy, rel, orig in tracked_entries
            if rel in selected_set or (orig is not None and orig in selected_set)
        ]
        target_untracked = sorted(p for p in selected_set if p in untracked_set)

    # Reject any directory target or excluded untracked-replacement clobber up front
    # before mutating the index or working tree.
    index_paths_set: set[str] = set()
    for _xy, rel, orig in target_tracked:
        index_paths_set.add(rel)
        if orig is not None:
            index_paths_set.add(orig)
    index_paths = sorted(index_paths_set)

    in_head: list[str] = []
    added_only: list[str] = []
    for rel in index_paths:
        if has_head and _path_in_head(wt_root, rel):
            in_head.append(rel)
        else:
            added_only.append(rel)

    # A path reported as both `D`/`R`-source and `??` has an untracked replacement
    # sitting at the same path. When untracked files are excluded and the user did
    # not explicitly select that path, refuse rather than silently clobbering it.
    if not include_untracked:
        clobbered = [
            rel
            for rel in in_head
            if rel in untracked_set and (paths is None or rel not in selected_set)
        ]
        if clobbered:
            raise CoderError(
                "Reverting would overwrite untracked replacement file(s): " + ", ".join(clobbered),
                reason="revert_failed",
                paths=clobbered,
            )

    # Reconcile overlaps: a path restored from HEAD (or handled via index_paths)
    # must stay restored and must never be unlinked afterward as an untracked file.
    pure_untracked = [rel for rel in target_untracked if rel not in index_paths_set]

    for rel in [*added_only, *pure_untracked]:
        target = wt_root / Path(*rel.split("/"))
        if target.is_dir() and not target.is_symlink():
            raise CoderError(
                f"Refusing to recursively remove directory {rel!r}",
                reason="revert_failed",
                path=rel,
            )

    reverted: list[str] = []
    if index_paths:
        if has_head:
            _git_checked(
                wt_root,
                ["--literal-pathspecs", "reset", "HEAD", "--", *index_paths],
                "revert_failed",
                "Failed to unstage changes",
            )
        else:
            _git_checked(
                wt_root,
                ["--literal-pathspecs", "rm", "--cached", "--", *index_paths],
                "revert_failed",
                "Failed to unstage initial files",
            )

    if in_head:
        _git_checked(
            wt_root,
            ["--literal-pathspecs", "checkout", "HEAD", "--", *in_head],
            "revert_failed",
            "Failed to restore tracked files from HEAD",
        )
        reverted.extend(in_head)

    for rel in added_only:
        # Staged additions and rename/copy destinations become untracked once unstaged.
        # Protect ignored files (e.g. force-added via `git add -f`): unstage only, never delete.
        if _is_git_ignored(wt_root, rel):
            reverted.append(rel)
            continue
        _remove_single_file(wt_root, rel)
        reverted.append(rel)

    for rel in pure_untracked:
        if _is_git_ignored(wt_root, rel):
            raise CoderError(
                f"Refusing to remove ignored file {rel!r}",
                reason="invalid_path",
                path=rel,
            )
        if _remove_single_file(wt_root, rel):
            reverted.append(rel)

    return sorted(set(reverted))


def commit_worktree(
    worktree_path: Path | str,
    message: str,
    *,
    paths: Sequence[str] | None = None,
    stage_all: bool = True,
) -> CommitResult:
    """Stage and commit worktree changes with identity and containment checks."""
    cleaned_msg = str(message or "").strip()
    if not cleaned_msg:
        raise CoderError("Commit message is required", reason="empty_commit_message")
    wt_root = resolve_repo_root(worktree_path)
    require_git_identity(wt_root)

    if paths is not None:
        validated = [validate_worktree_relpath(wt_root, p) for p in paths]
        if not validated:
            raise CoderError("No file paths provided to commit", reason="nothing_to_commit")
        _git_checked(
            wt_root,
            ["--literal-pathspecs", "add", "-A", "--", *validated],
            "commit_failed",
            "Failed to stage selected paths",
        )
    elif stage_all:
        _git_checked(
            wt_root,
            ["add", "-A"],
            "commit_failed",
            "Failed to stage worktree changes",
        )

    rc_diff, _, _ = _run_git(wt_root, ["diff", "--cached", "--quiet"])
    if rc_diff == 0:
        raise CoderError("Nothing staged to commit", reason="nothing_to_commit")

    rc_c, _, err_c = _run_git(wt_root, ["commit", "-m", cleaned_msg])
    if rc_c != 0:
        raise CoderError(
            "git commit failed",
            reason="commit_failed",
            cwd=str(wt_root),
            stderr=_decode(err_c),
        )

    sha = _rev(wt_root, "HEAD")
    rc_b, out_b, _ = _run_git(wt_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = _decode(out_b) if rc_b == 0 else ""
    rc_f, out_f, _ = _run_git(
        wt_root, ["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha]
    )
    files_changed = (
        [
            line.strip()
            for line in out_f.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if rc_f == 0
        else []
    )
    summary = cleaned_msg.splitlines()[0].strip()
    return CommitResult(
        worktree_path=wt_root,
        commit_sha=sha,
        branch=branch,
        message=cleaned_msg,
        summary=summary,
        files_changed=files_changed,
    )


def _validate_remote(wt_root: Path, remote: str) -> str:
    cleaned = str(remote or "origin").strip()
    if not cleaned or not _REMOTE_NAME_RE.match(cleaned) or cleaned.startswith("-"):
        raise CoderError(f"Invalid remote name: {remote!r}", reason="invalid_remote")
    rc, _, err = _run_git(wt_root, ["remote", "get-url", cleaned])
    if rc != 0:
        raise CoderError(
            f"Remote {cleaned!r} is not configured",
            reason="unknown_remote",
            remote=cleaned,
            stderr=_decode(err),
        )
    return cleaned


def _current_or_requested_branch(wt_root: Path, branch: str | None = None) -> str:
    requested = str(branch or "").strip()
    if requested:
        rc, _, err = _run_git(wt_root, ["check-ref-format", "--branch", requested])
        if rc != 0 or requested.startswith("-"):
            raise CoderError(
                f"Invalid branch name: {requested!r}",
                reason="invalid_branch_name",
                stderr=_decode(err),
            )
        return requested
    rc_b, out_b, _ = _run_git(wt_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    current = _decode(out_b) if rc_b == 0 else ""
    if not current:
        raise CoderError("Worktree HEAD is detached", reason="detached_head")
    return current


def push_branch(
    worktree_path: Path | str,
    *,
    remote: str = "origin",
    branch: str | None = None,
    set_upstream: bool = True,
) -> PushResult:
    """Push the worktree branch to ``remote`` (never force-pushes)."""
    wt_root = resolve_repo_root(worktree_path)
    resolved_remote = _validate_remote(wt_root, remote)
    resolved_branch = _current_or_requested_branch(wt_root, branch)
    args = ["push"]
    if set_upstream:
        args.append("-u")
    args.extend([resolved_remote, f"HEAD:refs/heads/{resolved_branch}"])
    rc, out, err = _run_git(wt_root, args, timeout_s=_PUSH_TIMEOUT_S)
    output = (_decode(out) + "\n" + _decode(err)).strip()
    if rc != 0:
        raise CoderError(
            f"Failed to push {resolved_branch!r} to {resolved_remote!r}",
            reason="push_failed",
            remote=resolved_remote,
            branch=resolved_branch,
            stderr=_decode(err),
        )
    return PushResult(
        worktree_path=wt_root,
        remote=resolved_remote,
        branch=resolved_branch,
        pushed=True,
        output=output,
    )


def _run_gh(
    cwd: Path, args: Sequence[str], *, timeout_s: float = _GH_TIMEOUT_S
) -> tuple[int, str, str]:
    gh = shutil.which("gh")
    if not gh:
        raise CoderError(
            "GitHub CLI (gh) is not installed on PATH",
            reason="gh_unavailable",
            cause="not_installed",
        )
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        proc = subprocess.run(
            [gh, *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout_s,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CoderError(
            f"gh {args[0] if args else ''} timed out after {timeout_s}s",
            reason="gh_timeout",
            cwd=str(cwd),
        ) from exc
    except OSError as exc:
        raise CoderError(
            f"gh failed to execute: {exc}",
            reason="gh_unavailable",
            cause="not_installed",
        ) from exc
    return proc.returncode, _decode(proc.stdout), _decode(proc.stderr)


def create_pull_request(
    worktree_path: Path | str,
    *,
    title: str,
    body: str = "",
    base: str | None = None,
    draft: bool = False,
    remote: str = "origin",
) -> PullRequestResult:
    """Create a pull request for the worktree branch via ``gh pr create``."""
    cleaned_title = str(title or "").strip()
    if not cleaned_title:
        raise CoderError("Pull request title is required", reason="empty_pr_title")
    wt_root = resolve_repo_root(worktree_path)
    resolved_remote = _validate_remote(wt_root, remote)
    branch = _current_or_requested_branch(wt_root)
    remotes = {r.name: r for r in list_remotes(wt_root)}
    rec = remotes.get(resolved_remote)
    if rec is None or not rec.hosted:
        raise CoderError(
            f"Remote {resolved_remote!r} is not a hosted Git remote",
            reason="gh_unavailable",
            cause="remote_not_hosted",
            remote=resolved_remote,
        )

    rc_auth, _, err_auth = _run_gh(wt_root, ["auth", "status"])
    if rc_auth != 0:
        raise CoderError(
            "GitHub CLI is not authenticated",
            reason="gh_unavailable",
            cause="not_authenticated",
            stderr=err_auth,
        )

    # Ensure the branch has been pushed to the target remote before opening a PR.
    rc_up, _, _ = _run_git(wt_root, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    if rc_up != 0:
        push_branch(wt_root, remote=resolved_remote, branch=branch, set_upstream=True)

    args = ["pr", "create", "--title", cleaned_title, "--body", str(body or ""), "--head", branch]
    resolved_base = str(base or "").strip()
    if resolved_base:
        args.extend(["--base", resolved_base])
    if draft:
        args.append("--draft")
    rc_pr, out_pr, err_pr = _run_gh(wt_root, args)
    if rc_pr != 0:
        raise CoderError(
            "Failed to create pull request",
            reason="pr_create_failed",
            stderr=err_pr or out_pr,
        )
    url = next(
        (
            line.strip()
            for line in reversed(out_pr.splitlines())
            if line.strip().startswith(("http://", "https://"))
        ),
        out_pr.splitlines()[-1].strip() if out_pr.splitlines() else "",
    )
    match = _PR_URL_NUMBER_RE.search(url)
    number = int(match.group(1)) if match else None
    return PullRequestResult(
        worktree_path=wt_root,
        url=url,
        number=number,
        title=cleaned_title,
        base=resolved_base,
        draft=bool(draft),
    )
