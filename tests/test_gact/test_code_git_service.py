"""Deterministic unit and integration tests for ``clio_agent.gact.code_git``."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from clio_agent.gact.code_git import (
    CodeGitError,
    absorb_thread_objects,
    bind_workspace_folder,
    commit_fence,
    commit_worktree,
    create_pull_request,
    create_worktree,
    inspect_repo,
    land_branch,
    push_branch,
    remove_worktree,
    resolve_repo_root,
    retire_thread,
    revert_files,
    worktree_diff,
    worktree_status,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init")
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.com")
    (repo_dir / "README.md").write_text("# Demo\ninitial line\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def greet() -> str:\n    return 'hello'\n", encoding="utf-8")
    sub = repo_dir / "pkg"
    sub.mkdir()
    (sub / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir.resolve()


def test_resolve_repo_root_and_inspect_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # tmp_path sits inside the checkout under the root conftest; stop git there.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    repo = _init_repo(tmp_path / "repo")
    nested = repo / "pkg"
    non_git = tmp_path / "not-a-repo"
    non_git.mkdir()

    assert resolve_repo_root(repo) == repo
    assert resolve_repo_root(nested) == repo
    assert resolve_repo_root(nested / "mod.py") == repo

    with pytest.raises(CodeGitError) as exc_info:
        resolve_repo_root(non_git)
    assert exc_info.value.reason == "not_a_git_repo"

    with pytest.raises(CodeGitError) as inspect_exc:
        inspect_repo(non_git)
    assert inspect_exc.value.reason == "not_a_git_repo"

    info = inspect_repo(nested)
    assert info.repo_root == repo
    assert len(info.head_commit) == 40
    assert info.branch in info.branches
    assert info.dirty is False
    assert len(info.worktrees) == 1
    assert info.worktrees[0].path == repo

    (repo / "README.md").write_text("# Demo\nmodified\n", encoding="utf-8")
    dirty_info = inspect_repo(repo)
    assert dirty_info.dirty is True


def test_a_worktree_whose_repository_moved_names_the_repository(tmp_path: Path) -> None:
    """A thread's worktree is there; the repository it belongs to is what went away."""
    repo = _init_repo(tmp_path / "repo")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/moved").worktree_path
    repo.rename(tmp_path / "renamed")

    with pytest.raises(CodeGitError) as moved:
        resolve_repo_root(wt)
    assert moved.value.reason == "not_a_git_repo"
    assert moved.value.details["repository"] == str(repo)
    assert f"no longer at {repo}" in moved.value.message
    assert "Move it back" in moved.value.message


def test_a_repository_path_is_read_as_the_person_types_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _init_repo(tmp_path / "repo")

    assert resolve_repo_root(Path("~/repo")) == repo
    assert inspect_repo(Path(f"  {repo}/ \n")).repo_root == repo


@pytest.mark.parametrize("base_ref", [None, "main"])
def test_a_repository_without_commits_says_so(tmp_path: Path, base_ref: str | None) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    with pytest.raises(CodeGitError) as exc:
        create_worktree(repo, tmp_path / "worktrees", branch_name="w", base_ref=base_ref)
    assert exc.value.reason == "repo_has_no_commits"
    assert "first commit" in exc.value.message
    committed = _init_repo(tmp_path / "repo")
    with pytest.raises(CodeGitError) as bad:
        create_worktree(committed, tmp_path / "worktrees", branch_name="w", base_ref="nope")
    assert bad.value.reason == "invalid_base_ref"


