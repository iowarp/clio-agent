"""The builder plugin: CLIO makes the plugins a person asks for, or turns sessions into them.

Every agent carries it beside ``guide``, which it requires; an agent delta can drop it.
"""

from clio import Effects, Plugin, Prefers, PromptFile, Subagent, native_tool

from .flows.optimize_scan import OptimizeScan

# Reads a plugin the builder wrote cold, without the session, as a stranger would.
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
    effects=Effects.read,
)

# One session's scan for /optimize: findings with evidence, run on the optimize role.
optimize_scanner = Subagent(
    "optimize-scanner",
    prompt=PromptFile("prompt/optimize-scanner.md"),
    description=(
        "Reads one session's record and returns what went wrong or was missing, with "
        "evidence, attributed to a plugin part, a gap, or something no plugin can fix. "
        "Started by the optimize-scan flow, one per session."
    ),
    tools=["session_record", "run_python", "load_skill"],
    prefers=Prefers(role="optimize"),
)


class Builder(Plugin):
    """Ask CLIO for a tab, a viewer for a file type, a rule, a command or a tool, and it makes
    the plugin and asks you on a card. /capture turns what you did in a session into a plugin
    for your field, and /optimize makes a plugin's next version from the sessions that used it."""

    title = "Plugin Builder"
    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["capture", "optimize", "plugins", "authoring"]
    requires = ["guide"]
    subagents = [capture_reviewer, optimize_scanner]
    flows = [OptimizeScan]
    # Read the sessions to capture or optimize from, and write the person's plugins.
    tools = [
        native_tool("session_record"),
        native_tool("optimize_scope"),
        native_tool("optimize_report_shown", defer=True),
        native_tool("make_plugin"),
        native_tool("plugin_files"),
        native_tool("try_plugin_page"),
    ]
