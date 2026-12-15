"""Which desktop session a Linux account has, from what logind and the sockets say.

The decision is one pure function over a :class:`LinuxSnapshot`, so the local read
(:mod:`~clio_agent.gact.infrastructure.desktop_probe`) and the SSH probe's lines
reach the same answer:

* a graphical logind session of the account (class ``user``, type ``x11`` or
  ``wayland``, state ``active`` or ``online``, not remote) is the desktop. A process
  CLIO starts outside it still reaches it while its display socket exists, since the
  display and session bus can be bound from ``/run/user/<uid>``;
* with no such session (an ``Xvfb``, a headless compositor), the process's own
  ``WAYLAND_DISPLAY`` or ``DISPLAY`` counts when its socket is live, else a Wayland
  socket of the account's runtime directory, else an X11 socket the account owns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from clio_agent.gact.infrastructure.models import DesktopFact

LinuxKind = Literal["none", "x11", "wayland"]
#: ``logind`` session states of a session someone can be using.
LIVE_STATES = frozenset({"active", "online"})
_DISPLAY_NUMBER = re.compile(r"^:(\d+)(?:\.\d+)?$")


@dataclass(frozen=True)
class LinuxSession:
    """One logind session of the account (``loginctl show-session``)."""

    id: str
    type: str = ""
    klass: str = ""
    state: str = ""
    remote: bool = False
    #: The X display logind records for an X11 session (``:0``), else empty.
    display: str = ""
    leader: int | None = None

    @property
    def graphical(self) -> bool:
        """Whether this is a desktop session someone can be using."""
        return (
            self.klass == "user"
            and self.type in {"x11", "wayland"}
            and self.state in LIVE_STATES
            and not self.remote
        )


@dataclass(frozen=True)
class LinuxSnapshot:
    """What was read on a Linux target; every list holds only sockets that exist."""

    sessions: tuple[LinuxSession, ...] = ()
    #: X11 display numbers (``/tmp/.X11-unix/X<n>``) and whether the account owns each.
    x11_sockets: tuple[tuple[str, bool], ...] = ()
    #: Wayland socket names (``wayland-0``) in the account's runtime directory.
    wayland_sockets: tuple[str, ...] = ()
    #: The probing process's own ``DISPLAY`` and ``WAYLAND_DISPLAY`` ("" when unset).
    own_display: str = ""
    own_wayland: str = ""
    #: ``loginctl`` could not list sessions (a failure, not an absence of logind).
    sessions_unread: bool = False


@dataclass(frozen=True)
class LinuxChoice:
    """The session found: its kind, whether CLIO can reach it, and where it lives."""

    kind: LinuxKind
    reachable: bool
    session: LinuxSession | None = None
    #: The X display (``:0``) and Wayland socket name to use, "" when none is known.
    display: str = ""
    wayland: str = ""
    #: ``none`` is a verdict only when the session list could be read.
    unread: bool = False

    @property
    def fact(self) -> DesktopFact:
        """The wire fact for this choice."""
        return DesktopFact(kind=self.kind, reachable=self.reachable)


def display_number(display: str) -> str:
    """``:0.0`` -> ``0``; "" for a display that is not a local one (``host:10.0``)."""

    found = _DISPLAY_NUMBER.match(display.strip())
    return found.group(1) if found else ""


def _x_display(snapshot: LinuxSnapshot, preferred: str = "") -> str:
    numbers = [number for number, _owned in snapshot.x11_sockets]
    wanted = display_number(preferred)
    if wanted and wanted in numbers:
        return f":{wanted}"
    return f":{numbers[0]}" if numbers else ""


def _graphical_choice(session: LinuxSession, snapshot: LinuxSnapshot) -> LinuxChoice:
    wayland = snapshot.wayland_sockets[0] if snapshot.wayland_sockets else ""
    display = _x_display(snapshot, session.display)
    if session.type == "x11":
        return LinuxChoice("x11", bool(snapshot.x11_sockets), session, display=display)
    return LinuxChoice("wayland", bool(wayland), session, display=display, wayland=wayland)


def decide_linux(snapshot: LinuxSnapshot) -> LinuxChoice:
    """The account's desktop session, and whether a process CLIO starts reaches it."""

    graphical = sorted(
        (session for session in snapshot.sessions if session.graphical),
        key=lambda session: session.state != "active",
    )
    if graphical:
        return _graphical_choice(graphical[0], snapshot)
    own_number = display_number(snapshot.own_display)
    wayland = snapshot.wayland_sockets[0] if snapshot.wayland_sockets else ""
    if snapshot.own_wayland and snapshot.own_wayland in snapshot.wayland_sockets:
        return LinuxChoice(
            "wayland", True, display=_x_display(snapshot), wayland=snapshot.own_wayland
        )
    if own_number and any(number == own_number for number, _owned in snapshot.x11_sockets):
        return LinuxChoice("x11", True, display=f":{own_number}")
    if wayland:
        return LinuxChoice("wayland", True, display=_x_display(snapshot), wayland=wayland)
    owned = [number for number, mine in snapshot.x11_sockets if mine]
    if owned:
        return LinuxChoice("x11", True, display=f":{owned[0]}")
    return LinuxChoice("none", False, unread=snapshot.sessions_unread)
