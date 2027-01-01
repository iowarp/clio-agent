"""The views the installed plugins bring: a conversation's tabs, the left bar, the viewers.

A page of a plugin has no MCP server, so its rows come from what the plugin's manifest
declares (:func:`~clio_agent.plugins.view_pages.declared_views`). Tabs come from the plugins
the conversation's agent carries. Viewers come from every installed and trusted plugin, so a
file opens the same way with or without a conversation.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field

from clio.host import WAITS_FOR_CONVERSATION
from clio_agent.gact.views.contract import (
    FileSource,
    PageTabRow,
    TabPlacement,
    ViewerList,
    ViewerOrigin,
    ViewerRow,
    ViewOpeningRefusal,
    WorkspaceFileSource,
)
from clio_agent.gact.views.made_viewers import with_made
from clio_agent.gact.views.selection import SelectionReason, file_type_key, select_viewer
from clio_agent.plugins import script_content
from clio_agent.plugins.declaration import TabPart, ViewerPart
from clio_agent.plugins.manifest_parts import ManifestParts
from clio_agent.plugins.view_pages import declared_views, page_file
from clio_agent.tools.request_locale import localized

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord
    from clio_agent.plugins.resolve import Resolution

__all__ = [
    "PLUGIN_NOT_TRUSTED",
    "FileViewers",
    "applied_plugins",
    "carried_plugins",
    "navigation_row",
    "needs_conversation",
    "page_tabs",
    "plugin_page_tabs",
    "plugin_title",
    "plugins_of",
    "viewer_list",
    "viewer_plugins",
    "viewers_for",
]

logger = logging.getLogger(__name__)

PLUGIN_NOT_TRUSTED = "plugin_not_trusted"


class FileViewers(ViewerList):
    """The viewers of one file: those **Open with** lists, in its order."""

    #: What "this file type" is when the person picks a viewer.
    file_type: Annotated[str, Field(min_length=1)]
    #: The one that opens it: a viewer id, ``clio`` or ``text``.
    viewer: str
    why: SelectionReason
    #: Everything **Open with** lists, ``clio`` and ``text`` included.
    open_with: list[str]


def _store(app: Any) -> Any:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    return plugin_service(app).store


def plugin_title(record: PluginRecord) -> str:
    """What the frame around a page calls the plugin: its title, or its id without one."""

    return str((record.host or {}).get("title") or record.id)


def needs_conversation(record: PluginRecord) -> bool:
    """Whether a plugin's tabs open in a conversation alone (:class:`clio.views.Tab`)."""

    return not WAITS_FOR_CONVERSATION.isdisjoint(record.capabilities)


def _views(record: PluginRecord) -> ManifestParts:
    return declared_views(record)


# -- where a plugin comes from --------------------------------------------------------------


def _origin(app: Any, record: PluginRecord) -> ViewerOrigin:
    from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE  # noqa: PLC0415

    if record.marketplace == BUILTIN_MARKETPLACE:
        return ViewerOrigin.builtin
    held = _store(app).view()["marketplaces"].get(record.marketplace) or {}
    if place := held.get("place"):
        return ViewerOrigin(place)
    return ViewerOrigin.default_marketplace if held.get("default") else ViewerOrigin.marketplace


def viewer_plugins(app: Any, workspace_id: str) -> dict[str, PluginRecord]:
    """The plugins whose viewers may open a file of a workspace, by id: installed, valid and
    trusted, with those of its project.

    A view is named by its plugin's id alone, so one plugin has each id. CLIO's own comes
    first: another marketplace cannot take the place of a viewer CLIO ships.
    """

    from clio_agent.gact.project_plugins import workspace_project  # noqa: PLC0415

    store, project = _store(app), workspace_project(app, workspace_id)
    rank = {ViewerOrigin.builtin: 0, ViewerOrigin.default_marketplace: 1}
    usable = [row for row in store.records(project) if row.valid and store.trusted(row)]
    out: dict[str, PluginRecord] = {}
    for record in sorted(usable, key=lambda row: rank.get(_origin(app, row), 2)):
        out.setdefault(record.id, record)
    return out


