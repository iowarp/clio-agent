"""lab_safety.py"""

import re

from clio import On, Plugin, Power, hook, tool
from clio.marketplace.default import shell

PATIENT = re.compile(r"\bP\d{6}\b")
DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b")


@tool(read_only=True)
def list_runs(folder: str) -> list[str]:
    """Lists the instrument runs in a folder."""
    ...


@hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
def hide_patient_ids(ev):
    """Replaces patient ids before a message is sent to a model."""
    return hook.change(view=ev.view.map_text(lambda text: PATIENT.sub("[id]", text)))


@hook(
    On.tool_call, title="Ask before deleting files", tools=[shell.tools.shell_bash], may=[Power.ask]
)
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")


class LabSafety(Plugin):
    """Hides patient ids, and asks before deleting files."""

    instructions = "Raw data is in raw/ and is never edited."
    tools = [list_runs]
    hooks = [hide_patient_ids, confirm_delete]
