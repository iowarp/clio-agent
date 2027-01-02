"""The openings of plugin pages: which page is open, for what, and for how long.

An opening is one showing of one view. Its id is a capability: whoever holds it can load the
page and the plugin's files, and nothing else, so a frame, which cannot send a bearer token,
can load them. It ends when the app closes it or stops renewing its lease, and
answers nothing while its plugin is turned off. Openings live with the server and are not kept
across a restart.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio.host import Capability
from clio_agent.gact.views.containment import containment_of
from clio_agent.gact.views.contract import (
    ArtifactSource,
    Containment,
    FileSource,
    OpenedFile,
    ResourceSource,
    ViewOpening,
    ViewOpeningRefusal,
    ViewOpeningRequest,
    ViewScope,
    WorkspaceFileSource,
    requests_off,
)
from clio_agent.gact.views.page_source import (
    PageSource,
    PageSourceError,
    is_current,
    is_on,
    page_source,
)
from clio_agent.gact.views.protocol import PageCapability
from clio_agent.gact.views.selection import matches_file_pattern
from clio_agent.plugin_host._caller import CallingPage

if TYPE_CHECKING:
    from clio_agent.plugins.npm_packages import InstalledNpm

__all__ = [
    "LEASE_SECONDS",
    "OpenView",
    "ViewOpenings",
    "file_facts",
    "older_open",
    "on_disk",
    "open_file",
    "open_view",
    "opened_name",
    "view_openings",
]

#: The app renews at a third of this; a browser slows a hidden page's timers to one a minute.
LEASE_SECONDS = 90


@dataclass(frozen=True)
class OpenView:
    """An opening with what only the server knows of it: where its files are."""

    opening: ViewOpening
    source: PageSource
    #: The open file as the app named it. The page is never told.
    file: FileSource | None
    #: The files the page loaded, by their address; kept for an exported conversation alone.
    loaded: set[str] | None = field(default=None, compare=False)
    #: The app shows it, so a person can be asked above it. CLIO also opens views for itself alone.
    on_screen: bool = True
    #: The npm packages of its plugin, as they were when it was opened.
    npm: InstalledNpm | None = None

    @property
    def page(self) -> CallingPage:
        """Which page it is, for a question it causes and the calls the person makes on it."""
        return CallingPage(
            view=self.opening.view,
            title=self.opening.title,
            plugin=self.source.plugin[1],
            plugin_title=self.opening.plugin_title,
        )


class ViewOpenings:
    """The openings of one server."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._open: dict[str, tuple[OpenView, float]] = {}

    def add(self, view: OpenView) -> None:
        """Keep an opening for one lease, and drop those whose lease ran out."""
        now = self._clock()
        with self._lock:
            self._open = {key: row for key, row in self._open.items() if row[1] > now}
            self._open[view.opening.id] = (view, now + LEASE_SECONDS)

    def get(self, app: Any, opening: str) -> OpenView | None:
        """The opening while it lasts, or ``None``.

        One whose plugin is off is none, but keeps its lease: a new version waits for the person's
        trust, and with it the view goes on, with the edits that are not saved in it.
        """
        with self._lock:
            view, until = self._open.get(opening, (None, 0.0))
        if view is None:
            return None
        if until <= self._clock():
            self.close(opening)
            return None
        return view if is_on(app, view.source) else None

    def renew(self, app: Any, opening: str) -> OpenView | None:
        """Give an opening another lease; ``None`` when it has ended."""
        view = self.get(app, opening)
        with self._lock:
            if view is None or opening not in self._open:
                return None
            self._open[opening] = (view, self._clock() + LEASE_SECONDS)
        return view

    def close(self, opening: str) -> None:
        """End an opening. One that has ended already is no fault."""
        with self._lock:
            self._open.pop(opening, None)

    def lasting(self) -> list[OpenView]:
        """The openings whose lease has not run out."""
        now = self._clock()
        with self._lock:
            return [view for view, until in self._open.values() if until > now]

    def of_plugin(self, plugin: tuple[str, str]) -> list[str]:
        """The openings of one plugin's views that last."""
        now = self._clock()
        with self._lock:
            return [
                key
                for key, (view, until) in self._open.items()
                if until > now and view.source.plugin == plugin
            ]


def view_openings(app: Any) -> ViewOpenings:
    """The app's openings, made on first use."""
    openings = getattr(app.state, "view_openings", None)
    if openings is None:
        openings = app.state.view_openings = ViewOpenings()
    return openings


