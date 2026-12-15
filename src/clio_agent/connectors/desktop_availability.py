"""Whether a connector that needs a desktop session works on this computer (HS2).

An entry with ``desktop`` lists the session kinds it works on. It is available on
CLIO's own machine when that machine's desktop (the Infrastructure probe's fact,
:mod:`clio_agent.gact.infrastructure.desktop_probe`) is one of them and CLIO can
reach it. Otherwise it is unavailable, with one typed reason from the closed set
below and the words a person reads. The desktop is read when asked (a read less than
a few seconds old is reused, so a list of connectors does not probe once per row);
nothing is kept across requests beyond that.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.connectors.entries import Entry
from clio_agent.gact.infrastructure.desktop_probe import local_desktop
from clio_agent.gact.infrastructure.models import DesktopFact

#: This computer has no desktop session at all.
NO_DESKTOP_SESSION = "no_desktop_session"
#: Its desktop is a kind the connector does not work on.
DESKTOP_KIND_NOT_SUPPORTED = "desktop_kind_not_supported"
#: Its desktop is the right kind, but a process CLIO starts cannot reach it.
DESKTOP_NOT_REACHABLE = "desktop_not_reachable"
#: CLIO could not read this computer's desktop (the probe's reason is in the trace).
DESKTOP_UNREADABLE = "desktop_unreadable"
REASONS = frozenset(
    {NO_DESKTOP_SESSION, DESKTOP_KIND_NOT_SUPPORTED, DESKTOP_NOT_REACHABLE, DESKTOP_UNREADABLE}
)
#: Typed refusal of an offer for a connector that is not available on this computer.
OFFER_REFUSAL = "connector_not_available_on_this_computer"

_NAMES = {"x11": "X11", "wayland": "Wayland", "windows": "Windows", "macos": "macOS"}


def kind_name(kind: str) -> str:
    """A session kind as a person writes it (``x11`` -> ``X11``)."""

    return _NAMES.get(kind, kind)


def _session(kind: str) -> str:
    name = kind_name(kind)
    return f"{'an' if name[0] in 'AEIOUX' else 'a'} {name} session"


def _list_words(kinds: tuple[str, ...]) -> str:
    names = [kind_name(kind) for kind in kinds]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


@dataclass(frozen=True)
class Unavailable:
    """Why a connector cannot be used on this computer."""

    reason: str
    message: str
    desktop: DesktopFact | None
    supports: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """The row's ``unavailable`` object."""
        return {"reason": self.reason, "message": self.message, "desktop": wire(self.desktop)}


def wire(fact: DesktopFact | None) -> dict[str, Any] | None:
    """A desktop fact as the API shows it: ``{"kind", "reachable"}``, null when unread."""

    return {"kind": fact.kind, "reachable": fact.reachable} if fact is not None else None


def decide(found: Entry, fact: DesktopFact | None) -> Unavailable | None:
    """``None`` when ``found`` works on a computer whose desktop is ``fact``."""

    if not found.desktop:
        return None
    supported = _list_words(found.desktop)
    if fact is None:
        return Unavailable(
            DESKTOP_UNREADABLE,
            "CLIO could not read whether this computer has a desktop session, and this "
            f"connector works on {supported}.",
            None,
            found.desktop,
        )
    if fact.kind == "none":
        return Unavailable(
            NO_DESKTOP_SESSION, "This computer has no desktop session.", fact, found.desktop
        )
    if fact.kind not in found.desktop:
        return Unavailable(
            DESKTOP_KIND_NOT_SUPPORTED,
            f"This computer runs {_session(fact.kind)}, and this connector works on {supported}.",
            fact,
            found.desktop,
        )
    if not fact.reachable:
        return Unavailable(
            DESKTOP_NOT_REACHABLE,
            f"This computer has {_session(fact.kind)}, but CLIO is not running inside it "
            "and cannot reach it from where it runs.",
            fact,
            found.desktop,
        )
    return None


def unavailable(found: Entry) -> Unavailable | None:
    """Why ``found`` cannot be used on CLIO's own machine now, else ``None``."""

    if not found.desktop:
        return None
    return decide(found, local_desktop().fact)


def desktop_of(found: Entry) -> dict[str, Any] | None:
    """This computer's desktop as ``{"kind", "reachable"}`` for a connector that has
    ``desktop`` set (the offer results carry it); ``None`` for any other connector."""

    return wire(local_desktop().fact) if found.desktop else None


def with_desktop(found: Entry, result: Mapping[str, Any]) -> dict[str, Any]:
    """``result`` with this computer's ``desktop`` when the connector declares one."""

    if not found.desktop:
        return dict(result)
    return {**result, "desktop": desktop_of(found)}


def offer_refusal(found: Entry, why: Unavailable) -> dict[str, Any]:
    """The offer's result for an unavailable connector: shown at once, no card."""

    return {
        "refusal": OFFER_REFUSAL,
        "connector": found.id,
        "connector_name": found.name,
        "reason": why.reason,
        "message": f"{found.name} cannot be added on this computer. {why.message}",
        "desktop": wire(why.desktop),
        "supports": list(why.supports),
    }
