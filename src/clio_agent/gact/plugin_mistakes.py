"""A plugin file with a mistake, told to the person in the conversations that would use it.

A person saves a plugin file, or CLIO writes one with its file tools, and it cannot be read. Nothing
waits for the person then, so nothing is asked (:mod:`clio_agent.gact.plugin_questions`): what went
wrong is told instead, where they work. Each conversation that is open and would use the file hears
all the mistakes there are for it, in ``mistakes`` of the ``session.updated`` event that also tells
it which of its plugins changed (:mod:`clio_agent.gact.plugin_update_follow`), and hears them again
when they are others. No mistake left is an empty list, which takes the notice away.

It is told to whoever is there: a window that opens the conversation later hears what stands then,
and nothing when nothing does. What a window had from before it connected, perhaps from an earlier
server, it forgets as it connects, so a conversation without mistakes is never told of them.
My plugins lists the same findings.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from clio_agent.gact import plugin_scope
from clio_agent.gact.plugin_questions import asks_in, held_in
from clio_agent.gact.project_plugins import session_plugins
from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.personal import PersonalPlugins, PluginFileRow
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.records import Diagnostic


def tell(app: Any, session_ids: Iterable[str], revision: Any) -> None:
    """Tell the open conversations which plugin files have mistakes, where that is news.

    Args:
        app: The app.
        session_ids: The open conversations.
        revision: The state of the plugin store: nothing is looked up while it, the
            conversation's plugins and who watches it stay the same.
    """

    from clio_agent.gact.agents.resolution import AGENT_RESOLUTION_KEY  # noqa: PLC0415
    from clio_agent.gact.plugin_update_follow import publish_session  # noqa: PLC0415

    told: dict[str, tuple[Any, list[dict[str, Any]]]] = per_app_dict(
        "plugin_mistakes_told", app=app
    )
    for session_id in session_ids:
        watcher = app.state.bus.watcher(session_id)
        # A turn runs and nobody looks: they hear it when they do.
        if not watcher or not asks_in(app, session_id):
            continue
        metadata = getattr(app.state.sessions.get(session_id), "metadata", None) or {}
        key = (revision, metadata.get(AGENT_RESOLUTION_KEY), watcher)
        before = told.get(session_id)
        if before is not None and before[0] == key:
            continue
        rows = mistakes_in(app, session_id)
        told[session_id] = (key, rows)
        seen = before[1] if before is not None else []
        if rows != seen or (rows and before is not None and before[0][-1] != watcher):
            publish_session(app, session_id, [], [], mistakes=rows)


def mistakes_in(app: Any, session_id: str) -> list[dict[str, Any]]:
    """The mistakes of the plugin files a conversation would use, one row per file."""

    files = session_plugins(app, session_id)
    return [
        _row(row, found)
        for row in files.listed()
        if (found := [item for item in row.diagnostics if item.severity == "error"])
        and _would_use(app, session_id, files, row)
    ]


def _would_use(app: Any, session_id: str, files: PersonalPlugins, row: PluginFileRow) -> bool:
    if row.applies_to is AppliesTo.here:
        return held_in(app, session_id, row.ref)
    if row.running is None and row.place is Place.personal:
        # What CLIO made for one conversation is no matter of another.
        made = plugin_scope.made_in(files, row.ref)
        return not made or plugin_scope.conversation_of(app, made) == session_id
    return True


def _row(row: PluginFileRow, found: list[Diagnostic]) -> dict[str, Any]:
    first = found[0]
    inside = first.file if row.path.is_dir() and first.file else ""
    return {
        "ref": row.ref,
        "title": (row.running_card.title if row.running_card else "") or row.plugin,
        "file": "/".join(filter(None, (row.path.name, inside))),
        "line": first.line,
        "code": first.code,
        "message": first.message,
        "fix": first.fix,
        # The mistakes beside this one.
        "more": len(found) - 1,
        # The version accepted last goes on meanwhile.
        "runs": row.running is not None and not row.taken_by,
    }


__all__ = ["mistakes_in", "tell"]
