"""Give a desktop connector's server the desktop session's variables (HS2).

A server does not inherit CLIO's environment, and a CLIO started over SSH on Linux has none of the session's ``DISPLAY``,
``XAUTHORITY``, ``XDG_RUNTIME_DIR``, ``DBUS_SESSION_BUS_ADDRESS`` or
``WAYLAND_DISPLAY``, so a server that drives the desktop could not reach it. When the
spawn's connector entry has ``desktop`` set, or says that it starts desktop applications
(``outside_sandbox``), the server starts with the session variables CLIO itself has, then
those of the session CLIO found, for each one its declaration does not set. The one seam is
:func:`~clio_agent.tools.mcp_config.transport_for`, which fleets and the Extensions
check both build their stdio transports through. Windows and macOS add nothing.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

from clio_agent.connectors import state
from clio_agent.gact.infrastructure.desktop_probe import local_desktop
from clio_agent.gact.infrastructure.desktop_session_env import SESSION_VARIABLES


def with_desktop_session(connector: str, env: MutableMapping[str, str]) -> None:
    """Add to ``env`` the session variables a server of ``connector`` lacks, in place."""

    found = state.all_entries().get(connector) if connector else None
    if found is None or not (found.desktop or found.outside_sandbox):
        return
    for key in SESSION_VARIABLES:
        if value := os.environ.get(key):
            env.setdefault(key, value)
    for key, value in local_desktop().variables().items():
        env.setdefault(key, value)
