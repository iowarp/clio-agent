"""The functions of a script that its agent class names, and the host that answers for them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from clio.script_content import functions
from clio_agent.client.script_host import ScriptHost

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient


def host(client: ClioClient, session_id: str, cls: type[Agent]) -> ScriptHost | None:
    """Answer the calls to the tools and hooks the script itself defines for ``cls``
    (:func:`clio.script_content.functions`) in the session; ``None`` when there are none."""

    tools, hooks = functions(cls)
    if not tools and not hooks:
        return None
    return ScriptHost(client, session_id, tools=tools, hooks=hooks)


__all__ = ["host"]
