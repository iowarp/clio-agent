"""CLIO's own folders: what nobody's plugin reads, and what the person is asked about first.

Two lists, each answered as paths on this computer:

* :func:`clio_folders`: every folder CLIO keeps for itself (settings, records, stores,
  installed plugins and their data, caches), for this home and for the person's own home
  when this one was moved. A plugin's worker reads none of them but its own parts.
* :func:`clio_closed`: the part of those an ordinary command or file tool reads only when the
  person says so (settings, trust records, conversations, logs, and what plugins and services
  keep, :func:`clio_agent.runtime.clear_secrets.program_folders`). What such a tool runs from
  or is handed stays readable: installed plugins, caches, a workspace's state, scratch.

The person's own keys and sign-ins are in :mod:`.sign_ins`. Stored secrets
(:func:`clio_agent.runtime.read_rules.secret_roots`) are not repeated here either;
:mod:`clio_agent.runtime.read_profiles` puts all of them on every plugin's list.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

from clio_agent.runtime.sign_ins import homes as _homes

#: In CLIO's config folder: what an ordinary tool may read, which is what the person wrote for
#: their agents (a skill's or a hook's script runs from there) and installed plugins, but not
#: the data plugins keep. Everything
#: else there is settings, trust records and sign-ins. (The legacy one-folder layout keeps the
#: other roles inside it.)
CONFIG_READABLE = frozenset(
    {"agents", "commands", "hooks", "prompts", "skills", "plugins", "data", "state", "cache"}
)
#: In CLIO's state folder: a workspace's own state, session scratch, plans and the empty
#: working folder of a conversation without a workspace. The rest is the server's.
STATE_READABLE = frozenset({"workspaces", "scratch", "plans", "claude-code"})
#: In CLIO's data folder: conversation memory, usage and trace records. The rest is what
#: tools run from or are handed (connected copies, services, packages, the first workspace).
DATA_PRIVATE = frozenset(
    {
        "arc",
        "copilot",
        "core-runtime",
        "cte",
        "hub",
        "mcp-app-frames",
        "policy",
        "provenance",
        "telemetry",
        "tool-output",
        "traces",
        "variants",
    }
)

_ROLES = ("config", "data", "state", "cache")
#: The role folders last worked out, and the environment they came from. A file search
#: asks about every file it opens, and resolving them again each time is measurable.
_ROOTS: tuple[tuple[tuple[str, str], ...], list[dict[str, Path]], tuple[Path, ...]] | None = None


def _real(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path).expanduser()


def _unique(paths: Iterable[Path | str]) -> tuple[Path, ...]:
    return tuple(dict.fromkeys(_real(path) for path in paths))


def _role_roots() -> list[dict[str, Path]]:
    """CLIO's folders by role: this home's, then the person's own home's when this one moved."""
    return _worked_out()[0]


def _program_folders() -> tuple[Path, ...]:
    """Where plugins and services keep their files: this home's, and what the person's own home
    has when this one moved."""
    from clio_agent.runtime.clear_secrets import (  # noqa: PLC0415
        recorded_service_folders,
        service_roots,
    )

    # Windows moves the services of a deep home when the first one is set up.
    moving = service_roots() if sys.platform == "win32" else ()
    return (*_worked_out()[1], *map(_real, (*moving, *recorded_service_folders())))


def _worked_out() -> tuple[list[dict[str, Path]], tuple[Path, ...]]:
    global _ROOTS
    named = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
    key = tuple(
        (name, value)
        for name, value in os.environ.items()
        if name in named or name.startswith(("XDG_", "CLIO_"))
    )
    if _ROOTS is None or _ROOTS[0] != key:
        homes = _resolved_role_roots()
        _ROOTS = (key, homes, _resolved_program_folders(homes))
    return _ROOTS[1], _ROOTS[2]


def _resolved_program_folders(homes: list[dict[str, Path]]) -> tuple[Path, ...]:
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.clear_secrets import plugin_data_root, service_roots  # noqa: PLC0415

    found = [home["config"] / "plugins" / "data" for home in homes if "config" in home]
    found += [home["data"] / "services" for home in homes if "data" in home]
    try:
        found += [plugin_data_root(), *service_roots()]
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass  # an account with no home folder keeps neither
    return _unique(found)


def _resolved_role_roots() -> list[dict[str, Path]]:
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    homes: list[dict[str, Path]] = []
    try:
        homes.append(
            {
                "config": _real(paths.user_config_dir()),
                "data": _real(paths.user_data_dir()),
                "state": _real(paths.user_state_dir()),
                "cache": _real(paths.user_cache_dir()),
            }
        )
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    plain = {
        key: value
        for key, value in os.environ.items()
        if key not in ("CLIO_AGENT_HOME", "CLIO_USER_DIR")
        and not (key.startswith("CLIO_AGENT_") and key.endswith("_DIR"))
    }
    platform: paths.Platform = (
        "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
    )
    for home in _homes():
        native: dict[str, Path] = {}
        for role in _ROLES:
            try:
                root = paths.resolve_root(role, home=home, env=plain, platform=platform)  # type: ignore[arg-type]
            except ValueError:
                continue
            if root is not None:
                native[role] = _real(Path(root))
        if native and native not in homes:
            homes.append(native)
    return homes


def clio_folders() -> tuple[Path, ...]:
    """Every folder CLIO keeps for itself, this home's short Windows roots included."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    found: list[Path | str] = [root for home in _role_roots() for root in home.values()]
    try:
        found += [
            paths.host_state_dir(),
            paths.plugin_store_dir(provision=False),
            paths.mcp_build_cache_dir(provision=False),
            paths.service_data_root(provision=False),
            paths.shared_uv_cache_dir(provision=False),
        ]
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    return _unique(found)


