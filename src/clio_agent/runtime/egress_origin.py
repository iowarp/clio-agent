"""Which conversation launched the fenced program behind an egress channel.

A fenced program's network questions (an unknown host in deny mode, a private UDP
destination) reach a person through one conversation. The conversation that should hear
them is the one whose turn launched the program, not whichever session of the workspace is
newest. Each per-child chokepoint channel is recorded here when it opens, with the calling
session and the root of its task tree (:mod:`clio_agent.tools.caller_scope`), and, for an
MCP server, the server it is a launch of (:func:`fence_ownership.server_identity`).

A program that outlives its launch (a detached visitor) keeps its launch's channel, so it
keeps that launch's conversation. A launch made outside any turn (boot discovery, a probe)
borrows the newest known conversation of a launch of the same server. When neither is
known, :func:`launcher` says why, and the caller keeps its own fallback.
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

#: Channels remembered (oldest forgotten first). A channel outlives its listener for a
#: tunnel already open on it, so it is not forgotten when the listener closes.
_MAX_CHANNELS = 1024


@dataclass(frozen=True)
class Origin:
    """The conversation a channel's program was launched from."""

    session: str
    root: str
    #: ``channel`` (its own launch) or ``server`` (another launch of the same server).
    via: str


@dataclass
class _Entry:
    session: str = ""
    root: str = ""
    server: str = ""


_LOCK = threading.Lock()
_CHANNELS: OrderedDict[str, _Entry] = OrderedDict()
#: Per server identity, its newest channel that has a conversation.
_SERVERS: dict[str, str] = {}


def _entry(child_id: str) -> _Entry:
    entry = _CHANNELS.get(child_id)
    if entry is None:
        entry = _CHANNELS[child_id] = _Entry()
        while len(_CHANNELS) > _MAX_CHANNELS:
            _CHANNELS.popitem(last=False)
    return entry


def opened(child_id: str, session: str, root: str) -> None:
    """Record that ``child_id`` opened in ``session``'s turn (``""``: outside any turn)."""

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


def clear() -> None:
    """Forget every channel (test isolation seam)."""

    with _LOCK:
        _CHANNELS.clear()
        _SERVERS.clear()


__all__ = [
    "REASON_CHANNEL_UNKNOWN",
    "REASON_LAUNCHED_OFF_TURN",
    "REASON_NO_CHANNEL",
    "Origin",
    "clear",
    "launcher",
    "opened",
    "serves",
]
