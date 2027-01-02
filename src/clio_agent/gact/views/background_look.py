"""The agent looks at a view nobody has on screen: CLIO shows it to itself.

What the person has open and focused is theirs. So when the agent looks at a file or a tab that is
not in front of them, no tab opens and none comes forward: the plugin's page is shown in CLIO's own
browser (:mod:`.trial_run`), as the app would show it, with the accepted version of the plugin, its
real data functions and the real file, in the look the app has now.

It is another showing of the view, not the person's: what they picked, turned or typed in theirs is
not in it, and it reaches no host. What an MCP server's views draw is drawn by the person's window
alone, and is not shown here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio_agent.gact.views.contract import (
    EngineName,
    PageTabRow,
    ViewEngine,
    ViewOpeningRequest,
    WorkspaceFileSource,
)
from clio_agent.gact.views.protocol import ViewPlacement
from clio_agent.gact.views.trial_run import NotShown, show_page, told_lines
from clio_agent.runtime.fresh_loop import run_in_new_loop

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView

__all__ = ["Seen", "Target", "look", "starts_next_message", "target_of", "workspace_file"]


@dataclass(frozen=True)
class Target:
    """A plugin's view the agent may look at."""

    #: ``<plugin>/<view>``.
    view: str
    title: str
    #: The file it opens, from the workspace's folder; empty for a tab.
    path: str = ""


@dataclass(frozen=True)
class Seen:
    """What was on it."""

    png: bytes
    title: str
    plugin_title: str
    #: ``ready``, ``state``, ``errors``, ``failed_requests``, ``asked`` and ``text``.
    facts: Mapping[str, Any]

    def lines(self) -> list[str]:
        """What the model reads beside the picture."""

        return told_lines(self.facts)


def _workspace(app: Any, session_id: str) -> str:
    session = app.state.sessions.get(session_id)
    return str(getattr(session, "workspace_id", "") or "")


def workspace_file(app: Any, session_id: str, name: str) -> str:
    """The file of the workspace a name is, from the workspace's folder; empty: it is none."""

    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415

    root = _workspace_root(app, _workspace(app, session_id))
    if root is None or not name.strip():
        return ""
    root = root.resolve()
    try:
        path = (root / name.strip()).resolve()
        if path == root or not path.is_relative_to(root) or not path.is_file():
            return ""
    except (OSError, ValueError):  # not a path at all
        return ""
    return path.relative_to(root).as_posix()


def target_of(app: Any, session_id: str, name: str, path: str) -> Target | None:
    """The plugin's view that shows the workspace file ``path``, or the tab ``name`` means.

    ``None``: neither is something a plugin draws.
    """

    return _of_file(app, session_id, path) if path else _of_tab(app, session_id, name)


def _of_file(app: Any, session_id: str, path: str) -> Target | None:
    from clio_agent.gact.views.catalog import viewers_for  # noqa: PLC0415
    from clio_agent.gact.views.made_viewers import APP_FILE_TYPES  # noqa: PLC0415
    from clio_agent.gact.views.selection import file_type_key  # noqa: PLC0415

    found = run_in_new_loop(
        viewers_for(
            app,
            _workspace(app, session_id),
            WorkspaceFileSource(kind="workspace_file", path=path),
            clio_viewer=file_type_key(Path(path).name) in APP_FILE_TYPES,
            session_id=session_id,
        )
    )
    row = next((row for row in found.viewers if row.id == found.viewer), None)
    return Target(row.id, Path(path).name, path) if row is not None else None


def _of_tab(app: Any, session_id: str, name: str) -> Target | None:
    from clio_agent.gact.views.catalog import page_tabs  # noqa: PLC0415

    wanted = name.strip().lower()

    def means(row: PageTabRow) -> bool:
        return wanted in (row.id.lower(), row.title.lower(), row.view.lower())

    rows = [row for row in page_tabs(app, session_id) if means(row)] if wanted else []
    return Target(rows[0].id, rows[0].title) if len(rows) == 1 else None


def starts_next_message(app: Any, session_id: str, name: str) -> str:
    """The plugin file ``name`` means that this conversation uses from its next message, and that
    the turn that runs has not: the person accepted it while the turn ran. Empty: there is none.
    """

    from clio_agent.gact import plugin_scope  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415
    from clio_agent.plugins.applies_to import AppliesTo  # noqa: PLC0415

    wanted = "-".join(name.partition("/")[0].lower().split())
    files = session_plugins(app, session_id)
    rows = [row for row in files.listed() if row.plugin == wanted and row.running is not None]
    if not rows:
        return ""
    had = {(it["marketplace"], it["id"]) for it in session_resolution(app, session_id).plugins}
    used = plugin_scope.used(app, session_id, files)
    joins = any(
        (row.applies_to is not AppliesTo.here or row.ref in used)
        and (row.ref.partition("/")[0], row.plugin) not in had
        for row in rows
    )
    return wanted if joins else ""


def look(app: Any, session_id: str, target: Target) -> Seen:
    """Show the view to CLIO alone, and give what is on it.

    Raises:
        NotShown: With the typed cause.
    """

    from clio_agent.gact.views.openings import open_view, view_openings  # noqa: PLC0415
    from clio_agent.gact.views.page_source import PageSourceError  # noqa: PLC0415
    from clio_agent.runtime.theme_tokens import current_color_scheme  # noqa: PLC0415

    kept: list[str] = []
    request = ViewOpeningRequest(
        engine=ViewEngine(name=EngineName.chromium),
        view=target.view,
        placement=ViewPlacement.viewer if target.path else ViewPlacement.tab,
        session_id=session_id,
        file=WorkspaceFileSource(kind="workspace_file", path=target.path) if target.path else None,
    )

    async def opened() -> tuple[OpenView, bool]:
        try:
            view = await open_view(app, _workspace(app, session_id), request, wait=True)
        except PageSourceError as exc:
            raise NotShown(exc.reason.value, str(exc)) from exc
        except (HTTPException, LookupError) as exc:
            raise NotShown("file_not_readable", f"CLIO does not show {target.title}.") from exc
        kept.append(view.opening.id)
        return replace(view, on_screen=False), True

    try:
        view, [trial] = show_page(
            app, opened, answers={}, themes=(current_color_scheme(),), looking=True
        )
    finally:
        for key in kept:
            view_openings(app).close(key)
    opening = view.opening
    return Seen(
        png=trial.png,
        title=opening.title,
        plugin_title=opening.plugin_title,
        facts={
            "ready": trial.ready,
            "state": trial.state,
            "errors": trial.errors,
            "failed_requests": trial.failed,
            "asked": trial.asked,
            "text": trial.text,
        },
    )
