"""A plugin update reaches the conversations open now (host semantics HS3).

A session pins the plugin set it resolved (``plugins-and-composition.md``, "Sessions
are pinned"). When an installed plugin changes under that pin, from any process
(``clio-agent plugin update`` then ``plugin trust``, or the server's own routes), each
open conversation whose pin holds the older copy is pinned again. That is the change
``PATCH /v1/sessions/{sid}/agent`` makes: its servers mount from the new snapshot
(a changed executable part restarts the workspace fleet, drain-aware), its open plugin
tabs watch and read the server mounted now, and the UI gets ``session.updated``. The
model hears of it as a note-mode change, like a connector's
(:mod:`clio_agent.gact.connector_follow`).

A conversation started while the default marketplace installs holds CLIO's built-in
stand-in for its agent. The marketplace's own agent taking its place
(:func:`~clio_agent.gact.agents.resolution.promote_stand_in`) completes the start of that
conversation: it is not an update, and is not reported as one.

A copy that does not resolve yet (an update not yet trusted) leaves the session on
the copy it has; the next store change tries again. A conversation that is not open
is brought up to date when it is next opened or sent a message. Whoever changes the plugins of a
conversation, here or at the person's word, tells the app with :func:`announce`. Nothing here names a
plugin.

A peer the person added (:mod:`clio_agent.plugins.person_peers`) is a plugin too, built
from the configuration and not in the store. A change to it (its text, or what its
agent's card said when the person read it again) follows the same way. One the person
removed leaves, with the typed ``peer_removed`` row in the resolution, whether the
conversation or its agent's definition named it; added again, it comes back. A plugin
that was uninstalled stays in the copy the conversation runs until its agent is resolved
again (:mod:`clio_agent.plugins.named_gone`).

The plugin files of the person and of the conversation's project
(:mod:`clio_agent.plugins.personal`) follow the same way, without being named: one the person
accepts joins every open conversation it applies to (all of them, a project's, or those it was
added to: :mod:`clio_agent.gact.plugin_scope`), one they change moves on, and one whose
file is gone leaves. The files are looked at before each message, and every
:data:`FOLLOW_INTERVAL_S` while a conversation is open, which is also when the person is asked
about those that wait (:mod:`clio_agent.gact.plugin_questions`) and told of those with a mistake
(:mod:`clio_agent.gact.plugin_mistakes`). A plugin that only joins
reaches the model as a note, so the cached prompt stays; a changed one rebuilds it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import traceback
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.gact.tool_host import fleet_host
from clio_agent.plugins import authored, named_gone, person_peers
from clio_agent.runtime import trace

logger = logging.getLogger(__name__)

#: How often the plugin store and the open conversations are looked at, in seconds.
FOLLOW_INTERVAL_S = 2.0
PLUGIN_UPDATED = "plugin_updated"
#: How long a look may take before the log says where it is, and why it says so. While one look
#: waits, no other starts, so a plugin file saved meanwhile is asked about by the next message.
STALLED_AFTER_S = 10.0
FOLLOW_STALLED = "plugin_update_follow_stalled"


def _copy(row: Any) -> tuple[str, str, str]:
    get = row.get if isinstance(row, dict) else lambda name: getattr(row, name, "")
    return (
        str(get("root") or ""),
        str(get("executable_digest") or ""),
        str(get("text_digest") or ""),
    )


def _changes(
    resolution: Any, records: Iterable[Any], set_aside: Container[tuple[str, str]]
) -> list[tuple[str, bool]]:
    records = list(records)
    installed = {(record.marketplace, record.id): record for record in records}
    changes: list[tuple[str, bool]] = []
    for row in resolution.plugins:
        key = (str(row.get("marketplace")), str(row.get("id")))
        record = installed.get(key)
        if key in set_aside:  # this CLIO cannot use it any more (``plugins.not_read``)
            changes.append((key[1], True))
        elif record is not None and _copy(record) != _copy(row):
            changes.append((str(row["id"]), _copy(record)[1] != _copy(row)[1]))
    # A peer runs in no fleet: nothing of it is started from a plugin's copy.
    changes += [(peer, False) for peer in person_peers.changed(resolution, records)]
    return changes + [(plugin, False) for plugin in named_gone.back(resolution, records)]


@dataclass(frozen=True)
class _Files:
    """The plugin files that apply to a conversation, beside those its pin holds."""

    applied: frozenset[str] = frozenset()
    pinned: frozenset[str] = frozenset()
    revision: Any = None

    @property
    def differ(self) -> bool:
        return self.applied != self.pinned


def _by_ref(resolution: Any) -> dict[str, Any]:
    """The plugins of a resolution, by reference."""

    return {f"{row.get('marketplace')}/{row['id']}": row for row in resolution.plugins}


def _plugin_files(app: Any, session_id: str, pinned: Any, store: Any) -> _Files:
    from clio_agent.gact import plugin_scope  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import takes_plugin_files  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415

    applied: Iterable[str] = ()
    if takes_plugin_files(app, session_id):
        mine = session_plugins(app, session_id)
        applied = (*mine.applied(), *plugin_scope.used(app, session_id, mine))
    places = {name for name, entry in store.marketplaces().items() if entry.get("place")}
    held = [ref for ref in _by_ref(pinned) if ref.partition("/")[0] in places]
    return _Files(frozenset(applied), frozenset(held), store.revision())


@dataclass(frozen=True)
class _Moved:
    """What a new pin changed of a conversation's plugins, by reference."""

    joined: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    #: The plugins of either pin, by reference.
    before: Mapping[str, Any] = field(default_factory=dict)
    after: Mapping[str, Any] = field(default_factory=dict)

    @property
    def refs(self) -> list[str]:
        return [*self.joined, *self.changed, *self.left]

    @property
    def ids(self) -> list[str]:
        return [ref.partition("/")[2] for ref in self.refs]

    def rows(self, app: Any, session_id: str, accepted: Iterable[str] = ()) -> list[dict[str, Any]]:
        """The plugin files among them, and the marketplace plugins of ``accepted``, as
        ``session.updated`` tells the app: what became of each, whether the version before can
        be gone back to, the views it has and had not, and whether CLIO wrote it here."""

        from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415
        from clio_agent.gact.views import made_viewers  # noqa: PLC0415

        kinds = {ref: kind for kind in ("joined", "changed", "left") for ref in getattr(self, kind)}
        files = session_plugins(app, session_id)
        there = {row.ref: row for row in files.listed()}
        accepted = set(accepted)
        found = []
        for ref, kind in kinds.items():
            row = there.get(ref)
            if row is None and ref not in accepted:
                continue
            card = row.running_card if row is not None else None
            views, title = self._views(ref)
            found.append(
                {
                    "ref": ref,
                    "kind": kind,
                    "title": (card.title if card else "") or title or ref.partition("/")[2],
                    "can_undo": row is not None and row.can_undo,
                    "views": views,
                    "opens": made_viewers.opened_by(files.store, ref),
                    "made_here": self._made_in(app, files.store, ref) == session_id,
                }
            )
        return found

    def _views(self, ref: str) -> tuple[list[dict[str, Any]], str]:
        """The views ``ref`` has now and had not before, as its card's lines, and its title."""

        from clio_agent.plugin_host._declared import declared_by  # noqa: PLC0415
        from clio_agent.plugins.card import ViewLine, card  # noqa: PLC0415
        from clio_agent.plugins.findings import ManifestError  # noqa: PLC0415
        from clio_agent.plugins.source import SourceProblem  # noqa: PLC0415

        new, old = self.after.get(ref), self.before.get(ref)
        if new is None or not new.get("root"):
            return [], ""
        try:
            now = declared_by(new)
            had = card(declared_by(old)).lines if old and old.get("root") else ()
        # Another host's, a connector with no declaration to read, or its copy is gone by now.
        except (ManifestError, SourceProblem, OSError) as exc:
            logger.warning("plugin views not told reason=declaration_unread ref=%s: %r", ref, exc)
            return [], ""
        known = {line.key() for line in had if isinstance(line, ViewLine)}
        lines = [line for line in card(now).lines if isinstance(line, ViewLine)]
        return [it.model_dump(mode="json") for it in lines if it.key() not in known], now.title

    def _made_in(self, app: Any, store: Any, ref: str) -> str:
        """The conversation in which CLIO wrote the copy ``ref`` has now, or empty."""

        from clio_agent.gact.plugin_scope import conversation_of  # noqa: PLC0415

        market, _, plugin = ref.partition("/")
        row = self.after.get(ref)
        if row is None or not authored.in_place(market):
            return ""
        name = authored.record_name(market, plugin)
        found = authored.authorship(store.root, name, Path(str(row.get("root") or "")))
        return conversation_of(app, str((found or {}).get("session_id") or ""))


