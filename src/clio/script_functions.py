"""The functions of a script that its agent class names, and the host that answers for them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from clio.definition import hooks as own_hooks
from clio.definition import tools as own_tools
from clio_agent.client.script_host import ScriptHost

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient


def host(client: ClioClient, session_id: str, cls: type[Agent]) -> ScriptHost | None:
    """Answer the calls to ``cls``'s own tools and hooks in the session; ``None`` when it
    has none."""

    tools = own_tools._tools(cls)
    hooks = {f"{cls.id}.{hook.id}": hook for hook in own_hooks._hooks(cls).values()}
    if not tools and not hooks:
        return None
    return ScriptHost(client, session_id, tools=tools, hooks=hooks)


__all__ = ["host"]
