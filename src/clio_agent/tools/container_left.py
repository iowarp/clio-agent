"""What a tool call says when its server met something a Windows container cannot do.

Such a server runs outside its container from its next start on, which
:func:`clio_agent.tools.server_exit.server_exited` asks for before the next call. The call it
happened in has failed, and is not made again by CLIO: it may have done part of its work.
"""

from __future__ import annotations

import time

from clio_agent.runtime import trace
from clio_agent.tools.mcp_stderr import find_sink

__all__ = ["CONTAINER_LEFT", "left_during_call"]

#: The typed reason.
CONTAINER_LEFT = "container_left_during_call"
_TRIES = 10


def left_during_call(namespace: str | None, since: int | None, answer: str = "") -> str:
    """The sentence for a call of ``namespace``'s server that met it; ``""`` for any other.
    ``since`` is where its error output was when the call began, ``answer`` the error that the
    server gave."""
    from clio_agent.runtime import windows_containers  # noqa: PLC0415 - heavy

    sink = find_sink(namespace or "")
    if sink is None or sink.contained is None:
        return ""
    line, declared = sink.contained
    begun = since if since is not None else sink.acted_on
    for _ in range(_TRIES if "Connection closed" in answer else 0):
        if sink.current_offset() > begun:
            break
        time.sleep(0.02)  # what it said last is read by another thread
    said = sink.read_since(begun)
    note = windows_containers.left(line, f"{said}\n{answer}", declared)
    if not note:
        return ""
    sink.contained = None
    trace.event("TOOLS", "mcp_server_left_container reason=%s server=%s", CONTAINER_LEFT, namespace)
    return (
        f"{note} It met this during the call. CLIO runs the server outside its container from now "
        "on. The call was not repeated, because it may already have done part of its work: check "
        f"that before you call it again. reason={CONTAINER_LEFT}"
    )