def _moved(before: Any, after: Any) -> _Moved:
    old, new = _by_ref(before), _by_ref(after)
    return _Moved(
        joined=[ref for ref in new if ref not in old],
        changed=[ref for ref in new if ref in old and _copy(new[ref]) != _copy(old[ref])],
        left=[ref for ref in old if ref not in new],
        before=old,
        after=new,
    )


def _has_answered(app: Any, session_id: str) -> bool:
    """Whether a model has read the conversation's prompt, so that one is cached."""

    return any(m.role == "assistant" for m in app.state.messages.get(session_id, []))


def _agent_changed(resolution: Any, agent_specs: Mapping[str, Any] | None) -> str:
    """Return the pinned agent ref if its installed blueprint spec changed."""

    if not agent_specs:
        return ""
    agent = getattr(resolution, "agent", None) or {}
    ref = str(agent.get("ref") or "")
    pinned_checksum = str(agent.get("spec_checksum") or "")
    if not ref or not pinned_checksum:
        return ""
    current = agent_specs.get(ref)
    if current is not None and str(getattr(current, "checksum", "") or "") != pinned_checksum:
        return ref
    return ""


def _restart_fleet(
    app: Any, session_id: str, records: list[Any], restarted: set[str] | None
) -> str:
    """Restart the fleets of the session's workspace still running an older plugin copy.

    Each goes through the same drain-aware restart a write-root grant asks for
    (:meth:`~clio_agent.tools.reaper.WorkspaceExecutorReaper.request_restart`): a live
    turn defers it to the turn's end, a conversation that is only on screen does not.
    A workspace without a root folder has fleets too (one per server set), so a rootless
    session is restarted the same way. ``restarted`` collects the fleet keys already
    restarted in this pass.
    """

    from clio_agent.gact.session_fleet import session_fleet_key  # noqa: PLC0415
    from clio_agent.tools.fleet_key import fleet_root  # noqa: PLC0415
    from clio_agent.tools.reaper import (  # noqa: PLC0415
        RESTART_DEFERRED_BUSY,
        RESTART_NO_RESIDENT,
        RESTART_RESTARTED_LIVE,
    )

    agent = fleet_host(app)
    reaper = getattr(agent, "_workspace_reaper", None)
    if reaper is None:
        return RESTART_NO_RESIDENT
    root = fleet_root(session_fleet_key(app, session_id))
    keys = [key for key in stale_fleets(app, records) if fleet_root(key) == root]
    outcomes: set[str] = set()
    for key in keys:
        if restarted is not None:
            if key in restarted:
                outcomes.add("shared")
                continue
            restarted.add(key)
        try:
            outcomes.add(str(reaper.request_restart(key)))
        except Exception:  # noqa: BLE001 - the stale-fleet pass after this one looks again
            logger.exception("plugin update fleet restart failed session=%s", session_id)
            outcomes.add("failed")
    for outcome in (RESTART_DEFERRED_BUSY, "failed", RESTART_RESTARTED_LIVE, "shared"):
        if outcome in outcomes:
            return outcome
    return RESTART_NO_RESIDENT


