"""Per-child egress host allowlists for the network chokepoint (LaTeX ledger L6).

A child registered here may reach only these hosts, whatever the workspace gate says: a LaTeX
build reaches its pinned bundle and nothing else, a plugin's process the hosts of its plugin.
Keyed by the child's channel id; cleared when the child is released.
:mod:`clio_agent.runtime.net_chokepoint` consults it first.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable

#: Whether a child may reach a host that is not listed: its name, the port, and whether the
#: request is plain HTTP. It may wait for a person; the connection waits with it.
type Otherwise = Callable[[str, int, bool], bool]

_CHILD_HOSTS: dict[str, tuple[frozenset[str], Otherwise | None]] = {}
_CHILD_HOSTS_LOCK = threading.Lock()


def restrict_child_hosts(
    child_id: str, hosts: Iterable[str], *, otherwise: Otherwise | None = None
) -> None:
    """Limit ``child_id``'s egress to ``hosts`` (exact, case-insensitive host names), and to
    what ``otherwise`` says yes to."""
    with _CHILD_HOSTS_LOCK:
        _CHILD_HOSTS[child_id] = frozenset(host.lower() for host in hosts), otherwise


def release_child_hosts(child_id: str) -> None:
    """Drop ``child_id``'s host allowlist (idempotent)."""
    with _CHILD_HOSTS_LOCK:
        _CHILD_HOSTS.pop(child_id, None)


def _child_host_allowed(child_id: str, host: str, port: int, *, plain: bool) -> bool:
    with _CHILD_HOSTS_LOCK:
        limit = _CHILD_HOSTS.get(child_id) if child_id else None
    if limit is None:
        return True
    hosts, otherwise = limit
    return host.lower() in hosts or (otherwise is not None and otherwise(host, port, plain))


def named_by_child(child_id: str, host: str) -> bool:
    """Whether ``child_id`` was let through to ``host`` by a yes that already said it is on this
    computer or its network, so nobody is asked about that again.

    Only a name or an address that shows where it is counts: a name of the internet that stands
    for a private address was not approved as one.
    """
    from clio_agent.plugins.network_hosts import HostPlace, place_of  # noqa: PLC0415

    with _CHILD_HOSTS_LOCK:
        limit = _CHILD_HOSTS.get(child_id) if child_id else None
    asked = limit is not None and limit[1] is not None
    return asked and place_of(host) is not HostPlace.internet
