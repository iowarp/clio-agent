"""Network permission answers that hold past the connection they were given for.

A client rarely opens one connection: ssh retries, and a batch scheduler's command line opens
a new connection for every submit, query and status check. Asking the person each time would
repeat the same question many times in one turn, so an answer to a ``network_egress`` ask is
remembered for a while:

* "Deny" holds for that host for the rest of the turn it was given in, so retries fail at once.
* "Allow once" holds for that host and port for the rest of the turn.
* "Allow for this session" holds for that host and port while the same session stays active.
* An "Allow" also covers the child sessions the session started (a delegate, or the agent that
  answers a plugin's question), since they do part of the same work.
* "Allow for this workspace" is a ``host_pattern`` policy (permission_policies), not held here.

A connection a plugin's page opens (a Test on the Compute page) runs in no turn. Its "Deny" and
"Allow once" then hold for :data:`TURNLESS_HOLD_S`, long enough to cover the retries of the
action the person answered, and the next action asks again; without a turn to end them they
would otherwise hold until the server restarts.

A person's own click can be the answer too. A plugin's button may declare where its action
connects (:mod:`egress_declared`): the person picked that computer and pressed the button, so
the connections to exactly those destinations go through without an ask for
:data:`PICKED_HOLD_S`. Any other destination still asks.

A workspace ``host_pattern`` policy is consulted before any held answer, so a policy the person
adds always decides. Nothing here is saved: a server restart forgets every held answer.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from clio_agent.errors import ClioError

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)
_LOCK = threading.Lock()
#: How long a turn-less answer holds, in seconds (module doc).
TURNLESS_HOLD_S = 60.0
#: ``(workspace_id, host, write)`` → the ``(session_id, turn_id, until)`` the "Deny" belongs to;
#: ``until`` is the monotonic time a turn-less answer stops holding, else ``None``.
_DENIED: dict[tuple[str, str, bool], tuple[str, str, float | None]] = {}
#: ``(workspace_id, host, port, write)`` → ``(session_id, turn_id, until)``; ``turn_id`` is
#: ``None`` for an answer that holds for the session.
_ALLOWED: dict[tuple[str, str, int, bool], tuple[str, str | None, float | None]] = {}
#: How many parent links :func:`_descends_from` follows (a guard against a cyclic record).
_MAX_LINEAGE = 16
#: How long a person's click holds for the destinations its button declared, in seconds: the
#: action's connections and their retries (a relay Test waits up to 90 s for an answer).
PICKED_HOLD_S = 120.0
#: root session id → ``{(host, port): until}``: destinations the person's click approved.
_PICKED: dict[str, dict[tuple[str, int], float]] = {}


def running_turn_id(app: "FastAPI", session_id: str) -> str:
    """The id of the turn running on ``session_id`` now, or ``""`` when it is idle."""
    runner = getattr(app.state, "turn_runner", None)
    if runner is None or not session_id:
        return ""
    handle = runner.handle(session_id)
    return str(getattr(handle, "turn_id", "") or "") if handle is not None else ""


def _turn_hold(app: "FastAPI", session_id: str) -> tuple[str, float | None]:
    """The running turn an answer holds for, and when it stops holding if there is none."""
    turn = running_turn_id(app, session_id)
    return turn, (None if turn else time.monotonic() + TURNLESS_HOLD_S)


def _still_turn(app: "FastAPI", session_id: str, turn: str, until: float | None) -> bool:
    """Whether a held turn answer still holds: its turn runs, or its turn-less time is left."""
    if until is not None:
        return time.monotonic() < until and not running_turn_id(app, session_id)
    return running_turn_id(app, session_id) == turn


def denied_this_turn(app: "FastAPI", workspace_id: str, host: str, write: bool) -> bool:
    """Whether the person denied ``host`` earlier in the turn that is still running."""
    key = (workspace_id, host, write)
    with _LOCK:
        held = _DENIED.get(key)
    if held is None:
        return False
    if _still_turn(app, held[0], held[1], held[2]):
        return True
    with _LOCK:
        if _DENIED.get(key) == held:
            _DENIED.pop(key, None)
    return False


def hold_denial(app: "FastAPI", workspace_id: str, host: str, write: bool, session_id: str) -> None:
    """Remember a "Deny" for ``host`` until the turn running on ``session_id`` ends."""
    turn, until = _turn_hold(app, session_id)
    with _LOCK:
        _DENIED[(workspace_id, host, write)] = (session_id, turn, until)


def allowed_still(
    app: "FastAPI", workspace_id: str, host: str, port: int, write: bool, session_id: str
) -> bool:
    """Whether an earlier "Allow" for ``host:port`` still covers this connection.

    ``session_id`` is the session the connection is attributed to now. The answer covers the
    session it was given in and the sessions that session started (a delegated or elicitation
    child doing part of the same work); it ends with its turn, not when another session asks.
    A read connection the person just picked on a page (:func:`picked_by_person`) is covered too.
    """
    if not write and picked_by_person(app, host, port, session_id):
        return True
    key = (workspace_id, host, port, write)
    with _LOCK:
        held = _ALLOWED.get(key)
    if held is None:
        return False
    held_session, held_turn, until = held
    if held_turn is not None and not _still_turn(app, held_session, held_turn, until):
        with _LOCK:
            if _ALLOWED.get(key) == held:
                _ALLOWED.pop(key, None)
        return False
    return session_id == held_session or _descends_from(app, session_id, held_session)


def _descends_from(app: "FastAPI", session_id: str, ancestor: str) -> bool:
    """Whether ``ancestor`` is on ``session_id``'s chain of parent sessions."""
    sessions = getattr(app.state, "sessions", None)
    current = session_id
    for _ in range(_MAX_LINEAGE):
        if sessions is None or not current:
            return False
        try:
            record = sessions.get(current)
        except (ClioError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
            # The session store could not be read: the answer does not reach this session.
            logger.warning("egress hold lineage unreadable session=%s error=%r", current, exc)
            return False
        current = str(getattr(record, "parent_session_id", "") or "") if record else ""
        if current and current == ancestor:
            return True
    return False


def hold_allow(
    app: "FastAPI",
    workspace_id: str,
    host: str,
    port: int,
    write: bool,
    session_id: str,
    *,
    for_session: bool,
) -> None:
    """Remember an "Allow" for ``host:port``: for the running turn, or for the session."""
    turn, until = (None, None) if for_session else _turn_hold(app, session_id)
    with _LOCK:
        _ALLOWED[(workspace_id, host, port, write)] = (session_id, turn, until)


def root_session(app: "FastAPI", session_id: str) -> str:
    """The first session of ``session_id``'s chain of parents (itself when it has none)."""
    sessions = getattr(app.state, "sessions", None)
    current = session_id
    for _ in range(_MAX_LINEAGE):
        try:
            record = sessions.get(current) if sessions is not None and current else None
        except (ClioError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
            logger.warning("egress hold lineage unreadable session=%s error=%r", current, exc)
            return current
        parent = str(getattr(record, "parent_session_id", "") or "") if record else ""
        if not parent:
            return current
        current = parent
    return current


def hold_picked(app: "FastAPI", session_id: str, destinations: list[tuple[str, int]]) -> str:
    """Hold the person's click for exactly ``destinations``; return the session it holds for.

    It holds for the root of ``session_id``'s chain, since a connection's ask goes to the root
    of the conversation that caused it (``egress_workspace.ask_session``).
    """
    root = root_session(app, session_id)
    until = time.monotonic() + PICKED_HOLD_S
    hosts = {host for host, _port in destinations}
    with _LOCK:
        held = _PICKED.setdefault(root, {})
        for host, port in destinations:
            held[(host, port)] = until
        # The click is newer than an earlier "Deny" for the same computer: it decides now.
        for key in [key for key in _DENIED if key[1] in hosts and not key[2]]:
            _DENIED.pop(key, None)
    return root


def picked_by_person(app: "FastAPI", host: str, port: int, session_id: str) -> bool:
    """Whether the person's click approved ``host:port`` for ``session_id``'s work."""
    now = time.monotonic()
    with _LOCK:
        for root, held in list(_PICKED.items()):
            for key, until in list(held.items()):
                if until <= now:
                    held.pop(key, None)
            if not held:
                _PICKED.pop(root, None)
        roots = [root for root, held in _PICKED.items() if (host, port) in held]
    return any(session_id == root or _descends_from(app, session_id, root) for root in roots)


def clear() -> None:
    """Forget every held answer (test isolation seam)."""
    with _LOCK:
        _DENIED.clear()
        _ALLOWED.clear()
        _PICKED.clear()


__all__ = [
    "PICKED_HOLD_S",
    "TURNLESS_HOLD_S",
    "allowed_still",
    "clear",
    "denied_this_turn",
    "hold_allow",
    "hold_denial",
    "hold_picked",
    "picked_by_person",
    "root_session",
    "running_turn_id",
]
