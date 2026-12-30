"""A behavior that refuses: nothing writes into raw/, and the agent is told what to do."""

from pathlib import PurePath

from clio import On, Plugin, Power, hook
from clio.marketplace.default import workspace


@hook(
    On.tool_call,
    title="Keep raw/ as it is",
    tools=[workspace.tools.fs_write_file, workspace.tools.fs_edit_file],
    may=[Power.deny],
    fail_closed=True,
)
def keep_raw(ev):
    """Refuses to write a file in a folder called raw."""
    if "raw" in PurePath(ev.arguments["path"]).parts:
        return hook.deny("raw/ holds the instrument's own files. Write to processed/ instead.")


class ReadOnlyFolder(Plugin):
    """Keeps the files in raw/ as the instrument wrote them."""

    hooks = [keep_raw]
