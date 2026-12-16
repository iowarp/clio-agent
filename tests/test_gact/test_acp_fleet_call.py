"""A CLIO tool called from a Code thread: worktree paths and task results at the fleet seam."""

from __future__ import annotations

import pytest

from clio_agent.gact.acp import fleet_call


def test_a_relative_path_is_the_worktrees(tmp_path):
    worktree, server = tmp_path / "wt", tmp_path / "workspace"
    worktree.mkdir(), server.mkdir()
    (worktree / "sample.h5").write_bytes(b"")
    (server / "shared.h5").write_bytes(b"")
    declared = {"_meta": {"ai.iowarp.clio/paths": {"out": {"machine": "local"}}}}

    args = {"path": "sample.h5", "other": "shared.h5", "out": "new.csv", "q": "two words"}
    resolved = fleet_call.in_worktree("t", args, declared, str(worktree), str(server))

    assert resolved == {
        "path": str(worktree / "sample.h5"),  # undeclared, only the worktree has it
        "other": "shared.h5",  # the server's own folder has it
        "out": str(worktree / "new.csv"),  # declared local, need not exist yet
        "q": "two words",
    }
    assert fleet_call.in_worktree("t", {"path": "/a/b"}, None, str(worktree), "") == {
        "path": "/a/b"
    }


def test_a_relative_path_escaping_worktree_is_refused(tmp_path):
    worktree, server = tmp_path / "wt", tmp_path / "workspace"
    worktree.mkdir(), server.mkdir()
    outside = tmp_path / "secret.h5"
    outside.write_bytes(b"")
    declared = {"_meta": {"ai.iowarp.clio/paths": {"out": {"machine": "local"}}}}

    with pytest.raises(PermissionError, match="fleet_path_escapes_worktree"):
        fleet_call.in_worktree("t", {"path": "../secret.h5"}, None, str(worktree), str(server))

    with pytest.raises(PermissionError, match="fleet_path_escapes_worktree"):
        fleet_call.in_worktree("t", {"out": "../escape.csv"}, declared, str(worktree), str(server))

    link = worktree / "link.h5"
    link.symlink_to(outside)
    with pytest.raises(PermissionError, match="fleet_path_escapes_worktree"):
        fleet_call.in_worktree("t", {"path": "link.h5"}, None, str(worktree), str(server))
