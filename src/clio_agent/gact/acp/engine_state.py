"""Engine-reported session state that outlives a turn: commands, context, title, reconciliation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.gact.events import Event
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.session_auto_title import is_placeholder_title, title_from_first_message
from clio_agent.gact.types import Session

KEY = "code_engine"


def state_of(session: Any) -> dict[str, Any]:
    state = (getattr(session, "metadata", None) or {}).get(KEY)
    return dict(state) if isinstance(state, Mapping) else {}


def put(app: Any, session_id: str, **fields: Any) -> None:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None or (session := sessions.get(session_id)) is None:
        return
    state = state_of(session)
    if all(state.get(k) == v for k, v in fields.items()):
        return
    sessions.update(session_id, metadata_patch={KEY: {**state, **fields}})


def name_from_first_message(app: Any, session_id: str, prompt: str) -> None:
    """Name a placeholder-titled thread after its first prompt, remembering CLIO named it."""
    if (before := app.state.sessions.get(session_id)) is None:
        return
    old_title = before.title
    title_from_first_message(app, session_id, prompt)
    if (after := app.state.sessions.get(session_id)) is not None and after.title != old_title:
        put(app, session_id, auto_title=after.title)


def stored(app: Any, session_id: str) -> dict[str, Any]:
    """Return ``metadata.code_engine`` for ``session_id`` (empty mapping when absent)."""
    sessions = getattr(app.state, "sessions", None)
    return state_of(sessions.get(session_id)) if sessions is not None else {}


async def keep(app: Any, session_id: str, frames: Iterable[tuple[str, dict[str, Any]]]) -> None:
    """Record the frames of an engine update that describe the session, not the turn."""

    def take_title(title: str) -> None:
        if not title or (session := app.state.sessions.get(session_id)) is None:
            return
        state, current = state_of(session), str(session.title or "")
        if current == title or not (
            is_placeholder_title(current, session_id) or current == state.get("auto_title")
        ):
            return
        updated = app.state.sessions.update(
            session_id, title=title, metadata_patch={KEY: {**state, "auto_title": title}}
        )
        if updated is not None:
            payload = Session(**updated.to_wire()).model_dump(exclude_none=True)
            app.state.bus.publish(
                Event(type="session.updated", session_id=session_id, payload=payload)
            )

    for ev, p in frames:
        if ev == "code.engine.commands":
            await join_off_loop(put, app, session_id, commands=list(p["commands"]))
        elif ev == "code.context.update":
            await join_off_loop(put, app, session_id, context=dict(p), pending_compaction=None)
        elif ev == "code.engine.session_info":
            await join_off_loop(take_title, str(p["title"]))
        elif ev == "code.compaction.progress" and p.get("status") == "completed":
            val = {"compaction_id": p["compaction_id"], "before": p.get("before_tokens")}
            await join_off_loop(put, app, session_id, pending_compaction=val)
