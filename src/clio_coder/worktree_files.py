"""Worktree-fenced file enumeration for ``@`` references in ``clio_coder``."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any

from clio_coder.git_ops import _run_git
from clio_coder.types import CoderError

_SKIP_DIRS = {".git", ".clio-agent", "__pycache__", ".venv", "node_modules"}
_MAX_SCAN_ENTRIES = 10_000


def _collect_git_files(root: Path) -> list[str] | None:
    rc, out, _ = _run_git(root, ["ls-files", "-co", "--exclude-standard", "-z"])
    if rc != 0:
        return None
    paths: list[str] = []
    for raw in out.split(b"\x00"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="replace").replace("\\", "/").strip("/")
        if not rel or rel.startswith(".git/") or rel == ".git":
            continue
        paths.append(rel)
    return paths


def _collect_walk_files(root: Path) -> list[str]:
    resolved_root = root.resolve()
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIRS and not (Path(dirpath) / d).is_symlink()
        )
        base = Path(dirpath)
        for name in sorted(filenames):
            full = base / name
            if full.is_symlink():
                continue
            try:
                rel = full.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            found.append(rel)
            if len(found) >= _MAX_SCAN_ENTRIES:
                return found
    return found


def list_worktree_files(
    worktree_path: Path | str,
    *,
    query: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return bounded, ranked file entries strictly inside ``worktree_path``."""
    root = Path(str(worktree_path).strip()).expanduser()
    if not root.is_dir():
        raise CoderError(
            f"Worktree directory does not exist: {root}",
            reason="code_worktree_missing",
            path=str(root),
        )
    resolved_root = root.resolve()
    bounded = max(1, min(int(limit), 200))

    candidates = _collect_git_files(resolved_root)
    if candidates is None:
        candidates = _collect_walk_files(resolved_root)

    needle = str(query or "").strip().lower()
    if needle:
        name_hits: list[str] = []
        path_hits: list[str] = []
        for rel in candidates:
            lower = rel.lower()
            if needle not in lower:
                continue
            filename = lower.rsplit("/", 1)[-1]
            if needle in filename:
                name_hits.append(rel)
            else:
                path_hits.append(rel)
        ranked = sorted(name_hits) + sorted(path_hits)
    else:
        ranked = sorted(candidates)

    rows: list[dict[str, Any]] = []
    for rel in ranked:
        if len(rows) >= bounded:
            break
        full = resolved_root / Path(*rel.split("/"))
        if full.is_symlink():
            continue
        try:
            resolved = full.resolve()
            if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
                continue
            st = resolved.stat()
        except OSError:
            continue
        media_type, _ = mimetypes.guess_type(resolved.name)
        rows.append(
            {
                "path": rel,
                "name": resolved.name,
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "media_type": media_type or "application/octet-stream",
            }
        )
    return rows
