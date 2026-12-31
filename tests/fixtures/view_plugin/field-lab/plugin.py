"""A plugin of a tab, a page in the left bar and a viewer that use the kit. A test fixture.

``views/notes.html`` follows a data function over the calls of the plugin's tool, and calls the
plugin's tools itself; ``views/track.html`` draws a file it reads by range. gact-tui's ``journey-plugin-view.spec.ts``
drives both.
"""

import struct

from clio import Action, Capability, Plugin, PluginHost, Tab, Viewer, tool, view_data


@tool(title="Note down", defer=False)
def note_down(text: str) -> str:
    """Keeps a field note of this conversation."""
    return "Kept."


@tool(title="Sign the notes off", permission=Action.ask)
def sign_off(by: str) -> dict:
    """Closes the field notes of this conversation, in somebody's name."""
    return {"signed": by}


@view_data("notes")
async def notes(request: dict, host: PluginHost):
    """The conversation's field notes, the oldest first."""
    calls = await host.calls.query(tool="note_down")
    return {"title": request.get("title", ""), "notes": [call.arguments["text"] for call in calls]}


@view_data("reversed")
async def reversed_track(request: dict, host: PluginHost):
    """The heights of the open track from its end to its start, as bytes."""
    data = await host.file.read()
    heights = struct.unpack(f"<{len(data) // 4}f", data)
    return struct.pack(f"<{len(heights)}f", *reversed(heights))


@view_data("broken")
async def broken(request: dict, host: PluginHost):
    """Fails, as a plugin's code can."""
    raise ValueError("the scale is not connected")


@view_data("beside")
async def beside(request: dict, host: PluginHost):
    """The size of a file the open one names."""
    return (await host.file.linked(request["file"], ask=request.get("ask", True))).stat().st_size


class FieldLab(Plugin):
    """Field notes of a conversation, and a viewer for recorded tracks."""

    id = "field-lab"
    title = "Field lab"
    version = "1.0.0"
    tabs = [
        Tab("notes", title="Field notes", icon="list", page="views/notes.html"),
        Tab("bench", title="Bench", icon="list", page="views/notes.html", navigation=True),
    ]
    viewers = [
        Viewer(
            "track",
            title="Track",
            files=["*.track"],
            companions=["*.marks"],
            page="views/track.html",
        )
    ]
    data = [notes, reversed_track, broken, beside]
    tools = [note_down, sign_off]
    capabilities = [Capability.calls]