def carried_plugins(app: Any, session_id: str, *, pinned: bool = False) -> list[PluginRecord]:
    """The installed and trusted plugins the conversation's agent carries, in its order.

    Args:
        app: The app.
        session_id: The conversation, or the context of a left-bar page.
        pinned: Read what the conversation has now, without following a plugin's update.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_RESOLUTION_KEY,
        SessionAgentUnavailable,
        pinned_resolution,
        session_resolution,
    )

    try:
        if pinned:
            session = app.state.sessions.get(session_id)
            digest = (session.metadata or {}).get(AGENT_RESOLUTION_KEY) if session else None
            if not digest:
                return []
            resolution = pinned_resolution(app, digest)
        else:
            resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable:
        return []
    return plugins_of(app, resolution)


def plugins_of(app: Any, resolution: Resolution) -> list[PluginRecord]:
    """The installed and trusted plugins of a resolved agent, in its order."""

    store = _store(app)
    # By marketplace and id, so a project's plugin is found as well as any other.
    everything = [*store.records(), *store.every_installed_record()]
    installed = {(row.marketplace, row.id): row for row in everything}
    # What a script brought is no installed plugin: it is its agent's.
    brought = script_content.current(store.root, str(resolution.agent.get("id") or ""))
    installed |= {(row.marketplace, row.id): row for row in brought.values()}
    held = (installed.get((row.get("marketplace"), row["id"])) for row in resolution.plugins)
    return [row for row in held if row is not None and row.valid and store.trusted(row)]


# -- rows -----------------------------------------------------------------------------------


def _row(app: Any, record: PluginRecord, part: TabPart | ViewerPart) -> dict[str, Any]:
    """What the rows of a tab and a viewer share."""

    own = _origin(app, record) in (ViewerOrigin.personal, ViewerOrigin.project)
    there = page_file(Path(record.root), part.page) is not None
    return {
        "id": f"{record.id}/{part.name}",
        "plugin": record.id,
        "marketplace": "" if own else record.marketplace,
        "plugin_title": plugin_title(record),
        "view": part.name,
        "title": localized(part.titles, part.title),
        "titles": dict(part.titles),
        "icon": part.icon,
        "available": there,
        "reason": "" if there else ViewOpeningRefusal.view_page_missing.value,
        "detail": "" if there else f"{part.page} is not in the installed version.",
    }


def page_tabs(app: Any, session_id: str) -> list[PageTabRow]:
    """The tabs with a page of their own that the conversation's agent carries."""

    return [row for _, row in plugin_page_tabs(app, carried_plugins(app, session_id))]


def plugin_page_tabs(
    app: Any, plugins: Iterable[PluginRecord]
) -> list[tuple[PluginRecord, PageTabRow]]:
    """The tabs of ``plugins`` with a page of their own, each with its plugin."""

    return [
        (
            record,
            PageTabRow(
                **_row(app, record, part), placement=TabPlacement.tab, links=list(part.links)
            ),
        )
        for record in plugins
        for part in _views(record).tabs
        if part.page and not part.navigation
    ]


def navigation_row(app: Any, record: PluginRecord) -> PageTabRow | None:
    """A plugin's left-bar page with a page of its own, or ``None`` when it has none."""

    part = next((row for row in _views(record).tabs if row.page and row.navigation), None)
    if part is None:
        return None
    row = _row(app, record, part)
    if not _store(app).trusted(record):
        row |= {
            "available": False,
            "reason": PLUGIN_NOT_TRUSTED,
            "detail": f"You have not trusted the {record.id} plugin.",
        }
    return PageTabRow(**row, placement=TabPlacement.primary)


