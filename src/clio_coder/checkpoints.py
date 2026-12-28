"""Code thread checkpoints: working files -> staged tree -> original HEAD."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from clio_coder import git_ops, object_store
from clio_coder.types import CoderError

_CONFIG = (
    "user.name=CLIO checkpoint",
    "user.email=checkpoint@localhost",
    "core.fsmonitor=false",
    "core.autocrlf=false",
    "core.safecrlf=true",
    f"core.hooksPath={os.devnull}",
)
CHECKPOINT_ERRORS = (CoderError, OSError, ValueError, subprocess.SubprocessError)


def _git(root: Path, *args: str, index: str = "", data: bytes | None = None) -> str:
    config = [arg for opt in _CONFIG for arg in ("-c", opt)]
    env = git_ops._git_env()
    if index:
        env["GIT_INDEX_FILE"] = index
    result = subprocess.run(
        [git_ops._git_binary(), *config, *args],
        cwd=root,
        env=env,
        input=data,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise CoderError(
            f"Git {args[0]} failed: {os.fsdecode(result.stderr)[:500]}",
            reason="checkpoint_git_failed",
        )
    return os.fsdecode(result.stdout).rstrip("\n")


def _check_attrs(git: partial[str]) -> None:
    paths = os.fsencode(git("ls-files", "-co", "--exclude-standard", "-z"))
    for source in ((), ("--cached",)):
        values = git(
            "check-attr",
            *source,
            "--stdin",
            "-z",
            "filter",
            "working-tree-encoding",
            "ident",
            "eol",
            data=paths,
        )
        if any(v not in ("unspecified", "unset") for v in values.split("\0")[2::3]):
            raise CoderError(
                "Filtered files cannot be restored byte for byte", reason="checkpoint_filter"
            )


def _root(workspace: Mapping[str, Any]) -> Path:
    """Refuse shared, rebound or non-restorable checkouts before touching refs."""
    if not workspace.get("repo_root") or not workspace.get("worktree_path"):
        raise CoderError("This session needs its own Git worktree", reason="checkpoint_not_owned")
    root, repo = (Path(workspace[k]).resolve() for k in ("worktree_path", "repo_root"))
    object_store.object_environment(root, repo, branch=workspace["branch"])
    git = partial(_git, root)
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        root != Path.cwd().resolve()
        or root == repo
        or git(*common) != _git(repo, *common)
        or not any(
            w.path.resolve() == root and w.branch == workspace.get("branch")
            for w in git_ops._list_worktrees(repo)[1:]
        )
    ):
        raise CoderError(
            "The thread no longer owns this worktree", reason="checkpoint_binding_changed"
        )
    git_dir = Path(git("rev-parse", "--absolute-git-dir"))
    busy = "MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-apply rebase-merge sequencer index.lock"
    if any((git_dir / f).exists() for f in busy.split()):
        raise CoderError("Finish the current Git operation first", reason="checkpoint_git_busy")
    stage = ("diff", "--cached", "--name-only", "-z")
    if any(r and r[0] != "H" for r in git("ls-files", "-v", "-z").split("\0")) or git(
        *stage, "--ita-visible-in-index"
    ) != git(*stage, "--ita-invisible-in-index"):
        raise CoderError("Unsupported index entries", reason="checkpoint_index_unsupported")
    return root


def _capture(root: Path, ref: str) -> None:
    git = partial(_git, root)
    staged = git("write-tree")
    base = git("commit-tree", staged, "-p", "HEAD", "-m", "Staged files")
    with TemporaryDirectory(dir=Path(git("rev-parse", "--absolute-git-dir"))) as tmp:
        work = partial(git, index=str(Path(tmp) / "index"))
        work("read-tree", staged)
        _check_attrs(work)
        work("add", "-A", "--", ".")
        if any(r.startswith("160000 ") for r in work("ls-files", "--stage", "-z").split("\0")):
            raise CoderError(
                "Nested repositories need their own checkpoint", reason="checkpoint_submodule"
            )
        tip = git("commit-tree", work("write-tree"), "-p", base, "-m", "Working files")
    git("update-ref", ref, tip, "")


def _transition_snapshot(
    git: partial[str],
    source: str,
    destination: str,
    *,
    absent: str = "",
    head: tuple[str, str] | None = None,
) -> None:
    """Advance a per-worktree snapshot without deleting refs (which locks shared packed-refs)."""
    tip = git("rev-parse", "--verify", source)
    lines = [f"verify {source} {tip}"]
    if absent:
        lines.append(f"verify {absent} {'0' * len(tip)}")
    lines.append(f"create {destination} {tip}")
    if head is not None:
        lines.append(f"update HEAD {head[0]} {head[1]}")
    git("update-ref", "--stdin", data=("\n".join(lines) + "\n").encode())


def _prepare_restore(work: partial[str], current: str, target: str) -> None:
    """Check for collisions and refresh only the temporary index."""
    work("read-tree", target)
    _check_attrs(work)
    work("read-tree", current)
    outside = {Path(p) for p in work("ls-files", "-o", "--directory", "-z").split("\0") if p}
    added = {Path(p) for p in work("ls-tree", "-rz", "--name-only", target).split("\0") if p}
    if any(outside.intersection((p, *p.parents)) for p in added) or any(
        added.intersection(p.parents) for p in outside
    ):
        raise CoderError(
            "A file outside the checkpoint would be overwritten. Move it aside before retrying.",
            reason="checkpoint_file_collision",
        )
    work("update-index", "--refresh")


class Checkpoints:
    """Keep refs in this linked worktree's own namespace, not the shared refs directory."""

    def __init__(self, sid: str, workspace: Mapping[str, Any], command: tuple[str, ...]) -> None:
        self.prefix = f"refs/worktree/clio/{hashlib.sha256(sid.encode()).hexdigest()}/"
        self.workspace = workspace
        self.command = command

    def _fork(self, root: Path, source: str) -> dict[str, Any]:
        if (
            not self.command
            or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,79}", source)
            or ".." in source
        ):
            raise CoderError("No isolated local fx session", reason="checkpoint_no_native_session")
        home = Path(os.environ["FX_HOME"])
        env = {
            k: os.environ[k]
            for k in ("PATH", "SystemRoot", "TMPDIR", "TEMP", "TMP", "FX_HOME")
            if k in os.environ
        }
        guest = len(self.command) > 1
        if guest:
            env["WSLENV"] = "FX_HOME:TMPDIR:TEMP:TMP"
        else:
            env["HOME"] = str(home.parent)
        result = subprocess.run(
            [*self.command, "session", "fork", "--id", source, "--json"],
            cwd=root,
            env=env,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        row = json.loads(result.stdout)
        if not (
            isinstance(row, dict)
            and row.get("kind") == "session_fork"
            and row.get("source_id") == source
            and row.get("files_complete") is True
            and isinstance(row.get("fork_id"), str)
            and row["fork_id"] != source
            and re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,79}", row["fork_id"])
            and ".." not in row["fork_id"]
            and row.get("workspace_root")
            and (
                row["workspace_root"] == os.environ["CLIO_CODER_GUEST_CWD"]
                if guest
                else Path(row["workspace_root"]).resolve() == root
            )
            and type(row.get("history_turns")) is int
            and row["history_turns"] >= 1
        ):
            raise CoderError("Incomplete fx session fork", reason="checkpoint_incomplete")
        return {key: row[key] for key in ("fork_id", "history_turns")}

    def _pin(self) -> str:
        if not self.command:
            raise CoderError("No local engine", reason="checkpoint_no_native_session")
        binary, *guest_args = self.command
        if guest_args:
            return os.environ["CLIO_CODER_GUEST_PIN"]
        with Path(binary).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def capture(self, source: str) -> dict[str, Any]:
        """Preserve the files checkpoint even when native history forking is unavailable."""
        point: dict[str, Any] = {"ready": False, "files": False, "summary": bool(self.command)}
        try:
            root = _root(self.workspace)
            identity = uuid4().hex
            _capture(root, self.prefix + identity)
            point.update(id=identity, files=True)
            point.update(self._fork(root, source), pin=self._pin(), ready=True)
        except CHECKPOINT_ERRORS as exc:
            point.update(reason=getattr(exc, "reason", "checkpoint_io_failed"), detail=str(exc))
        return point

    def clone(self, point: Mapping[str, Any]) -> str:
        """Never advance a saved engine checkpoint itself."""
        if not point.get("ready") or point.get("pin") != self._pin():
            raise CoderError("Incompatible checkpoint", reason="checkpoint_incompatible")
        clone = self._fork(_root(self.workspace), str(point.get("fork_id") or ""))
        if clone["history_turns"] != point.get("history_turns"):
            raise CoderError(
                "Native history no longer matches", reason="checkpoint_history_changed"
            )
        return clone["fork_id"]

    def snapshot(self) -> str:
        """Capture the pre-rewind checkout before the host commits its recovery intent."""
        identity = uuid4().hex
        _capture(_root(self.workspace), self.prefix + identity + "-prepared")
        return identity

    def restore(self, point: Mapping[str, Any], before: str, *, recovering: bool = False) -> str:
        """Retain a rollback ref before replacing the files and the index."""
        identity = str(point.get("id") or "")
        if not point.get("files") or not all(
            re.fullmatch(r"[0-9a-f]{32}", key) for key in (identity, before)
        ):
            raise CoderError("Invalid checkpoint", reason="checkpoint_invalid_ref")
        git = partial(_git, _root(self.workspace))
        current, target = self.prefix + before, self.prefix + identity
        # An ACP reply can be lost even for a pre-write refusal. On recovery, retire
        # that unused snapshot without overwriting newer edits, including on retry.
        prepared, retired = target + "-prepared", target + "-retired"
        refs = set(
            git("for-each-ref", "--format=%(refname)", target, prepared, retired).splitlines()
        )
        if retired in refs:
            return before
        if prepared in refs and target not in refs:
            _transition_snapshot(git, prepared, retired, absent=target)
            return before
        git("rev-parse", "--verify", f"{target}^^")
        pending = current + "-prepared"
        expected_head = git("rev-parse", "--verify", f"{pending}^^")
        write_started = False
        try:
            with TemporaryDirectory(dir=Path(git("rev-parse", "--absolute-git-dir"))) as tmp:
                work = partial(git, index=str(Path(tmp) / "index"))
                _prepare_restore(work, pending, target)
                # The snapshot's first parent holds the real index, not the working files.
                staged_changes = git(
                    "diff-index",
                    "--cached",
                    "--name-only",
                    "-z",
                    "--ignore-submodules=none",
                    f"{pending}^",
                    "--",
                )
                if staged_changes or git("rev-parse", "--verify", "HEAD") != expected_head:
                    raise CoderError(
                        "The Git index or HEAD changed during rewind. Review before retrying.",
                        reason="checkpoint_checkout_changed",
                    )
                # Publish recovery intent before read-tree -u can change even one file.
                _transition_snapshot(git, pending, current, absent=current + "-retired")
                write_started = True
                work("read-tree", "-m", "-u", current, target)
            git("read-tree", f"{target}^")
            restored_head = git("rev-parse", f"{target}^^")
            if recovering:
                # A lost acknowledgement must not replay a completed recovery over new edits.
                _transition_snapshot(git, target, retired, head=(restored_head, expected_head))
            else:
                git("update-ref", "HEAD", restored_head, expected_head)
        except CHECKPOINT_ERRORS as exc:
            if not write_started:
                raise
            raise CoderError(
                f"Restore failed; recovery checkpoint {before}: {exc}",
                reason="checkpoint_restore_failed",
                recovery_id=before,
            ) from exc
        return before
