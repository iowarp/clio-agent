"""The worked example of the plugin files plan: a whole plugin in one file."""

import re
from pathlib import Path

from clio import (
    Derive,
    Effects,
    McpServer,
    On,
    Plugin,
    PluginRoot,
    Requires,
    Secret,
    Skill,
    Subagent,
    hook,
    tool,
)
from clio.marketplace.default import shell

PATIENT = re.compile(r"\bP\d{6}\b")
DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b")


@tool(read_only=True)
def list_runs(folder: str) -> list[str]:
    """Lists the instrument runs in a folder."""

    return sorted(entry.name for entry in Path(folder).iterdir())


@hook(On.tool_result)
def hide_patient_ids(ev):
    """Replaces patient ids before the agent reads what a tool returned."""

    return hook.replace(PATIENT.sub("[id]", str(ev.result)))


@hook(On.tool_call, tools=[shell.tools.shell_bash], fail_closed=True)
def confirm_delete(ev):
    """Stops a command that deletes files or runs as administrator."""

    if DANGEROUS.search(ev.arguments["command"]):
        return hook.deny("This command deletes files or runs as administrator.")
    return hook.allow()


class LabSafety(Plugin):
    """Hides patient ids, and stops a command that deletes files."""

    id = "lab-safety"
    instructions = "Raw data is in raw/ and is never edited."
    requires = [shell.ref]
    model = Requires(context_tokens=32_000)
    tools = [list_runs]
    hooks = [hide_patient_ids, confirm_delete]
    skills = [Skill("skills/report")]
    mcp = [
        McpServer.stdio("stats", command="uv", args=["run", PluginRoot / "stats"]),
        McpServer.http(
            "docs", "https://docs.example.org/mcp", headers={"X-Key": Secret.env("DOCS_TOKEN")}
        ),
    ]
    subagents = [
        Subagent("run-reader", prompt="Read runs.", derive=Derive.caller, effects=Effects.read)
    ]
