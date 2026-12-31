"""A plugin in a folder: pages, a skill, a prompt and a module of its own."""

from clio import (
    A2aExternalAgent,
    Mention,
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


@view_data("find-atoms")
async def find_atoms(request: dict, host: PluginHost):
    """The atoms of the open file that have the typed text."""
    return []


@view_data("describe-atom")
async def describe_atom(request: dict, host: PluginHost):
    """What one atom is."""
    return {"text": request["id"]}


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
    mentions = [
        Mention(
            "atom",
            title="Atoms",
            titles={"es": "Átomos"},
            files=["*.cif"],
            find=find_atoms,
            describe=describe_atom,
        )
    ]
    data = [structures, find_atoms, describe_atom]
    tools = [bond_lengths]
    skills = [Skill.dir("skills/report")]
    subagents = [Subagent("reader", prompt=PromptFile("prompt/reader.md"))]
    peers = [Weather]
    flows = [SecondLook]
    catalogs = ["catalogs/lab"]
    network = ["api.materialsproject.org"]
