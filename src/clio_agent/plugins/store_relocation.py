"""A moved plugin store keeps loading its own snapshots (owner module).

``state.json`` and every pinned resolution (``resolved/<digest>.json``) record plugin
roots, skill, fragment and command files and MCP server arguments as absolute paths
into ``<store>/snapshots``. Moved with its configuration folder, the store still
named the old snapshots, so a moved home loaded its plugins (and ran their code) from
the old location.

The store's location is read from what it recorded: a marketplace snapshot is always
``<store>/snapshots/<market>/<digest>``. When that names another store directory,
:func:`relocate_plugin_store` rewrites every path under it in ``state.json`` and the
pinned resolutions (a resolution's digest leaves locations out, so pins stay valid)
and logs ``plugin_store_relocated``. Nothing under the old store is opened.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from filelock import FileLock

from clio_agent import path_relocation

PLUGIN_STORE_RELOCATED = "plugin_store_relocated"

_checked: set[str] = set()
_checked_lock = threading.Lock()


def _remove_placeholder(root: Path, owner: Path) -> None:
    """Windows cannot rename over even an empty directory. Never remove a tree."""
    if root.is_symlink() or root.is_junction():
        raise OSError(f"Refusing linked plugin store: {root}")
    if not root.exists():
        return
    marker = root / "owner.txt"
    entries = list(root.iterdir())
    if entries:
        if (
            entries != [marker]
            or marker.is_symlink()
            or not marker.is_file()
            or Path(marker.read_text(encoding="utf-8").strip()) != owner
        ):
            raise FileExistsError(f"Refusing to replace plugin store contents: {root}")
        marker.unlink()
    root.rmdir()


def adopt_short_store(previous: Path, root: Path, owner: Path) -> None:
    """Copy an older Windows short store once, leaving the original for rollback.

    Publish the complete store by rename before PluginStore opens it and rebases
    its snapshots and pinned resolutions. Never merge two installations.
    """

    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = {"state.lock", "sources"} if Path(directory) == previous else set()
        for name in set(names) - skipped:
            item = Path(directory) / name
            if item.is_symlink() or item.is_junction():
                raise OSError(f"Refusing linked plugin store entry: {item}")
        return skipped

    if previous.is_symlink() or previous.is_junction():
        raise OSError(f"Refusing linked plugin store: {previous}")
    root.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(previous / "state.lock")):
        if (root / "state.json").is_file():
            return
        if Path((previous / "owner.txt").read_text(encoding="utf-8").strip()) != owner:
            raise OSError(f"Plugin store {previous} does not belong to {owner}")
        with tempfile.TemporaryDirectory(dir=root.parent) as scratch:
            staged = Path(scratch) / "store"
            shutil.copytree(previous, staged, ignore=ignore)
            _remove_placeholder(root, owner)
            staged.rename(root)
    path_relocation.record(
        {"reason": "plugin_short_store_adopted", "from": str(previous), "to": str(root)}
    )


def recorded_store_root(state: dict[str, Any]) -> str | None:
    """The store directory ``state`` was written in, from its marketplace snapshots."""
    for entry in (state.get("marketplaces") or {}).values():
        snapshot = entry.get("snapshot") if isinstance(entry, dict) else None
        if not isinstance(snapshot, str) or not snapshot:
            continue
        pure: PurePath = PureWindowsPath(snapshot) if "\\" in snapshot else PurePosixPath(snapshot)
        if len(pure.parents) >= 3 and pure.parents[1].name == "snapshots":
            return str(pure.parents[2])
    return None


def _recorded_root(state_path: Path) -> str | None:
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # absent, or unreadable: the store reports that when it reads it
    return recorded_store_root(state) if isinstance(state, dict) else None


def relocate_plugin_store(root: Path, lock: Any) -> dict[str, Any] | None:
    """Point a moved store's recorded paths at ``root`` once per process; the record.

    Args:
        root: The store directory (``<config>/plugins`` or ``plugins.store_root``).
        lock: The store's file lock, held while its files are rewritten.

    Returns:
        The ``plugin_store_relocated`` record, or ``None`` when nothing moved.
    """
    key = str(root)
    with _checked_lock:
        if key in _checked:
            return None
        _checked.add(key)
    state_path = root / "state.json"
    old = _recorded_root(state_path)
    if old is None or old == str(root):
        return None  # the usual case: no lock taken
    from clio_agent.plugins.script_content import stored_files  # noqa: PLC0415 - import cycle

    with lock:
        old = _recorded_root(state_path)  # another process may have relocated it meanwhile
        if old is None or old == str(root):
            return None
        files = path_relocation.relocate_json_files(
            [state_path, *stored_files(root), *sorted((root / "resolved").glob("*.json"))],
            [(old, str(root))],
        )
    entry = {"reason": PLUGIN_STORE_RELOCATED, "from": old, "to": str(root), "files": len(files)}
    path_relocation.record(entry)
    return entry
