"""A behavior: CLIO asks before a command that deletes files."""

import re

from clio import On, Plugin, Power, hook
from clio.marketplace.default import shell

DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b|\bmkfs\b|\bdd\s+if=")


@hook(
    On.tool_call,
    title="Ask before deleting files",
    tools=[shell.tools.shell_bash],
    may=[Power.ask],
    fail_closed=True,
)
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")


class AskFirst(Plugin):
    """Asks before a command that deletes files or runs as administrator."""

    hooks = [confirm_delete]
