"""Give a desktop connector's server the desktop session's variables (HS2).

A CLIO started over SSH on Linux has none of the session's ``DISPLAY``,
``XAUTHORITY``, ``XDG_RUNTIME_DIR``, ``DBUS_SESSION_BUS_ADDRESS`` or
``WAYLAND_DISPLAY``, so a server that drives the desktop could not reach it. When the
spawn's connector entry has ``desktop`` set, the server starts with the variables of the
session CLIO found, for each one its environment does not already have. The one seam is
:func:`~clio_agent.tools.mcp_config.transport_for`, which fleets and the Extensions
check both build their stdio transports through. Windows and macOS add nothing.
"""

from __future__ import annotations

from collections.abc import MutableMapping

from clio_agent.connectors import state
from clio_agent.gact.infrastructure.desktop_probe import local_desktop


def with_desktop_session(connector: str, env: MutableMapping[str, str]) -> None:
    """Add to ``env`` the session variables a server of ``connector`` lacks, in place."""

    found = state.all_entries().get(connector) if connector else None
    if found is None or not found.desktop:
        return
    for key, value in local_desktop().variables().items():
        env.setdefault(key, value)