def older_open(app: Any, workspace_id: str, *, path: str, tab: tuple[str, str]) -> bool:
    """Whether a window still has the version of a view from before its plugin changed.

    The app takes the new version by itself, and waits where the person has edits in the view that
    are not saved.

    Args:
        app: The app.
        workspace_id: The workspace.
        path: Views of this file of it.
        tab: Without a path, this tab (``<plugin>/<view>``) of this conversation.
    """
    return any(
        not is_current(app, view.source)
        for view in view_openings(app).lasting()
        if view.on_screen
        and view.loaded is None
        and view.opening.workspace_id == workspace_id
        and (
            isinstance(view.file, WorkspaceFileSource) and view.file.path == path
            if path
            else (view.opening.view, view.opening.session_id) == tab
        )
    )


def _scope(app: Any, workspace_id: str, session_id: str | None) -> ViewScope:
    from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

    if session_id is None:
        return ViewScope.workspace
    session = app.state.sessions.get(session_id)
    if session is None or session.workspace_id != workspace_id:
        raise LookupError(f"session not found in this workspace: {session_id}")
    return ViewScope.page if session_kind(session) == "page" else ViewScope.conversation


def on_disk(path: Path) -> OpenedFile:
    """The facts of a file as it is now."""
    from clio_agent.gact.routes.workspace_file_listing import (  # noqa: PLC0415
        workspace_file_media_type,
    )

    facts = path.stat()
    return OpenedFile(
        name=path.name,
        media_type=workspace_file_media_type(path),
        size=facts.st_size,
        # Not a hash of the content: a file may hold terabytes.
        version=f"{facts.st_mtime_ns:x}-{facts.st_size:x}",
    )


def _missing(what: str) -> PageSourceError:
    return PageSourceError(ViewOpeningRefusal.view_file_not_found, f"The file is gone: {what}")


def file_facts(app: Any, view: OpenView) -> tuple[OpenedFile, list[OpenedFile]]:
    """The open file and its companions as they are now. A version of an artifact stays as it is.

    Raises:
        PageSourceError: The file is gone.
    """
    from clio_agent.gact.views.file_reads import folder_file  # noqa: PLC0415 - it needs this

    assert view.opening.file is not None
    path = folder_file(app, view)
    if not path:
        return view.opening.file, []
    opened, companions, _ = _workspace_file(app, view.opening.workspace_id, path, view.source)
    return opened if isinstance(view.file, WorkspaceFileSource) else view.opening.file, companions


def _workspace_file(
    app: Any, workspace_id: str, path: str, source: PageSource
) -> tuple[OpenedFile, list[OpenedFile], bool]:
    """The file, its companions beside it, and whether CLIO may write it."""
    from clio_agent.gact.routes.workspace_file_read import (  # noqa: PLC0415
        readable_workspace_file,
    )

    def readable(name: str) -> Path:
        return readable_workspace_file(app, workspace_id, name, whole_file=False)

    try:
        target = readable(path)
        opened = on_disk(target)
        beside = sorted(row.name for row in os.scandir(target.parent) if row.is_file())
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise _missing(path) from exc
    except OSError as exc:
        raise _missing(path) from exc
    folder = path.rpartition("/")[0]
    companions = []
    for name in beside:
        if name == target.name or not any(
            matches_file_pattern(pattern, name) for pattern in source.companions
        ):
            continue
        try:
            companions.append(on_disk(readable(f"{folder}/{name}" if folder else name)))
        except (HTTPException, OSError):
            # One CLIO does not show (a key file) or that just went: the page is not told.
            continue
    return opened, companions, os.access(target, os.W_OK)


async def _artifact(app: Any, workspace_id: str, file: ArtifactSource) -> OpenedFile:
    from clio_agent.gact.artifacts.references import (  # noqa: PLC0415
        ReferenceResolutionError,
        resolve_reference,
    )

    try:
        row = await resolve_reference(app, f"artifact:{file.id}", session_workspace_id=workspace_id)
    except ReferenceResolutionError as exc:
        raise _missing(file.id) from exc
    if row["workspace_id"] != workspace_id or row["version"] != file.version:
        raise _missing(f"{file.id} version {file.version}")
    return OpenedFile(
        name=str(row["name"]).replace("\\", "/").rpartition("/")[2],
        media_type=row["media_type"] or "application/octet-stream",
        size=row["size_bytes"] or 0,
        version=row["artifact_id"],
    )


def _resource(app: Any, workspace_id: str, file: ResourceSource) -> OpenedFile:
    store = getattr(app.state, "resource_store", None)
    record = store.get(workspace_id, file.id) if store is not None else None
    if record is None or record.state != "ready":
        raise _missing(file.id)
    return OpenedFile(
        name=record.name,
        media_type=record.detected_mime or record.claimed_mime or "application/octet-stream",
        size=record.received_size or 0,
        version=record.sha256 or record.id,
    )


