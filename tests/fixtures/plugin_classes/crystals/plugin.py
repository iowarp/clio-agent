"""A plugin in a folder: pages, a skill, a prompt and a module of its own."""

from clio import (
    A2aExternalAgent,
    Plugin,
    PluginHost,
    PromptFile,
    Skill,
    Subagent,
    Tab,
    Viewer,
    view_data,
)

from .bonds import bond_lengths
from .flows import SecondLook


@view_data("structures")
async def structures(request: dict, host: PluginHost):
    """The structures of the conversation."""
    return request


class Weather(A2aExternalAgent):
    """Says how humid the lab is."""

    id = "weather"


class Crystals(Plugin):
    """Shows crystal structures and their bond lengths."""

    title = "Crystal structures"
    tabs = [
        Tab("structures", title="Structures", icon="gem", page="views/structures.html"),
        Tab("library", title="Library", page="views/library.html", navigation=True),
    ]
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
    tools = [bond_lengths]
    skills = [Skill.dir("skills/report")]
    subagents = [Subagent("reader", prompt=PromptFile("prompt/reader.md"))]
    peers = [Weather]
    flows = [SecondLook]
    catalogs = ["catalogs/lab"]
    network = ["api.materialsproject.org"]
