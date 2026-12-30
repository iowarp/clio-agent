"""``host.paths``: two folders of the plugin's own."""

from __future__ import annotations

import hashlib
from pathlib import Path

from clio.host import HostError, HostReason
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope


def scratch_folder(conversation: str, plugin: str) -> Path:
    """The plugin's folder in a conversation's scratch, which goes with the conversation."""

    from clio_agent.runtime.session_scratch import session_scratch_dir  # noqa: PLC0415

    base = session_scratch_dir(conversation)
    if base is None:
        raise HostError(HostReason.path_outside, f"{conversation} has no scratch folder")
    # The id of a plugin may have a slash; two of them never share a folder.
    name = "".join(letter if letter.isalnum() or letter in "-_" else "-" for letter in plugin)
    folder = base / "plugins" / f"{name}-{hashlib.sha256(plugin.encode()).hexdigest()[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class HostPaths:
    """:class:`clio.host.Paths`."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def scratch(self) -> Path:
        """:meth:`clio.host.Paths.scratch`."""

        sid = self._scope.require_conversation()
        return await run_off_loop(scratch_folder, sid, self._scope.plugin)

    async def data(self) -> Path:
        """:meth:`clio.host.Paths.data`."""

        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

        return await run_off_loop(plugin_data_dir, self._scope.plugin)


__all__ = ["HostPaths", "scratch_folder"]
