"""Uninstall's Code cleanup: fx, fx homes and Code worktrees go; repositories and branches stay."""

from __future__ import annotations

import subprocess
from pathlib import Path

from clio_agent.runtime.code_uninstall import clean_code_footprint


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.invalid")
    _git(path, "config", "user.name", "t")
    (path / "README").write_text("base\n")
    _git(path, "add", "README")
    _git(path, "commit", "-qm", "base")
    return path


def test_removes_clean_worktrees_and_fx_and_reports_unlanded_branches(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    home = tmp_path / "state"
    worktrees = home / "code-worktrees"
    landed = worktrees / "clio-code-aaaa1111"
    unlanded = worktrees / "clio-code-bbbb2222"
    dirty = worktrees / "clio-code-cccc3333"
    _git(repo, "worktree", "add", "-q", "-b", "clio/code-aaaa1111", str(landed))
    _git(repo, "worktree", "add", "-q", "-b", "clio/code-bbbb2222", str(unlanded))
    _git(repo, "worktree", "add", "-q", "-b", "clio/code-cccc3333", str(dirty))
    (unlanded / "work.txt").write_text("thread work\n")
    _git(unlanded, "add", "work.txt")
    _git(unlanded, "commit", "-qm", "thread work")
    (dirty / "README").write_text("uncommitted\n")
    fx_home = home / "fx" / "sessions_home" / "sess_1"
    fx_home.mkdir(parents=True)
    fx_cache = tmp_path / "cache" / "fx"
    (fx_cache / "0.0.18" / "linux-x86_64").mkdir(parents=True)
    (fx_cache / "0.0.18" / "linux-x86_64" / "fx").write_text("binary")

    report = clean_code_footprint([home], fx_cache=fx_cache)

    assert not landed.exists() and not unlanded.exists()
    assert dirty.is_dir() and any(str(dirty) in line for line in report.kept)
    assert not (home / "fx").exists() and not fx_cache.exists()
    assert repo.joinpath("README").read_text() == "base\n"
    branches = _git(repo, "branch", "--format=%(refname:short)").splitlines()
    assert {"main", "clio/code-aaaa1111", "clio/code-bbbb2222", "clio/code-cccc3333"} <= set(
        branches
    )
    assert report.unlanded == [f"clio/code-bbbb2222 in {repo}: 1 commit on no other branch"]
    worktree_list = _git(repo, "worktree", "list", "--porcelain")
    assert str(landed) not in worktree_list and str(dirty) in worktree_list


def test_nothing_to_clean_reports_nothing(tmp_path: Path) -> None:
    report = clean_code_footprint([tmp_path / "state"], fx_cache=tmp_path / "cache" / "fx")

    assert (report.removed, report.kept, report.unlanded) == ([], [], [])


def test_without_threads_only_the_fx_download_goes(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "repo")
    home = tmp_path / "state"
    worktree = home / "code-worktrees" / "clio-code-aaaa1111"
    _git(repo, "worktree", "add", "-q", "-b", "clio/code-aaaa1111", str(worktree))
    fx_home = home / "fx" / "sessions_home" / "sess_1"
    fx_home.mkdir(parents=True)
    fx_cache = tmp_path / "cache" / "fx"
    fx_cache.mkdir(parents=True)

    report = clean_code_footprint([home], fx_cache=fx_cache, threads=False)

    assert worktree.is_dir() and fx_home.is_dir() and not fx_cache.exists()
    assert report.removed == [f"fx download {fx_cache}"]
