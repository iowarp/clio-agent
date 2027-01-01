"""Which conversation caused the egress on a fenced program's channel.

A fenced program's network questions (an unknown host in deny mode, a private UDP
destination) reach a person through one conversation. The conversation that should hear
them is the one whose call caused the egress, not whichever session of the workspace is
newest. One server's channel serves every conversation that calls it (a proxied fleet
server is launched once and reused), so the channel's launch is not enough.
:func:`caused_by` answers, in order:

* ``flow``: a UDP association remembers the calls using the channel when it opened
  (:func:`flow_opened`), so a detached visitor's punch keeps the call that started it;
* ``call``: the in-flight calls on the channel (:func:`net_refusals.callers`, including
  work that outlasts its call). With calls from several conversations at once the gate
  cannot tell which one sent it: the earliest call is chosen, with
  :data:`REASON_CALLS_OVERLAP` and the candidates;
* the launch (:func:`launcher`) when no call is involved, with :data:`REASON_NO_CALL`.

Each per-child chokepoint channel is recorded when it opens, with the calling session and
the root of its task tree (:mod:`clio_agent.tools.caller_scope`), and, for an MCP server,
the server it is a launch of (:func:`fence_ownership.server_identity`). A launch made
outside any turn (boot discovery, a probe) borrows the newest known conversation of a
launch of the same server. A channel shared outside tool calls (the browser) records the
conversation driving it again with :func:`opened` each time one drives it. When nothing
is known, :func:`launcher` says why, and the caller keeps its own fallback.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass

#: The connection came in on the shared, unattributed listener.
REASON_NO_CHANNEL = "egress_origin_no_channel"
#: The channel was never recorded (it was opened by a path that records no origin).
REASON_CHANNEL_UNKNOWN = "egress_origin_channel_unknown"
#: The channel was opened outside a turn, and no launch of its server has a conversation.
REASON_LAUNCHED_OFF_TURN = "egress_origin_launched_off_turn"
#: No call was using the channel (a detached program's TCP after its call returned):
#: the conversation that launched or last drove the channel hears it.
REASON_NO_CALL = "egress_origin_no_call"
#: Calls from several conversations used the channel at once: the earliest was chosen.
REASON_CALLS_OVERLAP = "egress_origin_calls_overlap"

#: Channels remembered (oldest forgotten first). A channel outlives its listener for a
#: tunnel already open on it, so it is not forgotten when the listener closes.
_MAX_CHANNELS = 1024
#: UDP flows remembered (oldest forgotten first); a flow is forgotten when it closes.
_MAX_FLOWS = 1024


@dataclass(frozen=True)
class Origin:
    """The conversation an egress on a channel is attributed to."""

    session: str
    root: str
    #: ``flow`` / ``call`` (the call that caused it), ``channel`` (its own launch or the
    #: conversation driving it) or ``server`` (another launch of the same server).
    via: str
    #: Why the call could not be told apart (``""`` when it could).
    reason: str = ""
    #: The roots of the other conversations that were calling at the time.
    candidates: tuple[str, ...] = ()


@dataclass
class _Entry:
    session: str = ""
    root: str = ""
    server: str = ""


_LOCK = threading.Lock()
_CHANNELS: OrderedDict[str, _Entry] = OrderedDict()
#: Per server identity, its newest channel that has a conversation.
_SERVERS: dict[str, str] = {}
#: Per UDP flow (association group), the calls on its channel when it opened.
_FLOWS: OrderedDict[str, list[tuple[float, str, str]]] = OrderedDict()


def _entry(child_id: str) -> _Entry:
    entry = _CHANNELS.get(child_id)
    if entry is None:
        entry = _CHANNELS[child_id] = _Entry()
        while len(_CHANNELS) > _MAX_CHANNELS:
            _CHANNELS.popitem(last=False)
    return entry


def opened(child_id: str, session: str, root: str) -> None:
    """Record that ``child_id`` opened in, or is now driven by, ``session``'s turn
    (``""``: outside any turn)."""

    if not child_id:
        return
    with _LOCK:
        entry = _entry(child_id)
        entry.session, entry.root = session, root or session
        if entry.server and session:
            _SERVERS[entry.server] = child_id


def serves(child_id: str, identity: str) -> None:
    """Record that ``child_id`` is the channel of a launch of the server ``identity``."""

    if not child_id or not identity:
        return
    with _LOCK:
        entry = _entry(child_id)
        entry.server = identity
        if entry.session:
            _SERVERS[identity] = child_id


def server_of(child_id: str) -> str:
    """The identity of the server ``child_id`` is a launch of, or ``""``."""

    with _LOCK:
        entry = _CHANNELS.get(child_id)
        return entry.server if entry is not None else ""


def launcher(child_id: str) -> tuple[Origin | None, str]:
    """``(origin, "")`` for the conversation that launched ``child_id``'s program, else
    ``(None, reason)``."""

    if not child_id:
        return None, REASON_NO_CHANNEL
    with _LOCK:
        entry = _CHANNELS.get(child_id)
        if entry is None:
            return None, REASON_CHANNEL_UNKNOWN
        if entry.session:
            return Origin(entry.session, entry.root, "channel"), ""
        other = _CHANNELS.get(_SERVERS.get(entry.server, "")) if entry.server else None
        if other is not None and other.session:
            return Origin(other.session, other.root, "server"), ""
    return None, REASON_LAUNCHED_OFF_TURN


def flow_opened(group: str, child_id: str) -> None:
    """Remember the calls using ``child_id`` as UDP flow ``group`` opens: its cause."""

    from clio_agent.runtime import net_refusals  # noqa: PLC0415

    if not group:
        return
    calls = net_refusals.callers(child_id) if child_id else []
    with _LOCK:
        _FLOWS[group] = calls
        while len(_FLOWS) > _MAX_FLOWS:
            _FLOWS.popitem(last=False)


def flow_closed(group: str) -> None:
    """Forget UDP flow ``group``."""

    with _LOCK:
        _FLOWS.pop(group, None)


def caused_by(child_id: str, group: str = "") -> tuple[Origin | None, str]:
    """``(origin, "")`` for the conversation whose call caused an egress on ``child_id``
    (in UDP flow ``group``, if any), else ``(None, reason)``: see the module docstring."""

    from clio_agent.runtime import net_refusals  # noqa: PLC0415

    with _LOCK:
        flow = _FLOWS.get(group) if group else None
    if flow is not None:  # the flow's own cause, even when no call was running then
        calls, via = flow, "flow"
    else:
        calls, via = (net_refusals.callers(child_id) if child_id else []), "call"
    if calls:
        _, session, root = calls[0]
        root = root or session
        others = tuple(dict.fromkeys(r or s for _, s, r in calls if (r or s) != root))
        return Origin(session, root, via, REASON_CALLS_OVERLAP if others else "", others), ""
    origin, reason = launcher(child_id)
    if origin is None:
        return None, reason
    return Origin(origin.session, origin.root, origin.via, REASON_NO_CALL), ""


def clear() -> None:
    """Forget every channel (test isolation seam)."""

    with _LOCK:
        _CHANNELS.clear()
        _SERVERS.clear()
        _FLOWS.clear()


__all__ = [
    "REASON_CALLS_OVERLAP",
    "REASON_CHANNEL_UNKNOWN",
    "REASON_LAUNCHED_OFF_TURN",
    "REASON_NO_CALL",
    "REASON_NO_CHANNEL",
    "Origin",
    "caused_by",
    "clear",
    "flow_closed",
    "flow_opened",
    "launcher",
    "opened",
    "server_of",
    "serves",
]
