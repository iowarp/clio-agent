"""A plugin of one tab and one viewer that use the kit. A test fixture.

``views/notes.html`` follows a data function over the plugin's records, and ``views/track.html``
draws a file it reads by range. gact-tui's ``journey-plugin-view.spec.ts`` drives both.
"""

import struct

from clio import Capability, Plugin, PluginHost, Tab, Viewer, tool, view_data


@tool(title="Note down")
async def note_down(text: str, host: PluginHost) -> str:
    """Keeps a field note of this conversation."""
    await host.records.append("note", {"text": text})
    return "Kept."


@view_data("notes")
async def notes(request: dict, host: PluginHost):
    """The conversation's field notes, the oldest first."""
    page = await host.records.query("note")
    return {"title": request.get("title", ""), "notes": [row.body["text"] for row in page.records]}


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


class FieldLab(Plugin):
    """Field notes of a conversation, and a viewer for recorded tracks."""

    id = "field-lab"
    title = "Field lab"
    version = "1.0.0"
    tabs = [Tab("notes", title="Field notes", icon="list", page="views/notes.html")]
    viewers = [
        Viewer(
            "track",
            title="Track",
            files=["*.track"],
            companions=["*.marks"],
            page="views/track.html",
        )
    ]
    data = [notes, reversed_track, broken]
    tools = [note_down]
    capabilities = [Capability.records]
