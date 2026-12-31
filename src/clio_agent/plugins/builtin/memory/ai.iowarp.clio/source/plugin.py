"""The memory plugin: long-term memory and recall of past sessions.

Every agent carries it (``Agent.plugins``); an agent delta can drop it.
"""

from clio import Plugin, PromptFile, Subagent, native_tool

# The background pass's consolidate stage: proposes memory changes, never writes.
curator = Subagent(
    "curator",
    prompt=PromptFile("prompt/curator.md"),
    description="Turns candidate facts from a conversation into proposed memory changes.",
    plugins=["memory"],
    tools=["memory_search", "memory_read", "propose_memory_change"],
    internal=True,
)


class Memory(Plugin):
    """Long-term memory of the user, their projects and how they work, plus recall of past
    sessions."""

    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["memory", "recall"]
    tools = [
        # Long-term memory: search, read and create are listed directly; rare edits stay deferred.
        native_tool("memory_search", defer=False),
        native_tool("memory_read", defer=False),
        native_tool("create_memory", defer=False),
        native_tool("update_memory"),
        native_tool("forget_memory"),
        # The curator proposes changes; it never writes memory itself.
        native_tool("propose_memory_change"),
        # Recall of past sessions' transcripts.
        native_tool("session_search"),
        native_tool("session_read_summary"),
        native_tool("session_read_context_frame"),
    ]
    subagents = [curator]
