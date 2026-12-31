"""The pages of a plugin on disk: which views it declares, and the file a page's name stands for."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from clio._rules import NAMESPACE
from clio_agent.plugins.declaration import TabPart, ViewerPart
from clio_agent.plugins.manifest_parts import ManifestParts

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

__all__ = [
    "declared_views",
    "page_file",
    "plugin_folder",
    "view_file",
]


def plugin_folder(root: Path) -> Path:
    """The plugin's folder as its author sees it, where the path of a page starts.

    An exported package keeps that folder whole in ``ai.iowarp.clio/source/``. In any other
    form it is the package itself.
    """

    source = root / NAMESPACE / "source"
    return source if (source / "plugin.py").is_file() else root


def view_file(folder: Path, path: str) -> Path | None:
    """The file ``path`` names inside ``folder``, or ``None``.

    A path that climbs, an absolute one, and a link that leads outside the folder name
    nothing.
    """

    relative = PurePosixPath(path)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or "\\" in path
        or ":" in path
        or "\0" in path
    ):
        return None
    target = (folder / relative).resolve()
    return target if target.is_relative_to(folder.resolve()) and target.is_file() else None


def page_file(root: Path, page: str) -> Path | None:
    """The file of the page a view of the plugin at ``root`` declares, or ``None``."""

    return view_file(plugin_folder(root), page)


def declared_views(record: PluginRecord) -> ManifestParts:
    """The views of an installed plugin that show a page of its own, and the hosts they reach."""

    return ManifestParts(
        tabs=tuple(
            TabPart(
                name=row.id,
                title=row.title,
                titles=row.titles,
                icon=row.icon,
                page=row.page,
                navigation=row.navigation,
                links=row.links,
                sources=row.sources,
            )
            for row in record.tabs
        ),
        viewers=tuple(
            ViewerPart(
                name=row.id,
                title=row.title,
                titles=row.titles,
                icon=row.icon,
                files=row.files,
                companions=row.companions,
                page=row.page,
                edits=row.edits,
                default=row.default,
            )
            for row in record.viewers
        ),
        network=record.network,
    )