async def opened_name(app: Any, workspace_id: str, file: ArtifactSource | ResourceSource) -> str:
    """The name of an artifact's version or of an attached file.

    Raises:
        PageSourceError: There is no such file in the workspace.
    """
    if isinstance(file, ArtifactSource):
        return (await _artifact(app, workspace_id, file)).name
    return _resource(app, workspace_id, file).name


async def open_file(
    app: Any, workspace_id: str, file: FileSource, source: PageSource
) -> tuple[OpenedFile, list[OpenedFile], bool]:
    """The file a view is opened on, its companions, and whether the person may save it.

    A version of an artifact is saved as the next one, and an attached file as a new file of the
    workspace. The version that is still in its file has the companions beside that.

    Raises:
        PageSourceError: It is gone, or the view opens no such file.
    """
    from clio_agent.gact.views.file_reads import artifact_file  # noqa: PLC0415 - it needs this

    companions: list[OpenedFile] = []
    writable = True
    if isinstance(file, ArtifactSource):
        opened = await _artifact(app, workspace_id, file)
        path = await asyncio.to_thread(artifact_file, app, workspace_id, opened.version)
        if path and source.companions:
            _, companions, _ = await asyncio.to_thread(
                _workspace_file, app, workspace_id, path, source
            )
    elif isinstance(file, ResourceSource):
        opened = _resource(app, workspace_id, file)
    else:
        opened, companions, writable = await asyncio.to_thread(
            _workspace_file, app, workspace_id, file.path, source
        )
    if not any(matches_file_pattern(pattern, opened.name) for pattern in source.files):
        raise PageSourceError(
            ViewOpeningRefusal.view_file_not_matched,
            f"{source.title} opens {', '.join(source.files) or 'no files'}, not {opened.name}.",
        )
    return opened, companions, writable


async def open_view(
    app: Any, workspace_id: str, request: ViewOpeningRequest, *, wait: bool = False
) -> OpenView:
    """Open a view and keep it for one lease.

    ``wait``: for the npm packages of its plugin, where they are not there yet.

    Raises:
        PageSourceError: The view cannot be opened; it carries the reason.
        LookupError: The session is not one of this workspace.
        HTTPException: CLIO does not show this file at all.
    """
    scope = _scope(app, workspace_id, request.session_id)
    source = await asyncio.to_thread(
        page_source, app, workspace_id, request.view, request.placement, request.session_id
    )
    file = request.file
    opened, companions, writable = (
        (None, [], False) if file is None else await open_file(app, workspace_id, file, source)
    )
    from clio_agent.gact.views.page_packages import page_packages  # noqa: PLC0415 - needs this

    npm = await asyncio.to_thread(page_packages, app, source, wait=wait)
    from clio_agent.gact.views.capabilities import page_capabilities  # noqa: PLC0415
    from clio_agent.gact.views.catalog import carried_plugins  # noqa: PLC0415
    from clio_agent.gact.views.hosts import approved_hosts  # noqa: PLC0415 - hosts needs this

    carried = (
        []
        if request.session_id is None
        else await asyncio.to_thread(carried_plugins, app, request.session_id)
    )

    saved = request.for_export
    may = (
        ()
        if saved
        else await asyncio.to_thread(
            page_capabilities, app, source.plugin, source.capabilities, request.session_id
        )
    )
    key = secrets.token_urlsafe(24)
    view = OpenView(
        ViewOpening(
            id=key,
            frame=f"/v1/views/{key}/frame",
            lease_seconds=LEASE_SECONDS,
            containment=(
                Containment.requests_only
                if Capability.live_connections in may
                else containment_of(request.engine)
            ),
            view=request.view,
            placement=request.placement,
            title=source.title,
            plugin_title=source.plugin_title,
            plugin_version=source.plugin_version,
            scope=scope,
            workspace_id=workspace_id,
            session_id=request.session_id,
            file=opened,
            companions=companions,
            network=list(source.network),
            approved=list(await asyncio.to_thread(approved_hosts, app, *source.plugin)),
            allowed=[PageCapability(one) for one in may],
            off=requests_off(
                scope,
                request.placement,
                edits=source.edits,
                file_writable=writable,
                fixed=file is not None and not isinstance(file, WorkspaceFileSource),
                carried=any((row.marketplace, row.id) == source.plugin for row in carried),
                for_export=saved,
            ),
        ),
        source,
        file,
        set() if saved else None,
        npm=npm,
    )
    view_openings(app).add(view)
    return view