def test_create_and_remove_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    wt_root = tmp_path / "worktrees"

    wt = create_worktree(repo, wt_root, branch_name="feat/test-branch")
    assert wt.repo_root == repo
    assert wt.branch == "feat/test-branch"
    assert wt.worktree_path.is_dir()
    assert wt.worktree_path.is_relative_to(wt_root.resolve())
    assert len(wt.base_commit) == 40

    info = inspect_repo(repo)
    assert len(info.worktrees) == 2
    assert "feat/test-branch" in info.branches

    with pytest.raises(CodeGitError) as bad_branch:
        create_worktree(repo, wt_root, branch_name="-invalid-branch")
    assert bad_branch.value.reason == "invalid_branch_name"

    with pytest.raises(CodeGitError) as bad_ref_format:
        create_worktree(repo, wt_root, branch_name="bad..branch")
    assert bad_ref_format.value.reason == "invalid_branch_name"

    with pytest.raises(CodeGitError) as traversal_exc:
        create_worktree(repo, wt_root, branch_name="feat/ok", slug="..")
    assert traversal_exc.value.reason == "invalid_worktree_path"

    with pytest.raises(CodeGitError) as main_rm_exc:
        remove_worktree(repo, repo, force=True)
    assert main_rm_exc.value.reason == "cannot_remove_main_worktree"

    remove_worktree(repo, wt.worktree_path, force=True, delete_branch=True)
    assert not wt.worktree_path.exists()
    after = inspect_repo(repo)
    assert len(after.worktrees) == 1
    assert "feat/test-branch" not in after.branches


