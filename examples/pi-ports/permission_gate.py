"""Asks before a dangerous command.

A port of pi's ``permission-gate``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/permission-gate.ts
"""

import re

from clio import On, Plugin, Power, Unattended, hook
from clio.marketplace.default import shell

DANGEROUS = (
    re.compile(r"\brm\s+(-rf?|--recursive)", re.IGNORECASE),
    re.compile(r"\bsudo\b", re.IGNORECASE),
    re.compile(r"\b(chmod|chown)\b.*777", re.IGNORECASE),
)


@hook(
    On.tool_call,
    title="Ask before a dangerous command",
    tools=[shell.tools.shell_bash],
    may=[Power.ask],
    fail_closed=True,
)
def confirm(ev):
    """Asks before rm -rf, sudo and rights for everybody. A script's run is refused."""
    command = ev.arguments["command"]
    if any(pattern.search(command) for pattern in DANGEROUS):
        return hook.ask(
            f"This command is dangerous. Run it?\n\n{command}",
            always=True,
            unattended=Unattended.deny,
        )


class PermissionGate(Plugin):
    """Asks before a command that deletes folders, runs as administrator or opens files to all."""

    hooks = [confirm]
