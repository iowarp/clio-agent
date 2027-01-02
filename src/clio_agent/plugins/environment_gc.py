"""Remove the Python environments and npm packages that no version of a plugin uses any more.

An environment records the versions of its plugin that used it
(:mod:`clio_agent.plugins.installations`), each by the digest the caller gave. It is kept while
the plugin store still names one of them: in its state, in a script's content, or in the
resolution a conversation is pinned to, as a digest of a record or as the folder of a snapshot.

It runs where superseded snapshots are collected (:mod:`clio_agent.plugins.snapshot_gc`),
after them and under the same gate: no other CLIO process of this home is alive.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from filelock import FileLock

from clio_agent.plugins.environments import PluginEnvironments
from clio_agent.plugins.npm_packages import NpmPackages
from clio_agent.plugins.snapshot_gc import stored_strings

__all__ = ["collect_unused_environments"]


def collect_unused_environments(store_root: Path, *, dry_run: bool = False) -> list[dict[str, Any]]:
    """Remove them; the rows of :meth:`.Installations.collect`.

    Raises:
        OSError / ValueError: The plugin store could not be read, and nothing was removed, or
            a folder could not be deleted.
    """

    if not store_root.is_dir():
        kept: set[str] = set()
    else:
        with FileLock(str(store_root / "state.lock")):
            kept = {
                part for text in stored_strings(store_root) for part in re.split(r"[\\/]", text)
            }
    return [
        row
        for kind in (PluginEnvironments, NpmPackages)
        for row in kind().collect(kept, dry_run=dry_run)
    ]
