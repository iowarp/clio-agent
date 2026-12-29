"""A fenced engine may create Git objects, but never rewrite shared history."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryFile

from clio_coder import git_ops
from clio_coder.types import CoderError


def object_environment(worktree: Path, repo: Path, *, branch: str) -> dict[str, str]:
    """Check the linked worktree in both directions before granting its admin directory."""
    root = worktree.resolve(strict=True)
    common = git_ops._resolve_repo_commondir(repo)
    raw_dirs = os.fsdecode(
        git_ops._git_checked(
            root,
            ["rev-parse", "--absolute-git-dir", "--git-common-dir"],
            "worktree_not_owned",
            "Missing Git worktree",
        )
    ).splitlines()
    if len(raw_dirs) != 2 or not raw_dirs[0].strip() or not raw_dirs[1].strip():
        raise CoderError("Missing Git worktree", reason="worktree_not_owned")
    admin = Path(raw_dirs[0].rstrip("\r\n")).resolve(strict=True)
    root_common_raw = Path(raw_dirs[1].strip())
    root_common = (
        (root / root_common_raw).resolve()
        if not root_common_raw.is_absolute()
        else root_common_raw.resolve()
    )
    if (
        not common
        or admin.parent != common / "worktrees"
        or root == repo.resolve()
        or (root / ".git").is_symlink()
    ):
        raise CoderError("Not a linked worktree of this repository", reason="worktree_not_owned")
    if not branch or git_ops._worktree_branch_from_gitdir(admin) != branch:
        raise CoderError("The checkout changed branches", reason="worktree_binding_changed")
    backlink = (admin / "gitdir").read_text(encoding="utf-8").strip()
    if (admin / backlink).resolve() != root / ".git" or root_common != common:
        raise CoderError("Worktree registration changed", reason="worktree_not_owned")
    private = admin / "objects"
    private.mkdir(exist_ok=True)
    if private.resolve() != private or (private / "info" / "alternates").exists():
        raise CoderError("Unexpected Git object store", reason="worktree_not_owned")
    return {
        "GIT_OBJECT_DIRECTORY": str(private),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(common / "objects"),
    }


def absorb_thread_objects(worktree: Path, repo: Path, *, branch: str) -> None:
    """Have Git re-hash the private objects outside the fence before review or landing."""
    locations = object_environment(worktree, repo, branch=branch)
    store = Path(locations["GIT_OBJECT_DIRECTORY"])
    env = git_ops._git_env()
    for key in locations:
        env.pop(key, None)
    reader = {**env, "GIT_OBJECT_DIRECTORY": str(store)}
    git = git_ops._git_binary()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def missing(oids: bytes) -> bytes:
        rc, out, err = git_ops._run_git(
            repo,
            ["cat-file", "--batch-check=%(objectname)"],
            env=env,
            input_data=oids,
        )
        if rc != 0:
            raise CoderError(
                f"Cannot promote thread objects: {os.fsdecode(err)[:500]}",
                reason="thread_objects_not_absorbed",
            )
        rows = out.splitlines()
        if len(rows) != len(oids.splitlines()):
            raise CoderError("Incomplete Git object check", reason="thread_objects_not_absorbed")
        return b"".join(
            oid + b"\n" for oid, row in zip(oids.splitlines(), rows, strict=True) if row != oid
        )

    try:
        rc, objects, err = git_ops._run_git(
            repo,
            ["cat-file", "--batch-all-objects", "--batch-check=%(objectname)"],
            env=reader,
        )
        if rc != 0:
            raise CoderError(
                f"Cannot promote thread objects: {os.fsdecode(err)[:500]}",
                reason="thread_objects_not_absorbed",
            )
        if not objects or not (objects := missing(objects)):
            return
        if git_ops.is_read_only_git_cancelled():
            raise CoderError("Server is shutting down.", reason="server_shutting_down")
        # Once promotion writes begin, never interrupt them under a read-only cancel scope.
        with git_ops.read_only_git_cancel_scope(None):
            # Disable delta reuse so the shared store never needs the private store to decode a pack.
            with TemporaryFile(dir=store.parent.parent.parent) as pack:
                subprocess.run(
                    [git, "pack-objects", "--stdout", "--no-reuse-delta", "-q"],
                    cwd=repo,
                    env=reader,
                    input=objects,
                    stdout=pack,
                    stderr=subprocess.PIPE,
                    timeout=300,
                    creationflags=creationflags,
                    check=True,
                )
                pack.seek(0)
                subprocess.run(
                    [git, "unpack-objects", "-q"],
                    cwd=repo,
                    env=env,
                    stdin=pack,
                    capture_output=True,
                    timeout=300,
                    creationflags=creationflags,
                    check=True,
                )
            if missing(objects):
                raise CoderError(
                    "Git could not verify promoted objects", reason="thread_objects_not_absorbed"
                )
    except subprocess.SubprocessError as exc:
        detail = (
            os.fsdecode(exc.stderr or b"")
            if isinstance(exc, subprocess.CalledProcessError)
            else str(exc)
        )
        raise CoderError(
            f"Cannot promote thread objects: {detail[:500]}", reason="thread_objects_not_absorbed"
        ) from exc
