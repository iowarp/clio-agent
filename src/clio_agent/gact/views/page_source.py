"""Where a plugin's page and its declaration come from.

:func:`page_source` is the one place that knows: the ``tabs``, ``navigation`` and
``viewers`` of the installed plugin's manifest, and the page in the copy that was trusted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from clio.host import FOR_PAGES, Capability
from clio_agent.gact.views.catalog import (
    carried_plugins,
    needs_conversation,
    plugin_title,
    viewer_plugins,
)
from clio_agent.gact.views.contract import ViewOpeningRefusal
from clio_agent.gact.views.protocol import ViewPlacement
from clio_agent.plugins.declaration import TabPart, ViewerPart
from clio_agent.plugins.view_pages import declared_views, page_file, plugin_folder
from clio_agent.tools.request_locale import localized

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

__all__ = ["PageSource", "PageSourceError", "is_current", "is_on", "page_source", "source_of"]


class PageSourceError(Exception):
    """A view that cannot be opened, with the reason the app shows."""

    def __init__(
        self, reason: ViewOpeningRefusal, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


@dataclass(frozen=True)
class PageSource:
    """A view of an installed plugin and the folder its files are read from."""

    #: In the language of the request.
    title: str
    #: A viewer's patterns; empty for a tab or page.
    files: tuple[str, ...]
    companions: tuple[str, ...]
    edits: bool
    network: tuple[str, ...]
    #: What the class lists of :data:`clio.host.FOR_PAGES`.
    capabilities: tuple[Capability, ...]
    #: The npm packages the plugin's pages import.
    npm_requirements: tuple[str, ...]
    plugin_title: str
    plugin_version: str
    #: Identifies the installed plugin: its marketplace and id.
    plugin: tuple[str, str]
    #: Identifies the version of it: what its code and its text are.
    version: tuple[str, str]
    #: The conversation whose agent carries the plugin; ``None`` for a viewer, and for a tab
    #: before the conversation begins, which any installed and trusted plugin brings.
    session_id: str | None
    #: The installed plugin, whose files its data functions are read from.
    root: Path
    #: The workspace it is opened in, whose project may be the one that brings it.
    workspace_id: str
    #: The top folder of the page, resolved: ``views`` for ``views/3d.html``, and the plugin's
    #: folder for a page that lies directly in it. Nothing outside it is served.
    folder: Path
    #: The page, relative to :attr:`folder`.
    entry: str


def _held(
    app: Any, workspace_id: str, session_id: str | None, *, pinned: bool = False
) -> dict[str, PluginRecord]:
    """The plugins a view may come from, by id."""
    if session_id is None:
        return viewer_plugins(app, workspace_id)
    return {row.id: row for row in carried_plugins(app, session_id, pinned=pinned)}


def _record_now(app: Any, source: PageSource) -> PluginRecord | None:
    marketplace, plugin = source.plugin
    record = _held(app, source.workspace_id, source.session_id, pinned=True).get(plugin)
    return record if record is not None and record.marketplace == marketplace else None


def is_on(app: Any, source: PageSource) -> bool:
    """Whether the plugin a view was opened from is still installed, trusted and carried.

    Another version of it does not end a view: the app opens the new one in its place
    (:func:`is_current`), once the person's edits in it are safe.
    """
    return _record_now(app, source) is not None


def is_current(app: Any, source: PageSource) -> bool:
    """Whether a view shows the version of its plugin that is in use now."""
    record = _record_now(app, source)
    return (
        record is not None
        and (record.executable_digest, record.text_digest) == source.version
        and source.folder.is_dir()
    )


def _find(record: PluginRecord, name: str, placement: ViewPlacement) -> TabPart | ViewerPart | None:
    parts = declared_views(record)
    if placement is ViewPlacement.viewer:
        return next((row for row in parts.viewers if row.name == name), None)
    navigation = placement is ViewPlacement.page
    return next(
        (r for r in parts.tabs if r.page and r.name == name and r.navigation is navigation), None
    )


def page_source(
    app: Any,
    workspace_id: str,
    view: str,
    placement: ViewPlacement,
    session_id: str | None = None,
) -> PageSource:
    """The page of ``view`` (``<plugin>/<view>``) in the installed version of its plugin.

    Args:
        app: The app.
        workspace_id: The workspace it is opened in.
        view: The view's id.
        placement: Where it is to show.
        session_id: The conversation it is opened in, or a left-bar page's own context. A
            viewer needs none, nor does a tab of a plugin that uses nothing of a conversation.

    Raises:
        PageSourceError: The plugin is off, has no such view, or its page is missing.
    """
    from clio_agent.gact.plugin_pages import page_context  # noqa: PLC0415 - it needs this

    plugin, _, name = view.partition("/")
    missing = PageSourceError(
        ViewOpeningRefusal.view_not_found, f"The {plugin} plugin has no {placement} named {name}."
    )
    if placement is ViewPlacement.page and page_context(app, session_id or "") != (plugin, name):
        raise PageSourceError(
            ViewOpeningRefusal.view_not_found,
            f"The page {view} opens in the context session CLIO keeps for it. "
            f"Open it with POST /v1/plugin-pages/{view}/open first.",
        )
    carrier = None if placement is ViewPlacement.viewer else session_id
    record = _held(app, workspace_id, carrier).get(plugin)
    if record is None:
        raise PageSourceError(
            ViewOpeningRefusal.view_plugin_off,
            f"The {plugin} plugin is not installed, or you have not trusted it. "
            "Turn it on under Plugins, then open the view again."
            if carrier is None
            else f"This conversation does not have the {plugin} plugin, or you have not trusted "
            "it. Add it to the conversation's agent, then open the view again.",
        )
    part = _find(record, name, placement)
    if part is None:
        raise missing
    if placement is ViewPlacement.tab and session_id is None and needs_conversation(record):
        raise PageSourceError(
            ViewOpeningRefusal.view_needs_conversation,
            f"{localized(part.titles, part.title)} works with the agent in a conversation. It "
            "opens once the conversation has begun.",
        )
    if page_file(Path(record.root), part.page) is None:
        raise PageSourceError(
            ViewOpeningRefusal.view_page_missing,
            f"The {plugin} plugin has no page {part.page}. Update the plugin, or install it again.",
        )
    return source_of(record, part, workspace_id, carrier)


def source_of(
    record: PluginRecord,
    part: TabPart | ViewerPart,
    workspace_id: str,
    session_id: str | None,
) -> PageSource:
    """The page of one view of a version of a plugin, whether or not it may run."""

    root = Path(record.root)
    page = PurePosixPath(part.page)
    top = page.parts[0] if len(page.parts) > 1 else "."
    viewer = part if isinstance(part, ViewerPart) else None
    return PageSource(
        title=localized(part.titles, part.title),
        files=viewer.files if viewer else (),
        companions=viewer.companions if viewer else (),
        edits=viewer.edits if viewer else False,
        network=declared_views(record).network,
        capabilities=tuple(
            one for one in Capability if one in FOR_PAGES and one in record.capabilities
        ),
        npm_requirements=record.npm_requirements,
        plugin_title=plugin_title(record),
        plugin_version=record.version or record.executable_digest,
        plugin=(record.marketplace, record.id),
        version=(record.executable_digest, record.text_digest),
        session_id=session_id,
        root=root,
        workspace_id=workspace_id,
        folder=(plugin_folder(root) / top).resolve(),
        entry=page.relative_to(top).as_posix(),
    )
