"""The places plugins and the records of trust live, which nothing an agent starts may write.

They are CLIO's configuration folder (My plugins, the plugin store with its snapshots, accepted
versions and the drafts CLIO writes, approvals, hook trust, settings, stored secrets) and a
project's ``.clio-agent/shared/plugins``. The agent changes a plugin through ``make_plugin``,
which shows the person the change. Open inside the configuration folder are what a plugin keeps
(``plugins/data``), the handoffs of its servers, and the folders the person writes for their
agents (:data:`OPEN_IN_CONFIG`).

Three things hold it, in this order:

* **The territory.** No child is given one of these as a folder to write
  (:mod:`.sandbox_roots`), so a fence of any kind keeps them closed.
* **The fence**, where the territory is a folder around one of them, such as a workspace with
  a plugin folder, or a home folder opened as the workspace. Codex's fence closes a folder
  inside a writable one (:func:`holds`). Landlock cannot, and without a fence nothing can.
* **The question.** A file tool runs in CLIO's own process, outside every fence, and a command
  may run under a fence that cannot close the place. The person is then asked about that one
  call (:mod:`clio_agent.gact.plugin_place_question`), and :func:`open_once` lets it through.

A folder that is itself given as one to write, such as My plugins opened as a workspace, is the
person's own decision and stays open. A project with no plugin folder yet is not closed: a
plugin that appears there waits for the person's card before a line of it runs.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

#: Where a project keeps its plugin files, from its own folder.
PROJECT_PLACE = (".clio-agent", "shared", "plugins")
#: In CLIO's configuration folder: what the person writes for their agents, and the other
#: folders of a home that has all of CLIO's in one.
OPEN_IN_CONFIG = ("agents", "commands", "hooks", "prompts", "skills", "data", "state", "cache")
#: In the plugin store: what a plugin's own processes keep and hand over.
OPEN_IN_STORE = ("data", "handoff")
#: The typed reason of a write that nobody allowed.
REASON = "plugin_place_protected"
#: How long a yes waits for the call it was given to.
_YES_LASTS_S = 60.0

_LOCK = threading.Lock()
_OPENED: dict[str, float] = {}


def _real(path: Path | str) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _within(path: Path, root: Path) -> bool:
    key, base = os.path.normcase(str(path)), os.path.normcase(str(root))
    return key == base or key.startswith(base.rstrip("\\/") + os.sep)


def _own_places() -> dict[Path, tuple[Path, ...]]:
    """CLIO's own places, each with what is open inside it."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.runtime.protected_folders import _role_roots  # noqa: PLC0415

    found = {
        config: (
            *(config / name for name in OPEN_IN_CONFIG),
            *(config / "plugins" / name for name in OPEN_IN_STORE),
        )
        for home in _role_roots()
        if (config := home.get("config")) is not None
    }
    try:
        store = _real(plugin_store_root(provision=False))
    except (paths.HomeDirectoryUnavailable, ValueError):
        return found
    found.setdefault(store, tuple(store / name for name in OPEN_IN_STORE))
    return found


#: The projects last read from the plugin store's records, and which file they came from.
_PROJECTS: tuple[tuple[str, int, int], tuple[Path, ...]] | None = None


def _known_projects() -> tuple[Path, ...]:
    """The projects whose plugins the person was asked about: a folder around one of them may
    be the workspace of another conversation."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415

    global _PROJECTS  # noqa: PLW0603 - one for the process
    try:
        state = plugin_store_root(provision=False) / "state.json"
        stat = state.stat()
    except (OSError, ValueError, paths.HomeDirectoryUnavailable):
        return ()  # no store yet, so no project's plugins either
    key = (str(state), stat.st_mtime_ns, stat.st_size)
    if _PROJECTS is None or _PROJECTS[0] != key:
        markets = json.loads(state.read_text(encoding="utf-8")).get("marketplaces") or {}
        found = [row["project"] for row in markets.values() if row.get("project")]
        _PROJECTS = (key, tuple(_real(project) for project in found))
    return _PROJECTS[1]


def _project_place(path: Path) -> Path | None:
    """The plugin folder of a project that ``path`` is in, or is."""

    names = [os.path.normcase(part) for part in path.parts]
    wanted = [os.path.normcase(part) for part in PROJECT_PLACE]
    for at in range(len(names) - len(wanted) + 1):
        if names[at : at + len(wanted)] == wanted:
            return Path(*path.parts[: at + len(wanted)])
    return None


def place_of(path: Path | str, roots: Iterable[Path | str] = ()) -> Path | None:
    """The closed place ``path`` is in; ``None`` when it may be written like any file.

    Args:
        path: The file or folder.
        roots: The folders given to write. One that is in the place opens itself.
    """

    real = _real(path)
    given = [_real(root) for root in roots]
    places = [(place, opened) for place, opened in _own_places().items() if _within(real, place)]
    if project := _project_place(real):
        places.append((project, ()))
    for place, opened in sorted(places, key=lambda row: -len(row[0].parts)):
        inside = [*opened, *(root for root in given if _within(root, place))]
        return None if any(_within(real, root) for root in inside) else place
    return None


def closed_in(roots: Sequence[Path | str]) -> list[tuple[Path, tuple[Path, ...]]]:
    """The places a fence has to close inside the folders ``roots`` a child may write, with
    what stays open in each. Only what is there: a fence rules on existing paths."""

    given = [_real(root) for root in roots]
    projects = dict.fromkeys((*given, *_known_projects()))
    places = _own_places() | {_real(root.joinpath(*PROJECT_PLACE)): () for root in projects}
    return [
        (place, opened)
        for place, opened in places.items()
        if place not in given and place.is_dir() and any(_within(place, root) for root in given)
    ]


def holds(mechanism: str, active: bool) -> bool:
    """Whether the fence closes a folder inside a writable one: Codex's does, Landlock and no
    fence do not."""

    return active and mechanism == "codex"


# ----------------------------------------------------------------- one call's yes


def open_once(path: Path | str) -> None:
    """The person allowed one call to write ``path``."""

    now = time.monotonic()
    with _LOCK:
        for key, at in list(_OPENED.items()):
            if now - at > _YES_LASTS_S:
                del _OPENED[key]
        _OPENED[str(_real(path))] = now


def opened(path: Path | str) -> bool:
    """Whether a call that was allowed to write ``path`` has not written it yet."""

    with _LOCK:
        at = _OPENED.get(str(_real(path)))
    return at is not None and time.monotonic() - at <= _YES_LASTS_S


def used(path: Path | str) -> None:
    """``path`` is being written: the yes to it is used up."""

    with _LOCK:
        _OPENED.pop(str(_real(path)), None)


__all__ = [
    "OPEN_IN_CONFIG",
    "OPEN_IN_STORE",
    "PROJECT_PLACE",
    "REASON",
    "closed_in",
    "holds",
    "open_once",
    "opened",
    "place_of",
    "used",
]
