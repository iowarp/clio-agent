"""The files of a Code thread's worktree: listed for `@` mentions and read for its viewer."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any

from clio_agent.gact.code_git.worktrees import CodeGitError, _run_git

#: Directories a folder thread (no git to ask) never lists: build output and dependencies.
_SKIPPED_DIRS = frozenset(
    {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target"}
)


def _git_files(root: Path) -> list[str] | None:
    """Tracked and untracked files git does not ignore, or ``None`` outside a repository."""
    rc, out, _ = _run_git(root, ["ls-files", "-co", "--exclude-standard", "-z"])
    if rc != 0:
        return None
    return sorted({name for name in out.decode("utf-8", "replace").split("\0") if name})


def _walked_files(root: Path, cap: int) -> list[str]:
    found: list[str] = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(name for name in names if name not in _SKIPPED_DIRS)
        for name in sorted(filenames):
            found.append((Path(directory) / name).relative_to(root).as_posix())
            if len(found) >= cap:
                return found
    return found


def list_worktree_files(root: Path, needle: str, limit: int) -> list[str]:
    """Paths relative to ``root`` whose path contains ``needle`` (any case), at most ``limit``."""
    if not root.is_dir():
        raise CodeGitError(
            "code_worktree_missing", f"The thread's folder is gone: {root}", {"path": str(root)}
        )
    paths = _git_files(root)
    if paths is None:
        paths = _walked_files(root, cap=limit * 50)
    folded = needle.strip().casefold()
    if folded:
        # Name matches first, then the rest of the path, each in path order.
        hits = [path for path in paths if folded in path.casefold()]
        hits.sort(key=lambda path: folded not in path.rsplit("/", 1)[-1].casefold())
        paths = hits
    return paths[:limit]


def worktree_reference(session_id: str, root: Path, rel: str) -> dict[str, Any]:
    """One worktree file as a composer reference row (the workspace reference shape)."""
    path = root / rel
    try:
        stat = path.stat()
        size, revision = stat.st_size, f"stat:{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        # Listed by git but not on disk (deleted in the worktree): still nameable.
        size, revision = 0, "missing"
    return {
        "kind": "workspace_file",
        "id": rel,
        "label": rel.rsplit("/", 1)[-1],
        "detail": f"{rel} ({size} bytes)",
        "media_type": mimetypes.guess_type(rel)[0] or "application/octet-stream",
        "revision": revision,
        "navigation": {"code_session_id": session_id, "path": rel},
    }


__all__ = ["list_worktree_files", "worktree_reference"]
