"""Which viewer opens a file.

One rule, the same in the app (gact-tui ``packages/core/src/v3/plugin-view-contract.ts``,
``selectViewer``) and here; both run the table in
``tests/fixtures/plugin_views/viewer-selection.json``.

What the person picked is kept by the server for the person, by :func:`file_type_key`, so
desktop, browser and phone agree.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum

from clio_agent.gact.views.contract import ViewerOrigin, ViewerRow

__all__ = [
    "CLIO_VIEWER",
    "TEXT_VIEWER",
    "SelectionReason",
    "ViewerSelection",
    "file_type_key",
    "matches_file_pattern",
    "select_viewer",
]

#: The choice that names the viewer CLIO itself has for a file, and the plain text one.
CLIO_VIEWER = "clio"
TEXT_VIEWER = "text"

_COMPRESSIONS = frozenset({"gz", "bz2", "xz", "zst", "lz4", "br"})
_CLIO_ORIGINS = (ViewerOrigin.builtin, ViewerOrigin.default_marketplace)


class SelectionReason(StrEnum):
    """Why a viewer opens a file."""

    chosen = "chosen"
    default = "default"
    installed = "installed"
    text = "text"


@dataclass(frozen=True)
class ViewerSelection:
    """The viewer that opens a file, why, and everything **Open with** lists, in order."""

    #: A viewer id, :data:`CLIO_VIEWER` or :data:`TEXT_VIEWER`.
    viewer: str
    why: SelectionReason
    open_with: tuple[str, ...]


def file_type_key(file_name: str) -> str:
    """What "this file type" is when the person picks a viewer.

    ``.step``, ``.tar.gz``, or the whole name of a file without an extension. Lowercase.
    """
    name = file_name.lower()
    *stem, last = name.split(".")
    if not stem or not last:
        return name
    before = stem[-1] if len(stem) > 1 else ""
    return f".{before}.{last}" if before and last in _COMPRESSIONS else f".{last}"


def matches_file_pattern(pattern: str, file_name: str) -> bool:
    """Whether a pattern of ``*`` and ``?`` matches the whole name, ignoring case.

    No expression engine: a plugin's pattern cannot make a match take long.
    """
    glob, name = pattern.lower(), file_name.lower()
    g = n = start = 0
    star = -1
    while n < len(name):
        if g < len(glob) and glob[g] == "*":
            star, start = g, n
            g += 1
        elif g < len(glob) and glob[g] in ("?", name[n]):
            g += 1
            n += 1
        elif star >= 0:
            start += 1
            g, n = star + 1, start
        else:
            return False
    return not glob[g:].strip("*")


def select_viewer(
    file_name: str,
    viewers: Iterable[ViewerRow],
    *,
    workspace_id: str,
    clio_viewer: bool,
    choice: str | None = None,
    declined: Collection[str] = (),
) -> ViewerSelection:
    """Which viewer opens a file. The first that applies:

    1. what the person picked for the file type, while that viewer fits;
    2. CLIO's default: a viewer flagged ``default`` from CLIO's own origins, then the viewer
       the app itself has;
    3. another viewer from CLIO's own origins, in identity order;
    4. text.

    A viewer fits when it is available, a pattern matches the name, it has not declined the
    file, and, for a project's plugin, the file is opened in that project. CLIO's own
    origins are what ships with CLIO and its pinned marketplace. Everything else, and every
    plugin set to "Only when I pick it", is offered under **Open with** and opens nothing
    until picked.

    Args:
        file_name: The file's name, without folders.
        viewers: Every viewer the server lists, in any order.
        workspace_id: The workspace the file is opened in.
        clio_viewer: Whether the app itself has a viewer for the file.
        choice: What the person picked for :func:`file_type_key`, if anything.
        declined: Viewers that answered ``clio/unsupported`` for this file.
    """
    fitting = sorted(
        (
            row
            for row in viewers
            if row.available
            and row.id not in declined
            and (row.origin is not ViewerOrigin.project or row.workspace_id == workspace_id)
            and any(matches_file_pattern(pattern, file_name) for pattern in row.files)
        ),
        key=lambda row: (row.marketplace, row.plugin, row.view),
    )
    by_itself = [row for row in fitting if row.origin in _CLIO_ORIGINS and not row.only_when_picked]
    defaults = [row.id for row in by_itself if row.default]
    if clio_viewer:
        defaults.append(CLIO_VIEWER)
    installed = [row.id for row in by_itself if not row.default]
    picked = [row.id for row in fitting if row not in by_itself]
    open_with = (*defaults, *installed, *picked, TEXT_VIEWER)
    if choice is not None and choice in open_with:
        return ViewerSelection(choice, SelectionReason.chosen, open_with)
    if defaults:
        return ViewerSelection(defaults[0], SelectionReason.default, open_with)
    if installed:
        return ViewerSelection(installed[0], SelectionReason.installed, open_with)
    return ViewerSelection(TEXT_VIEWER, SelectionReason.text, open_with)
