"""A plugin in a folder that lists every kind of part a class can."""

from clio import (
    A2aExternalAgent,
    AcpExternalAgent,
    Capability,
    McpServer,
    On,
    Platform,
    Plugin,
    PluginHost,
    PluginRoot,
    Power,
    Prefers,
    PromptFile,
    Reminder,
    Requires,
    Role,
    RoleKind,
    Runtime,
    Secret,
    Setting,
    Shows,
    Skill,
    Subagent,
    Tab,
    Viewer,
    command,
    hook,
    native_tool,
    view_data,
)
from clio.marketplace.default import ClioCoder, pdf, shell

from .compare import Compare
from .parts import reading
from .parts.reading import read_structure as reader

HOST = "materialsproject.org"
STRUCTURES = Tab("structures", title="Structures", icon="gem", page="views/structures.html")


@view_data("structures")
async def structures(request, host: PluginHost):
    """The structures of the conversation."""
    return await host.records.query("structure")


@command("read-log", title="Show which files were read")
async def read_log(args: str, host: PluginHost):
    """Lists the files the agent read."""
    return command.note(str(await host.calls.turn_calls()))


@hook(
    On.after_model,
    title="Check the units",
    may=[Power.change, Power.again],
    shows=Shows.after,
    purposes=["agent", "summary"],
    timeout=30,
    after="lab-safety.hide_patient_ids",
)
def check_units(ev):
    """Corrects a length without a unit.

    A second paragraph is for the author.
    """


@hook("answer", tools="cad_.*")
def cite(ev):
    """Written before may= existed."""


class Weather(A2aExternalAgent):
    """Gives the forecast for a city."""

    card = "https://weather.example.org/agent"
    auth = Secret.env("WEATHER_TOKEN")


class Notebook(AcpExternalAgent):
    """Publishes a notebook."""

    id = "notebook"
    command = "notebook-agent"
    args = ("acp",)
    launcher = {"module": "launchers/notebook.py", "attr": "NotebookLauncher"}


class Crystals(Plugin):
    """Shows crystal structures and their bond lengths."""

    version = "0.2.0"
    author = "A. Person"
    keywords = ["crystal"]
    platforms = [Platform.linux, Platform.darwin]
    requires = [shell >= "1", pdf.at("^1"), "web"]
    model = Requires(context_tokens=32_000)
    prefers = Prefers(role="small")
    instructions = f"Structures come from {HOST}."
    tabs = [STRUCTURES, Tab("library", title="Library", page="views/library.html", navigation=True)]
    viewers = [
        Viewer(
            "crystal",
            title="Crystal",
            titles={"es": "Cristal"},
            files=["*.cif"],
            companions=["*.cube"],
            page="views/crystal.html",
            edits=True,
        )
    ]
    data = [structures]
    tools = [reader, reading.bond_lengths, native_tool("view_pdf", defer=True)]
    hooks = [check_units, cite]
    commands = [read_log]
    skills = [
        Skill.dir("skills/report"),
        Skill.text("name-a-crystal", "How to name a crystal", "Use its formula."),
    ]
    reminders = [Reminder("look-again", On.turn_start, "Look at the structure again.")]
    roles = {
        "summary": Role("Writes the summary", prefers=Prefers(role="small")),
        "sorter": Role("Sorts structures", kind=RoleKind.classifier),
    }
    settings = [Setting("limit", "Most rows", 20)]
    subagents = [
        Subagent(
            "reader",
            prompt=PromptFile("skills/report/SKILL.md"),
            plugins=[shell],
            tools=["fs_read_file"],
        )
    ]
    flows = [Compare]
    peers = [Weather, Notebook, ClioCoder]
    mcp = [
        McpServer.http(
            "docs", "https://docs.example.org/mcp", headers={"X-Key": Secret.env("DOCS_TOKEN")}
        ),
        McpServer.stdio(
            "stats", "uv", ["run", PluginRoot / "parts"], files=["parts"], optional=True
        ),
    ]
    catalogs = ["catalogs/crystal"]
    capabilities = [Capability.calls]
    network = [f"api.{HOST}"]
    requirements = ["pymatgen>=2026.1"]
    runtimes = [Runtime.tectonic]
    _notes = "A name of the author's own."
