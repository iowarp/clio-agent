"""Reads a plugin the builder wrote cold, without the session, as a stranger would."""

from clio import PromptFile, Subagent

capture_reviewer = Subagent(
    "capture-reviewer",
    prompt=PromptFile("prompt/capture-reviewer.md"),
    description=(
        "Reviews a plugin just written from a session, without seeing the session: reports "
        "what a stranger would get wrong (a description that will not trigger, a value "
        "still specific to one run, instructions that are too long, a behavior that refuses too much). "
        "Give it the plugin's name, not the session and not your description of the files: "
        "it reads them itself with plugin_files."
    ),
    plugins=["builder"],
    tools=["plugin_files", "load_skill"],
    effects="read",
)
