"""Which conversations use a plugin file that applies only where it is added.

A conversation names the plugins added to it (``agent_delta`` in its metadata), so that is where
a plugin of :attr:`~clio_agent.plugins.applies_to.AppliesTo.here` is recorded for it. A branch
copies it with the rest. An agent that works for a conversation has what the conversation has
(:func:`used`), unless its own definition fixes its plugins.

What changes here reaches a conversation as any change of its plugins does
(:mod:`clio_agent.gact.plugin_update_follow`): from its next message, and the app hears of it with
``session.updated``.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.gact.session_kind import session_kind
from clio_agent.plugins import authored
from clio_agent.plugins.applies_to import AppliesTo
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.plugins.resolve import Delta
from clio_agent.plugins.store import StoreError

#: What a person calls a conversation: those they read in the app's list.
CONVERSATIONS = frozenset({"conversation", "branch"})


def conversation_of(app: Any, session_id: str) -> str:
    """The conversation an agent works for: the session itself, unless another agent started
    it. A branch is a conversation of its own."""

    current, seen = app.state.sessions.get(session_id), set()
    while current is not None and session_kind(current) == "agent":
        parent = app.state.sessions.get(current.parent_session_id or "")
        if parent is None or parent.id in seen:
            break
        seen.add(parent.id)
        current = parent
    return current.id if current is not None else session_id


def used(app: Any, session_id: str, files: PersonalPlugins) -> tuple[str, ...]:
    """The plugin files the conversation of a session was given, by reference."""

    from clio_agent.gact.agents.resolution import session_delta  # noqa: PLC0415

    named = set(session_delta(app, conversation_of(app, session_id)).add)
    return tuple(ref for ref in files.usable() if ref in named) if named else ()


def use_in(app: Any, session_id: str, ref: str) -> str:
    """Have the conversation of a session use a plugin file, from its next message.

    Returns:
        Why it cannot, such as a tool of the same name; empty when it does.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_delta,
    )

    conversation = conversation_of(app, session_id)
    if ref in session_delta(app, conversation).add:
        return ""
    try:
        _change(app, conversation, add=(ref,))
    except SessionAgentUnavailable as exc:
        return str(exc)
    return ""


def conversations(app: Any, ref: str) -> list[Any]:
    """The conversations a plugin was added to, the newest first."""

    from clio_agent.gact.agents.resolution import session_delta  # noqa: PLC0415
    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    everything = app.state.sessions.select(PageQuery(archived=None, kinds=CONVERSATIONS))
    return [session for session in everything if ref in session_delta(app, session.id).add]


def made_in(files: PersonalPlugins, ref: str) -> str:
    """The conversation or session CLIO wrote a plugin in last; empty when it did not."""

    market, _, plugin = ref.partition("/")
    if not authored.in_place(market):
        return ""
    written = authored.history(files.store.root, authored.record_name(market, plugin)) or {}
    return str(((written.get("versions") or [{}])[-1]).get("session_id") or "")


def change(
    app: Any,
    files: PersonalPlugins,
    ref: str,
    to: AppliesTo | None = None,
    *,
    add: Iterable[str] = (),
    remove: Iterable[str] = (),
) -> str:
    """Change where a plugin file applies, and which conversations use it.

    Narrowed to ``here`` with no conversation using it, it goes on in the one it was made in.

    Args:
        app: The app.
        files: The plugin files it is among, with the project it may move to or from.
        ref: The plugin.
        to: Where it is to apply; ``None``: as it does.
        add: Conversations that are to use it.
        remove: Conversations that are not to any more.

    Returns:
        Its reference from now on: it is another once its file moved to or from a project.

    Raises:
        StoreError: As :meth:`~clio_agent.plugins.personal.PersonalPlugins.set_applies_to`;
            ``conversation_not_found``; ``plugin_does_not_fit``: a conversation cannot take it.
    """

    from clio_agent.gact.agents.resolution import SessionAgentUnavailable  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415

    add, remove = list(add), list(remove)
    for name in (*add, *remove):
        found = app.state.sessions.get(name)
        if found is None or session_kind(found) not in CONVERSATIONS:
            raise StoreError("conversation_not_found", f"{name!r} is no conversation")
    now = files.set_applies_to(ref, to) if to is not None else ref
    if now != ref:
        # A project's plugin is nothing in a conversation of another project.
        project = files.store.project_of(now.partition("/")[0])
        for session in conversations(app, ref):
            theirs = session_project(app, session.id)
            fits = not project or (theirs is not None and Path(theirs) == Path(project))
            _change(app, session.id, add=(now,) if fits else (), remove=(ref,))
    for name in remove:
        _change(app, name, remove=(now,))
    if to is AppliesTo.here and not add and not conversations(app, now):
        first = app.state.sessions.get(conversation_of(app, made_in(files, now)))
        add = [first.id] if first is not None else []
    for name in add:
        try:
            _change(app, name, add=(now,))
        except SessionAgentUnavailable as exc:
            raise StoreError("plugin_does_not_fit", str(exc)) from exc
    return now


def _change(
    app: Any, session_id: str, *, add: Iterable[str] = (), remove: Iterable[str] = ()
) -> None:
    """Write what a conversation was given, and have it follow at once when no turn runs."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_DELTA_KEY,
        AGENT_REF_KEY,
        default_agent_ref,
        resolve_for_session,
        session_conversation_mode,
        session_delta,
    )
    from clio_agent.gact.plugin_update_follow import follow_session  # noqa: PLC0415

    add, had = tuple(add), session_delta(app, session_id)
    gone = set(remove)
    delta = Delta(tuple(ref for ref in had.add if ref not in gone), had.remove).then(Delta(add))
    if delta == had:
        return
    if add:  # tried first: a conversation keeps what it can run
        metadata = app.state.sessions.get(session_id).metadata or {}
        resolve_for_session(
            app,
            str(metadata.get(AGENT_REF_KEY) or "") or default_agent_ref(app),
            delta,
            mode=session_conversation_mode(app, session_id),
            session_id=session_id,
            new=add,
        )
    app.state.sessions.update(session_id, metadata_patch={AGENT_DELTA_KEY: delta.to_dict()})
    per_app_dict("plugin_files_tried", app=app).pop(session_id, None)
    follow_session(app, session_id)


__all__ = [
    "CONVERSATIONS",
    "change",
    "conversation_of",
    "conversations",
    "made_in",
    "use_in",
    "used",
]
