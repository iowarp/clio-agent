"""CLIO's private data: the one set no tool reads, fenced or not (owner module).

Tools read anywhere on the computer, except this set. It is derived from what the home
holds, not from a list of names: everything under CLIO's config, data and state roots,
minus what a tool legitimately runs from or works in:

* the runtime: CLIO's own interpreter and package, the cache root (MCP environments, the
  ParaView client, fleet venvs), the plugin store, installed services, connected-source
  copies (read-only) and the shared tool caches;
* the caller's own territory (``keep``): the conversation's workspace, its state and
  cache folders, its scratch and grants, or a fenced child's write and read roots.

What is left is the configuration (``config.yaml``, ``mcp.yaml``, ...), the sign-in data
(``data/copilot``), the state tree (traces, session stores) and every other
conversation's workspace and scratch. A read there is refused with the typed
:data:`REASON_PRIVATE_DATA`; it is never a folder the person can grant per call.

The OS fence (:func:`private_data_roots`, as Codex ``deny`` entries) and the file tools
(:func:`is_private`) apply the same rule, so a shell and ``fs_read_file`` get one answer.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from clio_agent.runtime.check_scope import once

#: Typed reason for a refused read of CLIO's private data (file tools and the fence).
REASON_PRIVATE_DATA = "clio_private_data"
#: A fence that cannot deny reads (Linux Landlock, the floor) records this, never silently.
REASON_PRIVATE_READ_UNENFORCED = "private_data_read_unenforced"
PRIVATE_DATA_MESSAGE = (
    "This is CLIO's private data (its settings, sign-in data, traces or another "
    "conversation's files); tools cannot read it, and it cannot be granted"
)


class PrivateDataError(PermissionError):
    """A read or write of CLIO's private data (:data:`REASON_PRIVATE_DATA`)."""

    reason = REASON_PRIVATE_DATA

    def __init__(self, path: Path) -> None:
        super().__init__(f"{PRIVATE_DATA_MESSAGE}: {path}")
        self.path = path


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def fence_private_keep(profile: str) -> tuple[Path, ...]:
    """What a fenced child of ``profile`` reads under the home beyond its write roots.

    A per-call child (a shell command, a kernel, a document tool) keeps what the file
    tools keep: the conversation's workspace, its state and cache, grants and scratch. A
    fleet server is shared by every conversation of its workspace, so it keeps only its
    own write territory.
    """
    if profile == "fleet":
        return ()
    from clio_agent.tools.file_policy import FileAccessPolicy  # noqa: PLC0415 - cycle

    policy = FileAccessPolicy.from_env()
    return (*policy.allowed_roots, *policy.write_roots)


def _role_roots() -> list[Path]:
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    try:
        roots = [paths.user_config_dir(), paths.user_data_dir(), paths.user_state_dir()]
    except (paths.HomeDirectoryUnavailable, ValueError):
        return []
    return [root.resolve(strict=False) for root in roots]


def _runtime_keep() -> list[Path]:
    """What every tool may read under the home: what it runs from, never what CLIO keeps."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    keep = [Path(sys.prefix), Path(sys.base_prefix), Path(__file__).resolve().parents[1]]
    try:
        keep += [
            paths.user_cache_dir(),
            paths.mcp_build_cache_dir(),
            paths.shared_uv_cache_dir(),
            paths.plugin_store_dir(),
            paths.service_data_root() / "services",
            paths.user_data_dir() / "connected-sources",
        ]
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    return keep


def _keep_keys(keep: Iterable[Path | str]) -> tuple[str, ...]:
    given = tuple(str(root) for root in keep if str(root))
    return once(("storage.private_keep", given), lambda: _resolved_keep(given))


def _resolved_keep(given: tuple[str, ...]) -> tuple[str, ...]:
    roots = (*_runtime_keep(), *(Path(root) for root in given))
    return tuple(sorted({_key(Path(root).expanduser().resolve(strict=False)) for root in roots}))


def _effective_keep(role: str, keep: tuple[str, ...]) -> list[str]:
    # A keep root equal to or containing a role root (a fleet's whole config root, a
    # process cwd at the home) is too wide to say anything about what inside it is
    # private: it is ignored for that root.
    return [root for root in keep if not _within(role, root)]


def is_private(path: Path, keep: Sequence[Path | str] = ()) -> bool:
    """Whether reading ``path`` would read CLIO's private data.

    The role roots and any folder on the way to a kept folder stay listable
    (``state/scratch`` lists the conversation's own scratch); everything else under a
    role root that no keep root covers is private.
    """
    target = _key(path.resolve(strict=False))
    keys = _keep_keys(keep)
    roles = [_key(root) for root in _role_roots()]
    if target in roles:
        return False
    for role in roles:
        if not _within(target, role):
            continue
        kept = _effective_keep(role, keys)
        if any(_within(target, root) or _within(root, target) for root in kept):
            continue
        return True
    return False


def check_private(path: Path, keep: Sequence[Path | str] = ()) -> None:
    """Raise :class:`PrivateDataError` for a path in CLIO's private data."""
    if is_private(path, keep):
        raise PrivateDataError(path.resolve(strict=False))


def private_data_roots(keep: Sequence[Path | str] = ()) -> tuple[Path, ...]:
    """The existing folders and files a fenced child is denied, for this ``keep``.

    Each role root's children are walked: a kept child stays, a child on the way to a
    kept root is walked in turn, and every other child is denied. A role root itself is
    never denied, so a write grant on it (the fleet's) keeps working beside the denials
    of what it holds. Paths created later inside a denied folder inherit its denial; a
    new sibling of a kept folder is not covered until the next spawn.
    """
    keys = _keep_keys(keep)
    return once(("storage.private", keys), lambda: _private_roots(keys))


def _private_roots(keys: tuple[str, ...]) -> tuple[Path, ...]:
    denied: list[Path] = []
    roles = [root for root in _role_roots() if root.is_dir()]
    role_keys = {_key(root) for root in roles}

    def walk(folder: Path, kept: list[str]) -> None:
        try:
            children = list(folder.iterdir())
        except OSError:
            return
        for child in children:
            name = _key(child)
            if any(_within(name, root) for root in kept):
                continue
            on_the_way = any(_within(root, name) for root in kept) or name in role_keys
            if on_the_way and child.is_dir() and not child.is_symlink():
                walk(child, kept)
            else:
                denied.append(child)

    for role in roles:
        walk(role, _effective_keep(_key(role), keys))
    unique: list[Path] = []
    for path in sorted(denied, key=lambda p: len(_key(p))):
        if not any(_within(_key(path), _key(outer)) for outer in unique):
            unique.append(path)
    return tuple(unique)


__all__ = [
    "PRIVATE_DATA_MESSAGE",
    "REASON_PRIVATE_DATA",
    "REASON_PRIVATE_READ_UNENFORCED",
    "PrivateDataError",
    "check_private",
    "fence_private_keep",
    "is_private",
    "private_data_roots",
]
