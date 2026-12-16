"""Remove what Code left on this computer when CLIO is uninstalled.

Code adds three things outside the install prefix: the fx binary CLIO downloaded
into its cache, one ``FX_HOME`` per Code thread under the instance home, and the
git worktrees it created for threads under ``<instance home>/code-worktrees``.
The uninstaller runs this before it removes the Python environment. The
worktrees and fx homes belong to the Code threads, so they go only with the
conversations (``--threads``, from ``--purge-data``); a kept thread finds its
folder again after a reinstall.

A worktree is removed through git, so a worktree with uncommitted changes is
kept and named instead. The person's repositories and every branch stay. A
``clio/code-*`` branch holding commits no other local branch has is reported,
because removing its worktree leaves that work reachable only by its name.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_CODE_BRANCH_PREFIX = "clio/code-"


@dataclass
class CodeCleanup:
    """What a cleanup pass removed, kept and found unlanded."""

    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    unlanded: list[str] = field(default_factory=list)


def instance_homes() -> list[Path]:
    """The folders a server on this install may have used as its Code instance home.

    A server's instance home is the folder of its sessions store, so that is the
    store override when one is set and the server state folder otherwise. The
    user state folder is the fallback the Code routes use without a store.
    """

    from clio_agent import paths  # noqa: PLC0415 - only the uninstaller needs it

    homes = [paths.server_state_dir(), paths.user_state_dir()]
    override = os.environ.get("CLIO_SESSIONS_PATH", "").strip()
    if override:
        homes.insert(0, Path(override).expanduser().parent)
    unique: list[Path] = []
    for home in homes:
        if home not in unique:
            unique.append(home)
    return unique


def fx_download_dir() -> Path:
    """Where CLIO keeps the fx binary it downloaded."""

    from clio_agent.gact.acp.fx_packaging import fx_cache_dir  # noqa: PLC0415

    return fx_cache_dir()


def _git(cwd: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    from clio_agent.runtime.git_executable import (  # noqa: PLC0415
        GitUnavailableError,
        git_timeout_s,
        resolve_git,
    )

    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="")
    try:
        git = resolve_git()
    except GitUnavailableError as exc:
        return subprocess.CompletedProcess(["git", *args], 127, "", str(exc))
    return subprocess.run(  # noqa: S603 - argv list, no shell
        git.command(*args),
        cwd=cwd,
        env=git.env(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=git_timeout_s(),
        check=False,
    )


def _owning_repository(worktree: Path) -> Path | None:
    """The main checkout a linked worktree belongs to, from its shared git folder."""

    result = _git(worktree, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    if result.returncode != 0:
        return None
    common = Path(result.stdout.strip())
    return common.parent if common.name == ".git" else common


def _unlanded_commits(repo: Path, branch: str) -> int:
    """How many commits on ``branch`` no other local branch contains."""

    result = _git(
        repo,
        [
            "rev-list",
            "--count",
            f"refs/heads/{branch}",
            "--not",
            f"--exclude={branch}",
            "--branches",
        ],
    )
    if result.returncode != 0:
        return 0
    try:
        return int(result.stdout.strip() or "0")
    except ValueError:
        return 0


def _code_branches(repo: Path) -> list[str]:
    result = _git(repo, ["for-each-ref", "--format=%(refname:short)", "refs/heads/clio/code-*"])
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.startswith(_CODE_BRANCH_PREFIX)]


def _remove_worktree(worktree: Path, report: CodeCleanup) -> Path | None:
    """Remove one Code worktree through git, keeping it when it holds changes."""

    repo = _owning_repository(worktree)
    if repo is None or not repo.is_dir():
        report.kept.append(
            f"{worktree} (not a git worktree any more; remove it by hand after review)"
        )
        return None
    result = _git(repo, ["worktree", "remove", str(worktree)])
    if result.returncode != 0:
        reason = (result.stderr.strip().splitlines() or ["git refused"])[-1]
        report.kept.append(f"{worktree} ({reason})")
        return repo
    report.removed.append(f"Code worktree {worktree} (of {repo})")
    return repo


def _remove_tree(path: Path, label: str, report: CodeCleanup) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
    else:
        shutil.rmtree(path)
    report.removed.append(f"{label} {path}")


def clean_code_footprint(
    homes: Iterable[Path] | None = None,
    fx_cache: Path | None = None,
    *,
    threads: bool = True,
) -> CodeCleanup:
    """Remove the fx download and, with ``threads``, the fx homes and Code worktrees."""

    report = CodeCleanup()
    repos: list[Path] = []
    for home in (homes if homes is not None else instance_homes()) if threads else ():
        worktree_root = home / "code-worktrees"
        if worktree_root.is_dir():
            for worktree in sorted(p for p in worktree_root.iterdir() if p.is_dir()):
                repo = _remove_worktree(worktree, report)
                if repo is not None and repo not in repos:
                    repos.append(repo)
            for repo in repos:
                _git(repo, ["worktree", "prune"])
            try:
                worktree_root.rmdir()
            except OSError:
                pass
        _remove_tree(home / "fx", "fx homes", report)
    _remove_tree(fx_cache if fx_cache is not None else fx_download_dir(), "fx download", report)
    for repo in repos:
        for branch in _code_branches(repo):
            count = _unlanded_commits(repo, branch)
            if count:
                plural = "commit" if count == 1 else "commits"
                report.unlanded.append(f"{branch} in {repo}: {count} {plural} on no other branch")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """Run the cleanup and print one line per removed, kept or unlanded item."""

    parser = argparse.ArgumentParser(prog="python -m clio_agent.runtime.code_uninstall")
    parser.add_argument(
        "--threads",
        action="store_true",
        help="also remove the Code threads' worktrees and fx homes",
    )
    args = parser.parse_args(argv)
    report = clean_code_footprint(threads=args.threads)
    for line in report.removed:
        print(f"removed {line}")
    for line in report.kept:
        print(f"kept {line}")
    for line in report.unlanded:
        print(f"unlanded {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