def _within(path: Path, root: Path) -> bool:
    target, base = os.path.normcase(str(path)), os.path.normcase(str(root))
    return target == base or target.startswith(base.rstrip("\\/") + os.sep)


def _is_private(role: str, name: str) -> bool:
    if role == "config":
        return name not in CONFIG_READABLE
    if role == "state":
        return name not in STATE_READABLE
    return role == "data" and name in DATA_PRIVATE


def is_clio_private(path: Path | str) -> bool:
    """Whether ``path`` is in the part of CLIO's folders the person is asked about first.

    The innermost CLIO folder holding the path decides, so the one-folder layout works. The
    settings and state folders themselves count: a fence closes them whole, so a listing of
    one is asked about like a file in it.
    """
    target = _real(path)
    if any(_within(target, folder) for folder in _program_folders()):
        return True
    for home in _role_roots():
        holding = [(role, root) for role, root in home.items() if _within(target, root)]
        if not holding:
            continue
        role, root = max(holding, key=lambda item: len(item[1].parts))
        parts = target.parts[len(root.parts) :]
        return _is_private(role, parts[0]) if parts else role in ("config", "state")
    return False


def clio_closed() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """``(closed, open)``: what a fence denies of CLIO's folders, and what in it stays readable.

    A folder is closed whole, not entry by entry: CLIO saves a file by putting a new one in
    its place, and a rule about the old file would not cover the new one.
    """
    closed: list[Path] = [*_program_folders()]
    readable: list[Path] = []
    for home in _role_roots():
        for role, root in home.items():
            if role == "cache" or not root.is_dir():
                continue
            if role == "data":
                closed += [root / name for name in sorted(DATA_PRIVATE)]
                continue
            closed.append(root)
            names = CONFIG_READABLE if role == "config" else STATE_READABLE
            readable += [root / name for name in sorted(names)]
        # The one-folder layout keeps the other roles' folders inside the config one.
        readable += home.values()
    kept = [path for path in dict.fromkeys(readable) if path not in closed]
    return tuple(dict.fromkeys(closed)), tuple(kept)


def in_clio_folder(path: Path | str) -> bool:
    """Whether ``path`` is one of CLIO's own folders or inside one."""
    target = _real(path)
    own = (*_program_folders(), *(root for home in _role_roots() for root in home.values()))
    return any(_within(target, root) for root in own)


__all__ = [
    "clio_closed",
    "clio_folders",
    "in_clio_folder",
    "is_clio_private",
]
