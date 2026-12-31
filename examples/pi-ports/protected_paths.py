"""Refuses to write to protected paths.

A port of pi's ``protected-paths``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/protected-paths.ts
"""

from clio import On, Plugin, Power, hook
from clio.marketplace.default import workspace

PROTECTED = (".env", ".git/", "node_modules/")


@hook(
    On.tool_call,
    title="Protect some paths",
    tools=[workspace.tools.fs_write_file, workspace.tools.fs_edit_file],
    may=[Power.deny],
    fail_closed=True,
)
def protect(ev):
    """Refuses to write or edit .env files and what is in .git/ and node_modules/."""
    path = ev.arguments["path"]
    if any(part in path.replace("\\", "/") for part in PROTECTED):
        return hook.deny(f'Path "{path}" is protected')


class ProtectedPaths(Plugin):
    """Keeps .env files, .git/ and node_modules/ from being written."""

    hooks = [protect]