def _elsewhere(app: Any, workspace_id: str, session_id: str) -> set[str]:
    """The plugin files that apply only in other conversations than ``session_id``, by id."""

    from clio_agent.gact import plugin_scope  # noqa: PLC0415
    from clio_agent.gact.project_plugins import workspace_project  # noqa: PLC0415
    from clio_agent.plugins.personal import PersonalPlugins  # noqa: PLC0415

    files = PersonalPlugins(_store(app), workspace_project(app, workspace_id))
    here = plugin_scope.used(app, session_id, files) if session_id else ()
    given = set(files.usable()) - set(files.applied()) - set(here)
    return {ref.partition("/")[2] for ref in given}


def applied_plugins(app: Any, workspace_id: str, session_id: str = "") -> list[PluginRecord]:
    """:func:`viewer_plugins` without those that apply only in other conversations."""

    elsewhere = _elsewhere(app, workspace_id, session_id)
    found = viewer_plugins(app, workspace_id)
    return [record for record in found.values() if record.id not in elsewhere]


def _viewer_rows(app: Any, workspace_id: str, session_id: str = "") -> list[ViewerRow]:
    store = _store(app)
    return [
        ViewerRow(
            **_row(app, record, part),
            files=list(part.files),
            companions=list(part.companions),
            edits=part.edits,
            origin=_origin(app, record),
            default=part.default,
            only_when_picked=store.only_when_picked(record.marketplace, record.id),
            workspace_id=workspace_id if store.project_of(record.marketplace) else None,
        )
        for record in applied_plugins(app, workspace_id, session_id)
        for part in _views(record).viewers
    ]


def viewer_list(app: Any, workspace_id: str, session_id: str = "") -> ViewerList:
    """Every viewer a workspace has, and what the person picked for each type of file.

    One of a plugin that applies only in some conversations is there for ``session_id`` when
    that is one of them."""

    from clio_agent.gact.project_plugins import workspace_project  # noqa: PLC0415
    from clio_agent.plugins.personal import PersonalPlugins  # noqa: PLC0415

    PersonalPlugins(_store(app), workspace_project(app, workspace_id)).refresh()
    rows = _viewer_rows(app, workspace_id, session_id)
    choices = with_made(_store(app), viewer_refs(app, workspace_id), rows)
    return ViewerList(viewers=rows, choices=choices)


def viewer_refs(app: Any, workspace_id: str) -> dict[str, str]:
    """The reference of each plugin a viewer may be of, by id."""

    return {
        name: f"{record.marketplace}/{name}"
        for name, record in viewer_plugins(app, workspace_id).items()
    }


async def _file_name(app: Any, workspace_id: str, file: FileSource) -> str:
    from clio_agent.gact.views.openings import opened_name  # noqa: PLC0415 - openings needs this

    if isinstance(file, WorkspaceFileSource):
        return file.path.rpartition("/")[2]
    return await opened_name(app, workspace_id, file)


async def viewers_for(
    app: Any,
    workspace_id: str,
    file: FileSource,
    *,
    clio_viewer: bool = False,
    declined: Collection[str] = (),
    session_id: str = "",
) -> FileViewers:
    """The viewers of ``file``, in the order the selection rule gives them.

    Args:
        app: The app.
        workspace_id: The workspace the file is opened in.
        file: A file of the workspace, a version of an artifact, or an attached file.
        clio_viewer: Whether the app itself has a viewer for the file.
        declined: Viewers that answered ``clio/unsupported`` for it.
        session_id: The conversation it is opened from, when it is from one.

    Raises:
        PageSourceError: There is no such artifact or attached file.
    """

    name = await _file_name(app, workspace_id, file)
    listed = await asyncio.to_thread(viewer_list, app, workspace_id, session_id)
    file_type = file_type_key(name)
    selection = select_viewer(
        name,
        listed.viewers,
        workspace_id=workspace_id,
        clio_viewer=clio_viewer,
        choice=listed.choices.get(file_type),
        declined=declined,
    )
    rows = {row.id: row for row in listed.viewers}
    return FileViewers(
        viewers=[rows[viewer] for viewer in selection.open_with if viewer in rows],
        choices=listed.choices,
        file_type=file_type,
        viewer=selection.viewer,
        why=selection.why,
        open_with=list(selection.open_with),
    )