def publish_session(
    app: Any,
    session_id: str,
    plugins: list[str],
    files: list[dict[str, Any]],
    *,
    mistakes: list[dict[str, Any]] | None = None,
) -> None:
    """Tell the app of a conversation's plugins: which changed, what became of the plugin files
    among them, and with ``mistakes`` every file that has one now (:mod:`.plugin_mistakes`)."""

    from clio_agent.gact.events import Event  # noqa: PLC0415
    from clio_agent.gact.types import Session  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    bus = getattr(app.state, "bus", None)
    if session is None or bus is None:
        return
    payload = Session(**session.to_wire()).model_dump(exclude_none=True)
    bus.publish(
        Event(
            type="session.updated",
            session_id=session_id,
            payload={
                **payload,
                "reason": PLUGIN_UPDATED,
                "plugins": plugins,
                "files": files,
                **({} if mistakes is None else {"mistakes": mistakes}),
            },
        )
    )


def announce(
    app: Any, session_id: str, previous: str, resolution: Any, *, accepted: Iterable[str] = ()
) -> None:
    """Tell the app when a new pin changed which plugins a conversation has, or their versions.

    Args:
        app: The app.
        session_id: The conversation.
        previous: The digest it was pinned to before; empty for its first pin, which is no
            change.
        resolution: What it is pinned to now.
        accepted: The marketplace plugins the person said yes to here, by reference.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        pinned_resolution,
    )

    if not previous or previous == resolution.digest:
        return
    try:
        moved = _moved(pinned_resolution(app, previous), resolution)
    except SessionAgentUnavailable:  # what it had is not kept: the app reads everything again
        moved = _moved(resolution, resolution)
        publish_session(app, session_id, [], moved.rows(app, session_id))
        return
    if moved.refs:
        publish_session(app, session_id, moved.ids, moved.rows(app, session_id, accepted))


def follow_session(
    app: Any,
    session_id: str,
    restarted: set[str] | None = None,
    *,
    agent_specs: Mapping[str, Any] | None = None,
) -> list[str]:
    """Pin ``session_id`` again if a plugin or agent blueprint it holds was updated, or other
    plugin files apply to it now.

    ``restarted`` collects the fleet keys already restarted in this pass, so
    conversations sharing a fleet restart it once. Several callers may find one change at the
    same time (the look every :data:`FOLLOW_INTERVAL_S`, a message, the app reading the agent):
    the one that replaces the pin tells of it, and the others look again at what it pinned.
    """

    from clio_agent.gact.agents.resolution import PinReplaced  # noqa: PLC0415

    while True:
        try:
            return _follow(app, session_id, restarted, agent_specs)
        except PinReplaced:
            continue


def _follow(
    app: Any,
    session_id: str,
    restarted: set[str] | None,
    agent_specs: Mapping[str, Any] | None,
) -> list[str]:
    """One try of :func:`follow_session`. Raises ``PinReplaced`` when another was first."""

    from clio_agent.gact import plugin_tabs, session_warmup  # noqa: PLC0415
    from clio_agent.gact.agents import prompt_basis  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_REF_KEY,
        AGENT_RESOLUTION_KEY,
        SUBAGENT_KEY,
        SessionAgentUnavailable,
        pin_session_agent,
        pinned_resolution,
        plugin_service,
        promote_stand_in,
    )
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415
    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    metadata = getattr(session, "metadata", None) or {}
    previous = str(metadata.get(AGENT_RESOLUTION_KEY) or "")
    if not previous or metadata.get(SUBAGENT_KEY):
        return []
    store = plugin_service(app).store
    checked, revision = per_app_dict("plugin_store_checked", app=app), store.revision()
    changed = checked.get(session_id, revision) != revision
    checked[session_id] = revision
    if turn_running(app, session_id):
        if changed:
            trace.event("PLUGINS", "plugin_update_follow_deferred_busy session=%s", session_id)
        return []
    try:
        pinned = pinned_resolution(app, previous, str(metadata.get(AGENT_REF_KEY) or ""))
        promote_stand_in(app, session_id, pinned)
    except SessionAgentUnavailable:
        return []
    changes = _changes(pinned, store.records(session_project(app, session_id)), store.not_read())
    updated = [plugin for plugin, _executable in changes]
    files = _plugin_files(app, session_id, pinned, store)
    # One that does not fit this agent, or that the person took out here, stays out of the
    # new pin too: it is tried once for each state of the store.
    tried = per_app_dict("plugin_files_tried", app=app)
    files_differ = files.differ and tried.get(session_id) != (previous, files)
    specs = agent_specs if agent_specs is not None else store.agent_specs()
    changed_agent = _agent_changed(pinned, specs)
    if changed_agent and not plugin_service(app).is_bootstrap_standard(pinned):
        updated.append(changed_agent)
    if not updated and not files_differ:
        return []

    def basis(resolution: Any) -> dict[str, Any]:
        if resolution.digest == previous:
            return {}
        moved = _moved(pinned, resolution)
        only_joined = bool(moved.joined) and not (changes or changed_agent or moved.left)
        if only_joined and _has_answered(app, session_id):
            return prompt_basis.held_patch(app, session_id, previous)
        # In-place plugin/blueprint reloads replace existing prompt fragments or agent role,
        # so holding the pre-reload prompt basis would keep feeding stale v1 instructions.
        return prompt_basis.settled_patch(app, session_id)

    try:
        resolution = pin_session_agent(app, session_id, basis=basis, replaces=previous)
    except SessionAgentUnavailable as exc:
        trace.event(
            "PLUGINS",
            "plugin_update_follow_waiting session=%s plugins=%s reason=%s",
            session_id,
            ",".join(updated),
            exc.reason,
        )
        return []
    tried[session_id] = (resolution.digest, files)
    if resolution.digest == previous:
        return []
    moved = _moved(pinned, resolution)
    # Named by id, once: what an update brought in or took out too.
    if plugin_service(app).is_bootstrap_standard(pinned):
        # Its agent's own plugins complete its start; only the person's files are news.
        places = {name for name, entry in store.marketplaces().items() if entry.get("place")}
        mine = [ref for ref in moved.refs if ref.partition("/")[0] in places]
        updated = list(dict.fromkeys((*updated, *(ref.partition("/")[2] for ref in mine))))
    else:
        updated = list(dict.fromkeys((*updated, *moved.ids)))
    restarted_now = "unchanged"
    if any(executable for _plugin, executable in changes):
        restarted_now = _restart_fleet(app, session_id, store.every_installed_record(), restarted)
    session_warmup.start_session_warmup(app, session_id, trigger=PLUGIN_UPDATED)
    plugin_tabs.session_agent_changed(app, session_id)
    publish_session(app, session_id, updated, moved.rows(app, session_id))
    trace.event(
        "PLUGINS",
        "plugin_update_followed session=%s plugins=%s from=%s to=%s fleet=%s",
        session_id,
        ",".join(updated),
        previous,
        resolution.digest,
        restarted_now,
    )
    return updated


def follow_before_turn(app: Any, session_id: str) -> None:
    """Bring a conversation up to date between turns, and ask about the plugin files that wait.

    Called as a message arrives and each time the conversation is asked for its next turn,
    so also as a turn ends and before a scheduled or queued turn starts. A turn runs on one
    pin throughout, and a conversation nobody watches is not followed: without this its next
    turn would still run on what it had.
    """

    from clio_agent.gact import plugin_questions  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import SessionAgentUnavailable  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415

    if getattr(app.state, "plugin_service", None) is None:
        return
    try:
        plugin_questions.notice(app, session_project(app, session_id))
        follow_session(app, session_id)
        plugin_questions.ask_waiting(app, session_id)
    except (SessionAgentUnavailable, OSError, RuntimeError, ValueError):
        # The turn runs on the pin it has; what is wrong with the store fails on its own path.
        logger.exception("plugin update follow before a turn failed session=%s", session_id)


def stale_fleets(app: Any, records: Iterable[Any]) -> list[str]:
    """The resident fleets still running a plugin copy other than the installed one.

    A fleet's stdio servers carry ``PLUGIN_ROOT`` and ``PLUGIN_DATA``; the data folder
    names the plugin. A fleet nobody watches (warmed at start, a child's) is not reached
    by :func:`follow_session`, yet its server shares that plugin's data with the current
    copy, so it is restarted too, and its next start takes the installed copy
    (:mod:`clio_agent.plugins.installed_servers`).
    """

    from pathlib import Path  # noqa: PLC0415

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415

    agent = fleet_host(app)
    state = getattr(agent, "_workspace_state", None)
    if not callable(state):
        return []
    installed: dict[str, set[str]] = {}
    for record in records:
        installed.setdefault(str(record.id), set()).add(str(record.root))
    svc = getattr(getattr(app, "state", None), "plugin_service", None)
    store_root = getattr(getattr(svc, "store", None), "root", None) or plugin_store_root()
    data_root = Path(store_root) / "data"
    lock, executors, _leases = cast(tuple[Any, dict[str, Any], Any], state())
    with lock:
        fleets = list(executors.items())
    stale: list[str] = []
    for key, executor in fleets:
        for spec in (getattr(executor, "_clio_namespace_specs", None) or {}).values():
            env = getattr(spec, "env", None) or {}
            root, data = str(env.get("PLUGIN_ROOT") or ""), str(env.get("PLUGIN_DATA") or "")
            if not root or not data:
                continue
            try:
                plugin = Path(data).relative_to(data_root).as_posix()
            except ValueError:
                continue
            if installed.get(plugin) and root not in installed[plugin]:
                stale.append(str(key))
                break
    return stale


def _restart_stale_fleets(app: Any, store: Any, restarted: set[str] | None = None) -> None:
    from clio_agent.tools.reaper import restart_every_fleet_at  # noqa: PLC0415

    agent = fleet_host(app)
    reaper = getattr(agent, "_workspace_reaper", None)
    if reaper is None:
        return
    for key in stale_fleets(app, store.every_installed_record()):
        if restarted is not None and key in restarted:
            continue
        try:
            outcome = restart_every_fleet_at(agent, reaper, key)
        except Exception:  # noqa: BLE001 - the next store change looks again
            logger.exception("plugin update stale fleet restart failed fleet=%s", key)
            continue
        trace.event("PLUGINS", "plugin_update_stale_fleet fleet=%s outcome=%s", key, outcome)


def follow_open_sessions(app: Any, last: Any = None) -> tuple[Any, dict[str, list[str]]]:
    """Bring each open conversation onto the plugins installed now.

    Looks again only when the plugin store, the person's configuration (where their
    peers are) or the set of open conversations changed since ``last`` (the first value
    returned). Returns that key and, per session moved, the plugins whose update reached it.
    When the store changed, a resident fleet still
    running an older copy restarts as well (:func:`stale_fleets`). The plugin files of the open
    conversations are looked at every time, which is one walk over their sizes and times.
    A question about one of them that failed is asked again.
    """

    from clio_agent.gact import plugin_mistakes, plugin_questions  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.connector_follow import open_session_ids  # noqa: PLC0415
    from clio_agent.gact.project_plugins import session_project  # noqa: PLC0415
    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    store = plugin_service(app).store
    sessions = open_session_ids(app)
    for project in {session_project(app, sid) for sid in sessions}:
        plugin_questions.notice(app, project)
    plugin_mistakes.tell(app, sessions, store.revision())
    busy = tuple(sid for sid in sessions if turn_running(app, sid))
    failed = plugin_questions.failed_so_far(app)
    key = (store.revision(), tuple(sessions), busy, person_peers.revision(), failed)
    if key == last:
        return key, {}
    store_changed = not isinstance(last, tuple) or last[:1] != key[:1]
    if not sessions:
        if store_changed:
            _restart_stale_fleets(app, store)
        return key, {}
    agent_specs = store.agent_specs()
    moved: dict[str, list[str]] = {}
    restarted: set[str] = set()
    for session_id in sessions:
        try:
            updated = follow_session(app, session_id, restarted, agent_specs=agent_specs)
        except Exception:  # noqa: BLE001 - one session's failure must not stop the others
            logger.exception("plugin update follow failed session=%s", session_id)
            continue
        if updated:
            moved[session_id] = updated
    # The conversation used last is where the person is most likely to be.
    recent = sorted(sessions, key=lambda sid: _last_used(app, sid), reverse=True)
    for session_id in recent:
        plugin_questions.ask_waiting(app, session_id)
    if store_changed:  # last: closing a fleet waits for its servers, and no question does
        _restart_stale_fleets(app, store, restarted)
    return key, moved


def _last_used(app: Any, session_id: str) -> str:
    return str(getattr(app.state.sessions.get(session_id), "last_interaction_at", "") or "")


class _Look:
    """One look of the loop, which says in the log when it takes long, and where it is then."""

    def __init__(self) -> None:
        self._began = time.monotonic()
        self._thread = 0
        self._wait(STALLED_AFTER_S)

    def run(self, app: Any, last: Any) -> tuple[Any, dict[str, list[str]]]:
        self._thread = threading.get_ident()
        return follow_open_sessions(app, last)

    def over(self) -> None:
        self._timer.cancel()

    def _wait(self, seconds: float) -> None:
        self._timer = asyncio.get_running_loop().call_later(seconds, self._tell, seconds)

    def _tell(self, seconds: float) -> None:
        frame = sys._current_frames().get(self._thread)  # noqa: SLF001 - the one way to read it
        where = "".join(traceback.format_stack(frame)[-12:]) if frame else "no thread has it yet\n"
        logger.warning(
            "plugin update follow waits reason=%s waited_s=%.0f at:\n%s",
            *(FOLLOW_STALLED, time.monotonic() - self._began, where),
        )
        self._wait(seconds * 2)


async def _run(app: Any) -> None:
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

    last: Any = None
    while True:
        look = _Look()
        try:
            last, _moved = await run_off_loop(look.run, app, last)
        except Exception:  # noqa: BLE001 - the loop outlives one failed pass
            logger.exception("plugin update follow failed")
        finally:
            look.over()
        await asyncio.sleep(FOLLOW_INTERVAL_S)


def start(app: Any) -> asyncio.Task[None] | None:
    """Start following plugin updates on the running loop (an app with plugins only)."""

    if getattr(app.state, "plugin_service", None) is None:
        return None
    task = asyncio.create_task(_run(app), name="clio-plugin-update-follow")
    app.state.plugin_update_follow_task = task
    return task


__all__ = [
    "FOLLOW_INTERVAL_S",
    "follow_before_turn",
    "follow_open_sessions",
    "follow_session",
    "publish_session",
    "start",
]
