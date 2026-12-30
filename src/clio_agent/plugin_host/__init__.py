"""``PluginHost`` in the server: what a plugin's code reaches CLIO with, and all of it.

* :func:`host_for` makes the host of one run of a plugin's code: a tool call, a hook, a command
  or a data function. It holds what the plugin's class lists (``capabilities``) and nothing
  else, whoever wrote the plugin.
* :func:`serve_host_call` answers one ``host_call`` message of a plugin's process with it, and
  :class:`~clio_agent.plugin_host.remote.RemoteHost` is the host inside that process.

One module holds each capability. Each reads and writes the store that has the data already:
the conversation's event log, its transcript, the task history, the artifact registry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio._host_rules import HostAccess
    from clio_agent.plugin_host._host import ServerHost, host_for
    from clio_agent.plugin_host._scope import OpenedFile
    from clio_agent.plugin_host._serve import HostCalls, serve_host_call
    from clio_agent.plugin_host.remote import RemoteHost

#: Loaded on first use: a plugin's process takes ``RemoteHost`` and nothing of the server.
_FROM = {
    "HostAccess": "clio._host_rules",
    "HostCalls": "clio_agent.plugin_host._serve",
    "OpenedFile": "clio_agent.plugin_host._scope",
    "RemoteHost": "clio_agent.plugin_host.remote",
    "ServerHost": "clio_agent.plugin_host._host",
    "host_for": "clio_agent.plugin_host._host",
    "serve_host_call": "clio_agent.plugin_host._serve",
}


def __getattr__(name: str) -> Any:
    if name not in _FROM:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module  # noqa: PLC0415

    return getattr(import_module(_FROM[name]), name)


__all__ = [
    "HostAccess",
    "HostCalls",
    "OpenedFile",
    "RemoteHost",
    "ServerHost",
    "host_for",
    "serve_host_call",
]
