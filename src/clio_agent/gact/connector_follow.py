"""A connector's plugin in a conversation (CN9, CN10 *Amended*).

Enabling a connector adds nothing to any conversation. The person adds its plugin to
one conversation (the session delta: the plugin picker, or the discovery card through
:func:`add_to_conversation`), and the change reaches the agent as the existing
``plugin_change`` injection (``plugin-change-delivery.md``, the ``note`` mode), whose
added tools run at once.

A conversation whose delta names the plugin of a connector the person then turns off
drops that plugin with a typed ``removed`` row (``connectors.follow.drop_off``); turning
it on again brings it back. :func:`follow_connectors` pins such a session again, and a
connector change brings the open conversations up to date
(:func:`follow_in_open_sessions`): only those whose pin no longer matches are pinned
again. Any other conversation follows the first time its resolution is read.
"""

from __future__ import annotations

from typing import Any

from clio_agent.runtime import trace


class ConnectorAddError(RuntimeError):
    """The connector's plugin could not join the conversation; ``reason`` is typed."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def follow_connectors(app: Any, session_id: str) -> Any:
    """Pin ``session_id`` again with the connectors as they are, as a note-mode change."""

    from clio_agent.gact import session_warmup  # noqa: PLC0415
    from clio_agent.gact.agents import prompt_basis  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_RESOLUTION_KEY,
        pin_session_agent,
    )
    from clio_agent.gact.plugin_update_follow import announce  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    previous = str(((getattr(session, "metadata", None) or {}).get(AGENT_RESOLUTION_KEY)) or "")
    resolution = pin_session_agent(app, session_id)
    prompt_basis.hold_basis(app, session_id, previous)
    trace.event(
        "PLUGINS",
        "connector_follow_repinned session=%s from=%s to=%s",
        session_id,
        previous,
        resolution.digest,
    )
    session_warmup.start_session_warmup(app, session_id, trigger="connector_changed")
    announce(app, session_id, previous, resolution)
    return resolution


def in_conversation(app: Any, session_id: str, connector_id: str) -> list[str]:
    """The plugins of ``connector_id`` this conversation's resolution has."""

    from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

    resolution = session_resolution(app, session_id)
    return [row["id"] for row in resolution.plugins if row.get("follows") == connector_id]


def joined_with(resolution: Any, plugins: list[str]) -> list[dict[str, Any]]:
    """Every plugin of ``resolution`` that came with ``plugins`` (the connector's followers):
    them and each plugin they require that the resolver pulled in (``required``, transitively).

    Returns ``[{plugin, required_by, skills: [{id, description}]}]``; ``required_by`` is the
    plugin that pulled it in, ``None`` for a follower. A plugin the conversation already had
    for another reason (the agent's, a mode's) is not here: it did not join with these.
    """

    rows = {str(row["id"]): row for row in resolution.plugins}
    wanted: dict[str, str | None] = {pid: None for pid in plugins if pid in rows}
    grew = True
    while grew:
        grew = False
        for pid, row in rows.items():
            via = (row.get("provenance") or {}).get("via")
            if pid not in wanted and (row.get("provenance") or {}).get("source") == "required":
                if via in wanted:
                    wanted[pid] = str(via)
                    grew = True
    return [
        {
            "plugin": pid,
            "required_by": by,
            "skills": [
                {"id": str(skill["id"]), "description": str(skill.get("description") or "")}
                for skill in resolution.skills
                if skill.get("plugin") == pid
            ],
        }
        for pid, by in wanted.items()
    ]


def add_to_conversation(app: Any, session_id: str, connector_id: str) -> list[str]:
    """Add the connector's plugin to this conversation's delta, as a note-mode change.

    The same change ``PATCH /v1/sessions/{sid}/agent`` makes with ``apply: note``.
    Returns the plugin ids now in the conversation for the connector.
    """

    from clio_agent.connectors.follow import plugin_refs  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    if present := in_conversation(app, session_id, connector_id):
        return present
    refs = plugin_refs(connector_id, plugin_service(app).store.records())
    resolution = add_plugins(app, session_id, refs)
    trace.event(
        "PLUGINS",
        "connector_added_to_conversation connector=%s session=%s plugins=%s",
        connector_id,
        session_id,
        ",".join(refs),
    )
    return [row["id"] for row in resolution.plugins if row.get("follows") == connector_id]


def add_plugins(app: Any, session_id: str, refs: list[str]) -> Any:
    """Add ``refs`` to this conversation's delta as a note-mode change; the resolution.

    Raises :class:`ConnectorAddError` with the typed resolution reason when the
    conversation cannot take them (a defined subagent's, an unresolvable plugin).
    """

    from clio_agent.gact import session_warmup  # noqa: PLC0415
    from clio_agent.gact.agents import prompt_basis  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_RESOLUTION_KEY,
        SessionAgentUnavailable,
        pin_session_agent,
        session_delta,
    )
    from clio_agent.gact.plugin_update_follow import announce  # noqa: PLC0415
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    previous = str(((getattr(session, "metadata", None) or {}).get(AGENT_RESOLUTION_KEY)) or "")
    delta = session_delta(app, session_id).then(Delta(tuple(refs)))
    try:
        resolution = pin_session_agent(app, session_id, delta=delta)
    except SessionAgentUnavailable as exc:
        raise ConnectorAddError(exc.reason, str(exc)) from exc
    prompt_basis.hold_basis(app, session_id, previous)
    session_warmup.start_session_warmup(app, session_id, trigger="agent_changed")
    announce(app, session_id, previous, resolution, accepted=refs)
    return resolution


def open_session_ids(app: Any) -> list[str]:
    """Sessions someone is watching or a turn is running in."""

    bus = getattr(app.state, "bus", None)
    watched = set(getattr(bus, "_subs", {}) or {}) if bus is not None else set()
    runner = getattr(app.state, "turn_runner", None)
    running = set(runner.active_sessions()) if runner is not None else set()
    return sorted(sid for sid in watched | running if sid and app.state.sessions.get(sid))


def follow_in_open_sessions(app: Any) -> list[str]:
    """Bring every open conversation up to date; return the ones that changed."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_RESOLUTION_KEY,
        SessionAgentUnavailable,
        session_resolution,
    )

    changed: list[str] = []
    for sid in open_session_ids(app):
        before = str((app.state.sessions.get(sid).metadata or {}).get(AGENT_RESOLUTION_KEY) or "")
        try:
            session_resolution(app, sid)
        except SessionAgentUnavailable as exc:
            trace.event("PLUGINS", "connector_follow_failed session=%s reason=%s", sid, exc.reason)
            continue
        after = str((app.state.sessions.get(sid).metadata or {}).get(AGENT_RESOLUTION_KEY) or "")
        if after != before:
            changed.append(sid)
    return changed
