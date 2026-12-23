"""``react``: the flow every agent has, one ReAct loop over the agent's own tools.

It belongs to the runtime rather than to a plugin, so an agent keeps its loop whatever
plugins it carries, ``core`` included. A plugin cannot define a flow with this id.
"""

from __future__ import annotations

from typing import Any

from clio.flow import Flow
from clio_agent.flows import REACT


class React(Flow):
    """Run the agent's own loop on the task and return its prediction."""

    id = REACT

    async def forward(self, task: Any, ctx: Any) -> Any:
        return await ctx.react(task)
