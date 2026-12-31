"""Reads a plugin the builder wrote cold, without the session, as a stranger would."""

from clio import PromptFile, Subagent

capture_reviewer = Subagent(
    "capture-reviewer",
    prompt=PromptFile("prompt/capture-reviewer.md"),
    description=(
        "Reviews once, before the person is asked, a plugin you wrote that goes online, uses a "
        "sign-in or a secret, runs code outside CLIO's confined process or changes files beyond "
        "its own records: what its code reaches and what a stranger would get wrong. Not for a "
        "plugin of pages and its own records: try_plugin_page is the check of that. "
        "Give it the plugin's name, not the session and not your description of the files: "
        "it reads them itself with plugin_files."
    ),
    plugins=["builder"],
    tools=["plugin_files", "load_skill"],
    effects="read",
)
