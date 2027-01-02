"""One of everything a plugin can hold in a single file."""

import re

from clio import (
    AcpExternalAgent,
    Action,
    Callers,
    Capability,
    Connection,
    McpServer,
    On,
    Platform,
    Plugin,
    PluginHost,
    Power,
    Prefers,
    Reminder,
    Requires,
    Role,
    RoleKind,
    Runtime,
    Secret,
    Setting,
    Shows,
    SignIn,
    Skill,
    Subagent,
    command,
    hook,
    native_tool,
    tool,
)
from clio.marketplace.default import ClioCoder, pdf, workspace

UNITS = """Lengths are in millimetres.

Masses are in grams: "quoted", with a colon."""


@tool(title="Weigh", permission=Action.ask, callers=Callers.direct, timeout=30)
async def weigh(sample: str, host: PluginHost) -> float:
    """Weighs a sample.

    The scale is read three times.
    """
    return float(await host.settings.get("offset"))


@tool(replaces=workspace.tools.fs_read_file)
def read_file(path: str) -> str:
    """Reads a file, with its units."""
    return path


@command("weights", title="Show the last weights")
async def weights(args: str, host: PluginHost):
    """Lists what was weighed."""
    return command.note(args)


@hook(On.after_model, may=[Power.change, Power.again], shows=Shows.live, purposes=["summary"])
def units(ev):
    """Writes every length in millimetres."""


@hook(On.tool_result, tools=r"fs_.*|shell_bash", before="units", timeout=2.5)
def keep_units(ev):
    """Reminds the agent of the units."""
    return hook.allow(re.sub("cm", "mm", str(ev.result)))


@hook("session_start")
def begin(ev):
    """Starts the log of the bench."""


class Notebook(AcpExternalAgent):
    """Keeps the notebook of the bench."""

    id = "notebook"
    command = "notebook-agent"
    args = ("acp",)


class BenchWork(Plugin):
    """Weighs samples and keeps the units right."""

    version = "1.2.0"
    author = "A. Person"
    license = "MIT"
    keywords = ["scale", "units"]
    platforms = [Platform.linux, Platform.windows]
    requires = [pdf >= "1.0", "shell"]
    model = Requires(vision=True)
    prefers = Prefers(role="small")
    instructions = """
        Weigh before you write.

        Never round.
    """
    tools = [weigh, read_file, native_tool("task_list", title="List the tasks")]
    hooks = [units, keep_units, begin]
    commands = [weights]
    skills = [Skill.text("units", "How this bench writes units: always.", UNITS)]
    reminders = [
        Reminder("zero", On.turn_start, "Zero the scale first."),
        Reminder("late", "plan_stale", "The plan is old."),
    ]
    mcp = [
        McpServer.http(
            "scale",
            "https://scale.example.org/mcp",
            headers={"X-Key": Secret.env("SCALE_TOKEN")},
            optional=True,
        )
    ]
    subagents = [Subagent("checker", prompt="Check the weights.", description="Checks weights.")]
    peers = [Notebook, ClioCoder]
    roles = {
        "summary": Role("Writes the summary", prefers=Prefers(role="small")),
        "kind": Role("Names the kind of sample", kind=RoleKind.classifier),
    }
    settings = [Setting("offset", "Offset in grams", 0.5, description="Added to every weight")]
    sign_ins = [
        SignIn("ndp", connection=Connection.ndp, hosts=["Catalog.example.org"]),
        SignIn(
            "scale",
            title="Scale key",
            description="From the label under the scale",
            hosts=["scale.example.org", "localhost:8811"],
            header="X-Key",
            scheme="",
        ),
    ]
    capabilities = [Capability.settings, Capability.models, Capability.web]
    network = ["Scale.example.org"]
    requirements = ["pymatgen>=2026.1"]
    npm_requirements = ["katex@0.16.11"]
    runtimes = [Runtime.tectonic]
