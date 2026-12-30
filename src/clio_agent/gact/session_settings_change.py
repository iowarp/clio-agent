"""Changing a session's settings after it was made: ``PATCH /v1/sessions/{sid}/settings``.

The body is ``{key: value | null}`` with the keys and values of the ``settings`` block of
``POST /v1/sessions`` (:mod:`clio_agent.gact.session_settings`), checked and refused the
same way. A key that is not named keeps its value, a named one is replaced whole, and
``null`` clears it, so the server's own value applies again. The change is kept on the root
session, whichever session of the tree is named, and is all or nothing.

While a turn of the tree runs, a key in :data:`READ_WHEN_USED` can still change: its
readers ask for it at each use, so the next use has the new value. Every other key is read
once when a turn starts, so changing it would give one tree two values at the same time:
it is refused with :data:`SETTING_TURN_RUNNING` until the tree is idle. A key nobody lists
here is refused as well.

A change publishes :data:`UPDATED_EVENT` on the stream of the root and of the session
named. It is a refresh hint: ``{session_id, root_session_id, keys}``.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.events import Event
from clio_agent.gact.session_settings import (
    ELIGIBLE,
    SESSION_SETTINGS_KEY,
    SettingRefused,
    requested_settings,
)
from clio_agent.gact.unattended import is_unattended, run_root
from clio_agent.gact.unattended_trust import TRUST_KEY
from clio_agent.hooks._mode import MODE_KEY

SETTING_TURN_RUNNING = "session_setting_turn_running"
UPDATED_EVENT = "session.settings.updated"

#: The keys that can change while a turn runs:
#:
#: * ``tools.permissions``: the permission gate asks at every call, so a tool denied now is
#:   refused at its next call. A tool that was denied when the turn began is offered to the
#:   model again from the next turn.
#: * ``fleet.fast``: asked for at every helper call.
#: * ``fleet.subagents``: asked for when a subagent starts. One already running keeps its model.
#: * ``hooks.mode``: asked for whenever hooks are due, so one that breaks the agent can be
#:   switched off while it does.
#: * ``trust.unattended``: asked for at every question of trust nobody is there for.
READ_WHEN_USED = frozenset(
    {"tools.permissions", "fleet.fast", "fleet.subagents", MODE_KEY, TRUST_KEY}
)

#: A change reads the stored block and writes it back.
_changing = threading.Lock()


def fixed_while_running() -> list[str]:
    """The keys that cannot change while a turn of the session's tree runs."""

    return [key for key in ELIGIBLE if key not in READ_WHEN_USED]


def turn_running(app: Any, session_id: str) -> bool:
    """Whether any session of ``session_id``'s tree is on a turn."""

    runner = getattr(app.state, "turn_runner", None)
    root = run_root(app, session_id)
    if runner is None or root is None:
        return False
    for sid in runner.active_sessions():
        other = run_root(app, sid) if runner.working(sid) else None
        if other is not None and other.id == root.id:
            return True
    return False


def change_settings(app: Any, session_id: str, changes: Mapping[str, Any]) -> list[str]:
    """Apply ``changes`` to the tree of ``session_id``; the keys whose value changed.

    Raises:
        SettingRefused: As at creation, or :data:`SETTING_TURN_RUNNING`. Nothing changes.
    """

    checked = requested_settings(changes, unattended=is_unattended(app, session_id))
    with _changing:
        root = run_root(app, session_id)
        stored = dict((root.metadata or {}).get(SESSION_SETTINGS_KEY) or {})
        # ``checked`` leaves out a key given as null, which clears it.
        after = {key: value for key, value in stored.items() if key not in changes} | checked
        changed = [key for key in changes if stored.get(key) != after.get(key)]
        fixed = [key for key in changed if key not in READ_WHEN_USED]
        if fixed and turn_running(app, root.id):
            raise SettingRefused(
                SETTING_TURN_RUNNING,
                f"{', '.join(fixed)} cannot change while the agent works, because a turn reads "
                "it once when it starts; wait for the turn to finish or stop it, then try again",
                keys=fixed,
            )
        if changed:
            app.state.sessions.update(root.id, metadata_patch={SESSION_SETTINGS_KEY: after})
    if changed:
        payload = {"session_id": session_id, "root_session_id": root.id, "keys": changed}
        for sid in dict.fromkeys((root.id, session_id)):
            app.state.bus.publish(Event(type=UPDATED_EVENT, session_id=sid, payload=payload))
    return changed


__all__ = [
    "READ_WHEN_USED",
    "SETTING_TURN_RUNNING",
    "UPDATED_EVENT",
    "change_settings",
    "fixed_while_running",
    "turn_running",
]
