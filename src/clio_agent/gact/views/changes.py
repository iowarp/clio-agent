"""Telling the app that something a view shows is another now.

While a view is open, ``view.changed`` on ``GET /v1/events`` says that its file or a companion
is another, and which of the data functions its page follows read something that is. The app
passes the first to the page (``clio/file/changed``) and runs those functions again. The event is
not kept for replay: an app that was away reads again when it is back.

What a function read is asked for again (:mod:`clio_agent.plugin_host._reads`) only when
something happened: every change of a record, call, task or artifact is an event of a
conversation, and the open file is looked at once a second. The function itself runs when one of
those answers is another, and not when a conversation merely goes on.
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
from clio_agent.gact.views.data import data_host
from clio_agent.gact.views.follows import Followed, followed
from clio_agent.gact.views.openings import OpenView, file_facts, view_openings
from clio_agent.gact.views.page_source import PageSourceError
from clio_agent.gact.views.proposals import proposals
from clio_agent.plugin_host._reads import another_now
from clio_agent.plugin_host._scope import OpenedView

if TYPE_CHECKING:
    from collections.abc import Sequence

    from clio_agent.plugin_host import ServerHost

__all__ = ["watch_views"]

logger = logging.getLogger(__name__)

_SECONDS = 1.0


class _Watch:
    """What each open view was the last time it was looked at."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._files: dict[str, tuple[OpenedFile, Sequence[OpenedFile]]] = {}

    def look(self) -> list[ViewChanged]:
        """The views that changed since. Reads stores and the disk: call it off the event
        loop."""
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
        for gone in self._files.keys() - ids:
            del self._files[gone]
        followed(self._app).keep_only(ids)
        proposals(self._app).keep_only(ids)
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
        follows = [
            row.key for row in followed(self._app).of(opening.id) if self._moved(row, last, file)
        ]
        if file is None and not follows:
            return None
        return ViewChanged(
            opening=opening.id, file=file, companions=list(companions), follows=follows
        )

    def _moved(self, row: Followed, last: float, file: OpenedFile | None) -> bool:
        """Whether something a followed function read is another now; it is then told of."""
        if file is None and row.looked == last:
            return False
        row.looked = last
        app, view, name = self._app, row.view, row.name

        def host() -> ServerHost:
            return data_host(app, OpenedView(view), name)

        try:
            moved = asyncio.run(another_now(host, row.reads))
        except Exception:
            # The conversation is gone, or its log cannot be read: reading again says which.
            logger.exception("what %s read could not be asked for again", name)
            moved = True
        return moved and followed(app).told(row)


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
    await asyncio.to_thread(proposals(app).keep_only, ())


def watch_views(app: Any) -> None:
    """Look at the open views from now until the last of them ends. Call it on the event loop."""
    running = getattr(app.state, "view_watch", None)
    if running is None or running.done():
        app.state.view_watch = asyncio.get_running_loop().create_task(_run(app))
