"""Whether the person who started this turn asked for a typed result.

The one fact the agent loop needs from that feature: an agent with no tools of its own is
offered ``submit`` only when there is a value to submit
(:class:`~clio_agent.gact.agents.clio_react.ClioReAct`).
"""

from __future__ import annotations

__all__ = ["typed_result_requested"]


def typed_result_requested() -> bool:
    """Whether the active session's running turn asked for a result with a schema.

    Called where the agent is built for a turn, with that turn's context bound.
    """

    from clio_agent.gact.agents import typed_output  # noqa: PLC0415

    return typed_output.requested_now()
