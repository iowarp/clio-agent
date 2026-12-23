"""Host-provisioned linked checkouts for ACP launchers without their own Git integration."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from uuid import uuid4

from clio_agent.gact.external_agents.types import ExternalAgentError


def create_worktree(
    source: str, root: str, *, branch_name: str | None, base_ref: str | None
) -> dict[str, str]:
    """Give the peer a fresh checkout, not write access to the repository's Git metadata."""
    cwd = Path(source).resolve(strict=True)

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode:
            raise ExternalAgentError(result.stderr.strip(), reason="worktree_create_failed")
        return result.stdout.strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != cwd:
        raise ExternalAgentError("Select a repository root", reason="worktree_repo_required")
    identifier = uuid4().hex
    branch = branch_name or f"clio/{identifier}"
    if branch.startswith("-"):
        raise ExternalAgentError("Invalid branch", reason="invalid_branch_name")
    git("check-ref-format", f"refs/heads/{branch}")
    base = base_ref or "HEAD"
    commit = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    target = Path(root) / identifier
    target.parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "-b", branch, "--", str(target), commit)
    return {
        "repo_root": str(cwd),
        "worktree_path": str(target),
        "branch": branch,
        "base_commit": commit,
        "base_ref": base,
    }
