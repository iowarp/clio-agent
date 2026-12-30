"""Telling the app that what a view shows may have changed.

While a view is open, ``view.changed`` on ``GET /v1/events`` says that its file or a companion
is another now, or that something happened in the conversations its data functions read. The app
passes the first to the page (``clio/file/changed``) and reads the functions the page follows
again. The event is a hint and is not kept for replay: an app that was away reads again when it
is back.

A data function may read any record, call, task or artifact of its scope, and every change of
one is an event of a conversation. So the last event of each conversation of the scope is what
is compared, once a second: no list of what was read, and nothing that can be missing from it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.session_records import PageQuery
from clio_agent.gact.views.contract import (
    VIEW_CHANGED,
    OpenedFile,
    ViewChanged,
    WorkspaceFileSource,
)
from clio_agent.gact.views.openings import OpenView, file_facts, view_openings
from clio_agent.gact.views.page_source import PageSourceError

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["watch_views"]

logger = logging.getLogger(__name__)

_SECONDS = 1.0


class _Watch:
    """What each open view was the last time it was looked at."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._files: dict[str, tuple[OpenedFile, Sequence[OpenedFile]]] = {}
        self._events: dict[str, float] = {}

    def look(self) -> list[ViewChanged]:
        """The views that changed since. Reads the disk: call it off the event loop."""
        views = view_openings(self._app).lasting()
        last: dict[str, float] = {}
        changed = []
        for view in views:
            workspace = view.opening.workspace_id
            if workspace not in last:
                last[workspace] = self._last_event(workspace)
            if (row := self._changed(view, last[workspace])) is not None:
                changed.append(row)
        ids = {view.opening.id for view in views}
        for kept in (self._files, self._events):
            for gone in kept.keys() - ids:
                del kept[gone]
        return changed

    def _last_event(self, workspace: str) -> float:
        state = self._app.state
        return max(
            (
                state.bus.last_publish_monotonic(session)
                for session in state.sessions.ids(PageQuery(workspace_id=workspace))
            ),
            default=0.0,
        )

    def _changed(self, view: OpenView, last: float) -> ViewChanged | None:
        opening = view.opening
        before = self._events.get(opening.id)
        self._events[opening.id] = last
        file: OpenedFile | None = None
        companions: Sequence[OpenedFile] = ()
        if isinstance(view.file, WorkspaceFileSource) and opening.file is not None:
            known = self._files.get(opening.id, (opening.file, opening.companions))
            try:
                now = file_facts(self._app, view)
            except PageSourceError:
                now = (
                    known[0],
                    list(known[1]),
                )  # Being replaced, or gone: the page's next read says so.
            self._files[opening.id] = now
            if (now[0], list(now[1])) != (known[0], list(known[1])):
                file, companions = now
        if file is None and (before is None or before == last):
            return None
        return ViewChanged(opening=opening.id, file=file, companions=list(companions))


async def _run(app: Any) -> None:
    watch = _Watch(app)
    while view_openings(app).lasting():
        try:
            for row in await asyncio.to_thread(watch.look):
                app.state.bus.publish(
                    Event(
                        type=VIEW_CHANGED,
                        session_id=GLOBAL_EVENT_STREAM,
                        payload=row.encode(),
                        transient=True,
                    )
                )
        except Exception:
            logger.exception("looking at the open views failed")
        await asyncio.sleep(_SECONDS)


def watch_views(app: Any) -> None:
    """Look at the open views from now until the last of them ends. Call it on the event loop."""
    running = getattr(app.state, "view_watch", None)
    if running is None or running.done():
        app.state.view_watch = asyncio.get_running_loop().create_task(_run(app))
