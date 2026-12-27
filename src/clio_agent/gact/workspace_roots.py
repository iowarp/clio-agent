"""Workspace root identity: one workspace per filesystem root (gact-tui#219).

Two workspace records over the same folder look like separate workspaces in the
UI while sharing file access and, by default, the same ``<root>/.clio`` runtime
storage. The store refuses that on create and on a root change; this module
decides when two roots are the same folder.

Roots are compared on the server's own filesystem, where
:func:`~clio_agent.gact.routes.workspace_root_materialization.materialize_workspace_root`
creates them. ``~``, ``..``, trailing separators and symlinks are resolved, and
the device and file ID cover filesystem aliases. The stored root keeps
the spelling the user gave; only the comparison is canonical.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from clio_agent.gact.workspaces import Workspace

GRANTED_ROOTS_CONFIG_KEY = "granted_write_roots"


class WorkspaceRootConflict(ValueError):
    """Raised when a root is already pinned by another workspace.

    Attributes:
        root_path: The root the caller asked for, as given.
        existing: The workspace that already pins that folder.
    """

    def __init__(self, root_path: str, existing: Workspace) -> None:
        super().__init__(
            f"workspace root {root_path!r} is already the root of workspace {existing.id}"
        )
        self.root_path = root_path
        self.existing = existing


def canonical_root(root_path: str) -> str:
    """Return the comparison key for a workspace root, or ``""`` for no root.

    Args:
        root_path: A root as stored or requested.

    Returns:
        The absolute, symlink-resolved, case-normalized path.
    """

    raw = root_path.strip()
    if not raw:
        return ""
    return os.path.normcase(os.path.realpath(os.path.expanduser(raw)))


def _root_identity(path: str) -> tuple[int, int] | str:
    """Use samefile's identity when available, including for Windows 8.3 names."""
    resolved = os.path.realpath(os.path.expanduser(path))
    try:
        info = os.stat(resolved)
    except OSError:
        # A moved or offline directory can only be compared by its path.
        return os.path.normcase(resolved)
    return (info.st_dev, info.st_ino) if info.st_ino else os.path.normcase(resolved)


def same_root(left: str, right: str) -> bool:
    """Whether two roots name the same folder. An empty root matches nothing.

    Args:
        left: One root.
        right: The other root.

    Returns:
        True when both are non-empty and resolve to the same directory.
    """

    if not left.strip() or not right.strip():
        return False
    return left == right or _root_identity(left) == _root_identity(right)


def additional_roots(primary: str, paths: Sequence[str]) -> list[str]:
    """Keep the first spelling of each distinct grant, never the primary itself."""
    result: list[str] = []
    seen = {_root_identity(primary)} if primary.strip() and paths else set()
    for path in paths:
        if not path.strip():
            continue
        identity = _root_identity(path)
        if identity not in seen:
            seen.add(identity)
            result.append(path)
    return result
