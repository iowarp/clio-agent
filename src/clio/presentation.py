"""How the app shows a conversation that a script started.

A conversation carries a mode, ``science`` or ``coding``. It is how the app presents the
conversation, and no setting of a run: what an agent can do comes from its class.

The server still adds its science plugins to a conversation in science mode
(:mod:`clio_agent.plugins.modes`). So a script's conversation is marked ``science`` only
when its agent's class carries those plugins already, as a subclass of ``ScienceAgent`` does,
and ``coding`` otherwise. Either way the agent runs with exactly the plugins of its class.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from clio_agent.plugins.modes import MODE_LAYERS

if TYPE_CHECKING:
    from clio.agent import Agent


def session_fields(agent: type[Agent]) -> dict[str, str]:
    """The fields of a new session that say how the app presents it."""

    carried = {row.ref.id for row in agent.spec().plugins}
    science = set(MODE_LAYERS["science"].plugins)
    return {"conversation_mode": "science" if science <= carried else "coding"}


__all__ = ["session_fields"]
