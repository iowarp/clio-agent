from clio import Action, Capability, Plugin, PluginHost, Tab, tool, view_data


@tool(title="Take a note", permission=Action.allow)
async def take_note(text: str, host: PluginHost) -> str:
    """Keeps a note in the Notes tab. Use it when the person asks to note something down."""
    await host.records.append("note", {"text": text})
    return "Kept."


@view_data("notes")
async def notes(request: dict, host: PluginHost) -> list[str]:
    """The notes of this conversation, the oldest first."""
    return [record.body["text"] for record in await host.records.query("note")]


class NotesTab(Plugin):
    """Keeps the notes of a conversation and shows them in a tab."""

    title = "Notes"
    tabs = [Tab("notes", title="Notes", icon="list", page="views/notes.html")]
    tools = [take_note]
    data = [notes]
    capabilities = [Capability.records]