def test_worktree_status_and_diff_captures_edits_and_truncation(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/diff-check")

    # Tracked unstaged edit
    (wt.worktree_path / "app.py").write_text(
        "def greet() -> str:\n    return 'hi there'\n",
        encoding="utf-8",
    )
    # Shell edit to tracked file
    subprocess.run(
        ["sh", "-c", "printf 'shell line\\n' >> README.md"],
        cwd=wt.worktree_path,
        check=True,
    )
    # Staged edit
    (wt.worktree_path / "pkg" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")
    _git(wt.worktree_path, "add", "pkg/mod.py")
    # Untracked text file
    (wt.worktree_path / "notes.txt").write_text("new untracked note\n", encoding="utf-8")
    # Untracked binary file (should not crash diff)
    (wt.worktree_path / "blob.bin").write_bytes(b"\x00\x01\x02\x03binary")

    # A file added in a commit is reported as added, not modified.
    (wt.worktree_path / "added.py").write_text("ADDED = 1\n", encoding="utf-8")
    _git(wt.worktree_path, "add", "added.py")
    _git(wt.worktree_path, "commit", "-qm", "add added.py", "--", "added.py")

    status = worktree_status(wt.worktree_path, base_commit=wt.base_commit)
    assert status.dirty is True
    assert status.branch == "feat/diff-check"
    by_path = {f.path: f for f in status.files}
    assert set(by_path) >= {"app.py", "README.md", "pkg/mod.py", "notes.txt", "blob.bin"}
    assert by_path["app.py"].unstaged is True
    assert by_path["pkg/mod.py"].staged is True
    assert by_path["notes.txt"].untracked is True
    assert by_path["added.py"].status == "A"
    assert (by_path["notes.txt"].insertions, by_path["notes.txt"].deletions) == (1, 0)

    full_diff = worktree_diff(wt.worktree_path, base_commit=wt.base_commit)
    assert full_diff.truncated is False
    assert full_diff.total_bytes == len(full_diff.diff_text.encode("utf-8"))
    assert "hi there" in full_diff.diff_text
    assert "shell line" in full_diff.diff_text
    assert "VALUE = 42" in full_diff.diff_text
    assert "new untracked note" in full_diff.diff_text
    assert "blob.bin" not in full_diff.diff_text

    small_diff = worktree_diff(wt.worktree_path, base_commit=wt.base_commit, max_bytes=32)
    assert small_diff.truncated is True
    assert small_diff.total_bytes > 32
    assert len(small_diff.diff_text.encode("utf-8")) <= 32


def test_files_in_a_new_directory_read_one_by_one(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/new-dir")
    new_dir = wt.worktree_path / "src" / "feature"
    new_dir.mkdir(parents=True)
    (new_dir / "a.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
    (new_dir / "b.py").write_text("C = 3", encoding="utf-8")

    status = worktree_status(wt.worktree_path, base_commit=wt.base_commit)
    counts = {f.path: (f.insertions, f.deletions) for f in status.files if f.untracked}
    assert counts == {"src/feature/a.py": (2, 0), "src/feature/b.py": (1, 0)}

    one = worktree_diff(wt.worktree_path, base_commit=wt.base_commit, path="src/feature/a.py")
    assert "+B = 2" in one.diff_text
    assert "C = 3" not in one.diff_text
    # Engines name the file by its absolute path inside the worktree.
    absolute = str(wt.worktree_path / "src/feature/a.py")
    by_abs = worktree_diff(wt.worktree_path, base_commit=wt.base_commit, path=absolute)
    assert by_abs.diff_text == one.diff_text
    assert revert_files(wt.worktree_path, ["src/feature/b.py"]) == ["src/feature/b.py"]


def test_revert_files_and_path_validation(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/revert")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")

    # Reject traversal, absolute paths, and escaping symlinks
    with pytest.raises(CodeGitError) as trav_exc:
        revert_files(wt.worktree_path, ["../outside.txt"])
    assert trav_exc.value.reason == "invalid_path"

    with pytest.raises(CodeGitError) as abs_exc:
        revert_files(wt.worktree_path, [str(outside)])
    assert abs_exc.value.reason == "invalid_path"

    escape_link = wt.worktree_path / "escape_link.txt"
    escape_link.symlink_to(outside)
    with pytest.raises(CodeGitError) as sym_exc:
        revert_files(wt.worktree_path, ["escape_link.txt"])
    assert sym_exc.value.reason == "invalid_path"
    escape_link.unlink()

    # Revert specific tracked file
    orig_app = (wt.worktree_path / "app.py").read_text(encoding="utf-8")
    (wt.worktree_path / "app.py").write_text("broken\n", encoding="utf-8")
    (wt.worktree_path / "README.md").write_text("changed readme\n", encoding="utf-8")
    (wt.worktree_path / "temp.txt").write_text("untracked\n", encoding="utf-8")

    reverted_one = revert_files(wt.worktree_path, ["app.py"])
    assert reverted_one == ["app.py"]
    assert (wt.worktree_path / "app.py").read_text(encoding="utf-8") == orig_app
    assert (wt.worktree_path / "README.md").read_text(encoding="utf-8") == "changed readme\n"

    # Remove specific untracked file
    reverted_untracked = revert_files(wt.worktree_path, ["temp.txt"])
    assert reverted_untracked == ["temp.txt"]
    assert not (wt.worktree_path / "temp.txt").exists()

    # Revert all tracked files when paths=None (leaves untracked intact)
    (wt.worktree_path / "app.py").write_text("again\n", encoding="utf-8")
    (wt.worktree_path / "keep_untracked.txt").write_text("keep\n", encoding="utf-8")
    reverted_all = revert_files(wt.worktree_path, None)
    assert set(reverted_all) == {"app.py", "README.md"}
    assert (wt.worktree_path / "app.py").read_text(encoding="utf-8") == orig_app
    assert (wt.worktree_path / "keep_untracked.txt").exists()


def _commit_file(cwd: Path, name: str, text: str, message: str) -> None:
    (cwd / name).write_text(text, encoding="utf-8")
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-m", message)


def test_land_branch_squashes_the_thread_into_one_commit(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/land")
    wt_dir = wt.worktree_path

    assert land_branch(wt_dir, base_branch=base).outcome == "up_to_date"

    (wt_dir / "app.py").write_text("print('wip')\n", encoding="utf-8")
    with pytest.raises(CodeGitError) as dirty:
        land_branch(wt_dir, base_branch=base)
    assert dirty.value.reason == "uncommitted_changes"
    commit_worktree(wt_dir, message="thread change")
    _commit_file(wt_dir, "pkg/mod.py", "VALUE = 2\n", "thread module change")
    _commit_file(repo, "README.md", "# Demo\nbase moved\n", "base change")

    # Diverged history lands as one commit whose message summarises the thread, and the
    # base checkout's files move with it.
    res = land_branch(wt_dir, base_branch=base, title="Greet in prints")
    assert (res.outcome, res.landed, res.updated_checkout) == ("squashed", True, str(repo))
    assert _git(repo, "log", "-1", "--format=%P") == res.base_before
    subject, _, body = _git(repo, "log", "-1", "--format=%B").partition("\n\n")
    assert subject == "Greet in prints"
    assert "app.py" in body and "pkg/mod.py" in body and "2 files changed" in body
    assert "- thread change\n- thread module change" in body
    assert (repo / "pkg/mod.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    # The thread continues from what landed, so nothing is left unlanded.
    assert res.thread_head == res.base_after == _git(wt_dir, "rev-parse", "HEAD")
    assert land_branch(wt_dir, base_branch=base).outcome == "up_to_date"
    assert retire_thread(
        {
            "repo_root": str(repo),
            "worktree_path": str(wt_dir),
            "branch": wt.branch,
            "base_branch": base,
            "owns_worktree": True,
        }
    ).branch_deleted


def test_land_branch_keeps_a_single_commits_subject(tmp_path: Path) -> None:
    """One commit lands under the subject its author wrote, not the thread title."""
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt_dir = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/one").worktree_path
    _commit_file(wt_dir, "app.py", "print('sum')\n", "fix: make add() add")

    res = land_branch(wt_dir, base_branch=base, title="The test fails. Fix it")
    assert res.outcome == "squashed"
    subject, _, body = _git(repo, "log", "-1", "--format=%B").partition("\n\n")
    assert subject == "fix: make add() add"
    assert "app.py" in body and "Commits on" not in body


def test_land_branch_auto_fast_forwards_merges_and_reports_conflicts(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt_dir = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/auto").worktree_path

    _commit_file(wt_dir, "app.py", "print('wip')\n", "thread change")
    ff = land_branch(wt_dir, base_branch=base, strategy="auto")
    assert (ff.outcome, ff.updated_checkout) == ("fast_forward", str(repo))
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('wip')\n"

    _commit_file(repo, "README.md", "# Demo\nbase moved\n", "base change")
    _commit_file(wt_dir, "pkg/mod.py", "VALUE = 2\n", "thread module change")
    merged = land_branch(wt_dir, base_branch=base, strategy="auto", message="land the module")
    assert merged.outcome == "merged"
    assert _git(repo, "log", "-1", "--format=%s") == "land the module"
    assert len(_git(repo, "log", "-1", "--format=%P").split()) == 2

    # A conflicting edit is reported and nothing moves.
    _commit_file(repo, "app.py", "print('base')\n", "base edit")
    _commit_file(wt_dir, "app.py", "print('thread')\n", "thread edit")
    before = _git(repo, "rev-parse", base)
    conflict = land_branch(wt_dir, base_branch=base)
    assert (conflict.outcome, conflict.landed, conflict.conflicts) == (
        "conflicts",
        False,
        ["app.py"],
    )
    assert any("CONFLICT" in line for line in conflict.messages)
    assert _git(repo, "rev-parse", base) == before
    assert land_branch(wt_dir, base_branch=base, strategy="ff_only").outcome == "not_fast_forward"


def test_land_branch_without_a_base_checkout_updates_the_ref(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/ref")
    _git(repo, "checkout", "--detach")
    _commit_file(repo, "README.md", "# Demo\nbase moved\n", "detached base change")
    _git(repo, "branch", "-f", base, "HEAD")
    _commit_file(wt.worktree_path, "app.py", "print('ref')\n", "thread change")

    res = land_branch(wt.worktree_path, base_branch=base)
    assert (res.outcome, res.updated_checkout) == ("squashed", "")
    assert _git(repo, "show", f"{base}:app.py") == "print('ref')"
    with pytest.raises(CodeGitError) as unknown:
        land_branch(wt.worktree_path, base_branch="no-such-branch")
    assert unknown.value.reason == "unknown_base_branch"


@pytest.mark.parametrize("checked_out", [True, False])
def test_a_base_that_moves_while_landing_is_said_so_and_lands_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checked_out: bool
) -> None:
    """Another thread landing at the same moment is not the checkout's uncommitted changes."""
    from clio_agent.gact.code_git import landing

    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/race")
    if not checked_out:
        _git(repo, "checkout", "--detach")
    _commit_file(wt.worktree_path, "app.py", "print('race')\n", "thread change")

    def other_land(_cwd: Path) -> None:
        _commit_file(repo, "other.txt", "other\n", "another thread landed")
        if not checked_out:
            _git(repo, "branch", "-f", base, "HEAD")

    monkeypatch.setattr(landing, "require_git_identity", other_land)
    with pytest.raises(CodeGitError) as moved:
        land_branch(wt.worktree_path, base_branch=base)
    assert moved.value.reason == "base_moved"
    assert _git(repo, "log", "-1", "--format=%s", base) == "another thread landed"
    assert _git(repo, "status", "--porcelain") == ""

    monkeypatch.undo()
    res = land_branch(wt.worktree_path, base_branch=base)
    assert res.outcome == "squashed"
    assert _git(repo, "show", f"{base}:app.py") == "print('race')"
    assert _git(repo, "show", f"{base}:other.txt") == "other"


def test_retire_thread_refuses_to_lose_unlanded_work(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/retire")
    code = {
        "repo_root": str(repo),
        "worktree_path": str(wt.worktree_path),
        "branch": wt.branch,
        "base_branch": base,
        "owns_worktree": True,
    }
    _commit_file(wt.worktree_path, "app.py", "print('kept')\n", "unlanded")
    (wt.worktree_path / "notes.txt").write_text("draft\n", encoding="utf-8")

    with pytest.raises(CodeGitError) as refused:
        retire_thread(code)
    assert refused.value.reason == "unlanded_work"
    assert refused.value.details["uncommitted"] == ["notes.txt"]
    assert [c["subject"] for c in refused.value.details["commits"]] == ["unlanded"]

    # Keeping the branch only guards the uncommitted file.
    (wt.worktree_path / "notes.txt").unlink()
    kept_branch = retire_thread(code, delete_branch=False)
    assert (kept_branch.worktree_removed, kept_branch.branch_deleted) == (True, False)
    assert not wt.worktree_path.exists()
    assert _git(repo, "branch", "--list", wt.branch)

    assert retire_thread(code, discard=True).branch_deleted is True
    assert not _git(repo, "branch", "--list", wt.branch)
    assert retire_thread({**code, "owns_worktree": False}).kept_reason == "not_owned"


def test_commit_worktree_and_push_branch(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    bare_remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(bare_remote))
    _git(repo, "remote", "add", "origin", str(bare_remote))

    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/push-me")

    with pytest.raises(CodeGitError) as empty_msg:
        commit_worktree(wt.worktree_path, message="   ")
    assert empty_msg.value.reason == "empty_commit_message"

    with pytest.raises(CodeGitError) as clean_exc:
        commit_worktree(wt.worktree_path, message="nothing here")
    assert clean_exc.value.reason == "nothing_to_commit"

    (wt.worktree_path / "app.py").write_text("print('pushed')\n", encoding="utf-8")
    commit_res = commit_worktree(wt.worktree_path, message="update app")
    assert len(commit_res.commit_sha) == 40
    assert commit_res.branch == "feat/push-me"
    assert commit_res.message == "update app"
    assert commit_res.files_changed == ["app.py"]

    push_res = push_branch(wt.worktree_path, remote="origin")
    assert push_res.remote == "origin"
    assert push_res.branch == "feat/push-me"
    remote_sha = _git(
        tmp_path, "--git-dir", str(bare_remote), "rev-parse", "refs/heads/feat/push-me"
    )
    assert remote_sha == commit_res.commit_sha


def test_create_pull_request_names_why_gh_cannot_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/pr")
    publish = "clio_agent.gact.code_git.publish"

    def cause() -> str:
        with pytest.raises(CodeGitError) as exc:
            create_pull_request(wt.worktree_path, title="Add feature")
        assert exc.value.reason == "gh_unavailable"
        return exc.value.details["cause"]

    which = shutil.which  # git is still resolved through it: only gh is stubbed
    monkeypatch.setattr(
        f"{publish}.shutil.which", lambda name, **kw: None if name == "gh" else which(name, **kw)
    )
    assert cause() == "not_installed"
    monkeypatch.setattr(
        f"{publish}.shutil.which",
        lambda name, **kw: "/usr/bin/gh" if name == "gh" else which(name, **kw),
    )
    assert cause() == "remote_not_hosted"

    _git(repo, "remote", "set-url", "origin", "https://github.com/org/repo.git")
    calls: list[list[str]] = []

    def fake_gh(_bin: str, args: list[str], _cwd: Path) -> subprocess.CompletedProcess[bytes]:
        calls.append(list(args))
        if args[0] == "auth" and len(calls) == 1:
            return subprocess.CompletedProcess(args, 1, b"", b"not logged in")
        out = b"https://github.com/org/repo/pull/42\n" if args[0] == "pr" else b""
        return subprocess.CompletedProcess(args, 0, out, b"")

    monkeypatch.setattr(f"{publish}._run_gh", fake_gh)
    assert cause() == "not_authenticated"
    pr = create_pull_request(
        wt.worktree_path, title="Add feature", body="Details", base="main", draft=True
    )
    assert (pr.url, pr.base, pr.draft) == ("https://github.com/org/repo/pull/42", "main", True)
    assert calls[-1][:2] == ["pr", "create"] and "--head" in calls[-1]


def test_commit_fence_grants_only_the_thread_branch_and_its_own_object_store(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    git = repo / ".git"
    own, shared, top = (tmp_path / name for name in ("own", "shared", "top"))
    _git(repo, "worktree", "add", "-b", "clio/code-1/work", str(own))
    _git(repo, "worktree", "add", "-b", "clio/code-2", str(shared))
    _git(repo, "branch", "clio/code-3")
    _git(repo, "worktree", "add", "-b", "feature", str(top))
    _git(repo, "pack-refs", "--all")
    fence = commit_fence(own)
    ref_dir = "refs/heads/clio/code-1"
    assert fence.roots == [git / "worktrees/own", git / ref_dir, git / "logs" / ref_dir]
    assert all(root.is_dir() for root in fence.roots)
    assert fence.env == {
        "GIT_OBJECT_DIRECTORY": str(git / "worktrees/own/objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(git / "objects"),
    }
    # A ref directory another branch lives in (packed or loose) is never granted.
    assert commit_fence(shared).roots == [git / "worktrees/shared"]
    assert commit_fence(top).roots == [git / "worktrees/top"]
    assert commit_fence(repo).roots == [] and commit_fence(repo).env == {}


def test_a_delegated_branch_name_stays_committable_beside_a_sibling(tmp_path: Path) -> None:
    from clio_agent.gact.acp.task_setup import thread_branch

    repo = _init_repo(tmp_path / "repo")
    _git(repo, "branch", "feat/cli-version")
    wt = create_worktree(repo, tmp_path / "wts", branch_name=thread_branch("feat/cli-verbose"))
    assert wt.branch.startswith("clio/code-") and wt.branch.endswith("/feat-cli-verbose")
    ref_dir = Path("refs/heads") / wt.branch.rsplit("/", 1)[0]
    assert repo / ".git" / ref_dir in commit_fence(wt.worktree_path).roots
    assert thread_branch("  ").endswith("/work")


def test_a_fenced_commit_lands_after_clio_absorbs_the_thread_objects(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "clio/code-1/work", str(wt))
    fence = commit_fence(wt)
    (wt / "app.py").write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    env = {**os.environ, **fence.env}
    for args in (["add", "-A"], ["commit", "-qm", "engine"]):
        subprocess.run(["git", *args], cwd=wt, env=env, check=True, capture_output=True)
    head = _git(wt, "rev-parse", "HEAD")
    shared = repo / ".git/objects"
    missing = subprocess.run(
        ["git", "cat-file", "-e", head], cwd=repo, capture_output=True, check=False
    )
    assert missing.returncode != 0, "the engine's commit must not be written to the shared store"
    assert worktree_status(wt).files == []  # CLIO reads the thread store before absorbing

    assert absorb_thread_objects(wt) == 3  # commit, tree, blob
    assert absorb_thread_objects(wt) == 0
    _git(repo, "cat-file", "-e", head)
    _git(repo, "fsck", "--strict")
    assert not any(p.is_file() for p in Path(fence.env["GIT_OBJECT_DIRECTORY"]).rglob("*"))
    assert shared.is_dir()
    landed = land_branch(wt, base_branch=_git(repo, "symbolic-ref", "--short", "HEAD"))
    assert landed.outcome == "squashed"


def test_bind_workspace_folder_binds_only_a_repository_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    repo = _init_repo(tmp_path / "repo")
    kw = {"create": True, "branch_name": "clio/code-1", "base_ref": None}
    bound = bind_workspace_folder(repo, tmp_path / "wt", **kw)
    assert bound["repo_root"] == str(repo) and bound["base_branch"] == _git(
        repo, "branch", "--show-current"
    )
    # A nested folder, even one holding an empty .git decoy, never binds the enclosing repo.
    decoy = repo / "pkg" / "work"
    (decoy / ".git").mkdir(parents=True)
    for folder in (repo / "pkg", decoy):
        with pytest.raises(CodeGitError) as exc:
            bind_workspace_folder(folder, tmp_path / "wt", **kw)
        assert exc.value.reason == "workspace_inside_repository"
        assert exc.value.details["repo_root"] == str(repo)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert bind_workspace_folder(plain, tmp_path / "wt", **kw)["worktree_path"] == str(
        plain.resolve()
    )


def test_a_commit_a_hook_refuses_says_what_the_hook_said(tmp_path: Path) -> None:
    """A pre-commit hook rejecting the commit is the repository speaking, not a server fault."""
    from clio_agent.gact.routes.code_git import _CODE_GIT_STATUS_MAP

    repo = _init_repo(tmp_path / "repo")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'calc.py:1:1 E999 lint failed'\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/hook")
    (wt.worktree_path / "app.py").write_text("print('hook')\n", encoding="utf-8")

    with pytest.raises(CodeGitError) as refused:
        commit_worktree(wt.worktree_path, message="hooked")
    assert refused.value.reason == "commit_failed"
    assert "calc.py:1:1 E999 lint failed" in refused.value.message
    assert _CODE_GIT_STATUS_MAP["commit_failed"] == 409


def test_commit_and_land_without_a_git_identity_say_how_to_set_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    base = _git(repo, "branch", "--show-current")
    wt = create_worktree(repo, tmp_path / "worktrees", branch_name="feat/who")
    (wt.worktree_path / "app.py").write_text("print('who')\n", encoding="utf-8")
    # A fresh machine: no identity anywhere, and git may not guess one.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    ident = {
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    for name in [*ident, "EMAIL"]:
        monkeypatch.delenv(name, raising=False)
    _git(repo, "config", "--unset", "user.name")
    _git(repo, "config", "--unset", "user.email")
    _git(repo, "config", "user.useConfigOnly", "true")

    with pytest.raises(CodeGitError) as commit:
        commit_worktree(wt.worktree_path, message="who am i")
    assert commit.value.reason == "git_identity_missing"
    assert 'git config --global user.email "you@example.com"' in commit.value.message
    assert _git(wt.worktree_path, "diff", "--cached", "--name-only") == ""

    for name, value in ident.items():
        monkeypatch.setenv(name, value)
    commit_worktree(wt.worktree_path, message="thread change")
    for name in ident:
        monkeypatch.delenv(name)
    before = _git(repo, "rev-parse", base)

    with pytest.raises(CodeGitError) as land:
        land_branch(wt.worktree_path, base_branch=base)
    assert land.value.reason == "git_identity_missing"
    assert _git(repo, "rev-parse", base) == before
