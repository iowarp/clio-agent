"""Where a plugin's page and its declaration come from.

:func:`page_source` is the one place that knows. The plugin manifest does not take page tabs
and viewers yet, so a view is declared by ``views/<view>.json`` in the plugin's folder, with
the manifest's own keys::

    {"title": "3D", "placement": "viewer", "page": "views/3d.html", "files": ["*.step"],
     "companions": [], "edits": false, "network": ["api.example.org"]}

The package that reads views from the manifest replaces the body of :func:`page_source`.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from clio_agent.gact.views.contract import FilePattern, NetworkHost, ViewOpeningRefusal
from clio_agent.gact.views.protocol import ViewPlacement

__all__ = ["VIEWS_FOLDER", "PageSource", "PageSourceError", "is_on", "page_source", "view_file"]

#: The folder of a plugin its pages live in; nothing outside it is served.
VIEWS_FOLDER = "views"


class PageSourceError(Exception):
    """A view that cannot be opened, with the reason the app shows."""

    def __init__(self, reason: ViewOpeningRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class _Declaration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=40)
    placement: ViewPlacement
    page: str
    files: tuple[FilePattern, ...] = ()
    companions: tuple[FilePattern, ...] = ()
    edits: bool = False
    network: tuple[NetworkHost, ...] = ()


class PageSource(_Declaration):
    """A view of an installed plugin and the folder its files are read from."""

    plugin_title: str
    plugin_version: str
    #: Identifies the installed plugin and the content that was trusted.
    plugin: tuple[str, str]
    #: The plugin's ``views`` folder, resolved.
    folder: Path
    #: The page, relative to :attr:`folder`.
    entry: str


def _record(app: Any, plugin: str) -> Any | None:
    """The installed and trusted plugin of that name, or ``None``."""
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    store = plugin_service(app).store
    return next(
        (row for row in store.records() if row.id == plugin and row.valid and store.trusted(row)),
        None,
    )


def is_on(app: Any, source: PageSource) -> bool:
    """Whether the plugin a view was opened from is still installed and trusted.

    A newer version does not end a view: it shows after Reload.
    """
    marketplace, plugin = source.plugin
    record = _record(app, plugin)
    return record is not None and record.marketplace == marketplace and source.folder.is_dir()


def page_source(app: Any, view: str, placement: ViewPlacement) -> PageSource:
    """The page of ``view`` (``<plugin>/<view>``) in the installed version of its plugin.

    Raises:
        PageSourceError: The plugin is off, has no such view, or its page is missing.
    """
    plugin, _, name = view.partition("/")
    record = _record(app, plugin)
    if record is None:
        raise PageSourceError(
            ViewOpeningRefusal.view_plugin_off,
            f"The {plugin} plugin is not installed, or you have not trusted it. "
            "Turn it on under Plugins, then open the view again.",
        )
    folder = (Path(record.root) / VIEWS_FOLDER).resolve()
    declared = folder / f"{name}.json"
    try:
        declaration = _Declaration.model_validate(json.loads(declared.read_text(encoding="utf-8")))
    except FileNotFoundError:
        declaration = None
    except (OSError, ValueError, ValidationError) as exc:
        raise PageSourceError(
            ViewOpeningRefusal.view_not_found,
            f"The {plugin} plugin declares its {name} view incorrectly: {exc}",
        ) from exc
    if declaration is None or declaration.placement is not placement:
        raise PageSourceError(
            ViewOpeningRefusal.view_not_found,
            f"The {plugin} plugin has no {placement} named {name}.",
        )
    page = PurePosixPath(declaration.page)
    entry = page.relative_to(VIEWS_FOLDER).as_posix() if page.parts[:1] == (VIEWS_FOLDER,) else ""
    if not entry or view_file(folder, entry) is None:
        raise PageSourceError(
            ViewOpeningRefusal.view_page_missing,
            f"The {plugin} plugin has no page {declaration.page}. "
            "Update the plugin, or install it again.",
        )
    title = getattr(record, "host", {}).get("title")
    return PageSource(
        **declaration.model_dump(),
        plugin_title=title if isinstance(title, str) and title else plugin,
        plugin_version=record.version or record.executable_digest,
        plugin=(record.marketplace, record.id),
        folder=folder,
        entry=entry,
    )


def view_file(folder: Path, path: str) -> Path | None:
    """The file ``path`` names in a plugin's ``views`` folder, or ``None``.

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
    return target if target.is_relative_to(folder) and target.is_file() else None
