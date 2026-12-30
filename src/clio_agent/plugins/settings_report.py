"""A plugin's settings as a script run reports them: each value its servers read.

A plugin's MCP servers (``mcp.json``) read secrets and settings by name
(:mod:`clio_agent.plugins.server_variables`). When a script run trusts a plugin it cannot
ask for any of them, so it says what each one is: set, empty, or falling back to the plugin's
default, and how to give it. A value is never reported, only whether there is one; the
default is the plugin's own text from its files.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.server_variables import owner_row, server_variables, values
from clio_agent.plugins.servers import OWNER_KEY


def plugin_settings(record: PluginRecord, run: str = "") -> list[dict[str, Any]]:
    """Each name the servers of ``record`` read: ``{name, server, state, default, secret}``.

    ``state`` is ``set`` (the person or the script gave it), ``default`` (nobody did, and the
    plugin has one) or ``empty`` (neither: the server does not start).

    Args:
        record: The plugin.
        run: The :mod:`~clio_agent.run_secrets` token of the conversation it is for.
    """

    rows = server_variables(record)
    defaults = {row.name: row.default for row in rows if not row.secret}
    given: set[str] = set()
    for entry in record.mcp_servers.values():
        if owner := owner_row(record, entry).get(OWNER_KEY):
            found = values({"plugin": record.id, **owner}, run=run).given
            given |= {name for name, value in found.items() if value != defaults.get(name)}
    return [
        {
            "name": row.name,
            "server": row.servers[0],
            "state": "set" if row.name in given else "empty" if row.required else "default",
            "default": row.default,
            "secret": row.secret,
        }
        for row in rows
    ]


def describe(setting: Mapping[str, Any]) -> str:
    """One line: ``EXA_API_KEY empty (give it as an input of the plugin)``."""

    name = setting["name"]
    if setting["state"] == "set":
        return f"{name} set"
    if setting["state"] == "default":
        return f"{name} default {setting['default']} (an input of the plugin changes it)"
    return f"{name} empty (give it as an input of the plugin)"


__all__ = ["describe", "plugin_settings"]
