"""Whether the person who started this turn asked for a typed result.

The one fact the agent loop needs from that feature: an agent with no tools of its own is
offered ``submit`` only when there is a value to submit
(:class:`~clio_agent.gact.agents.clio_react.ClioReAct`).
"""

from __future__ import annotations

__all__ = ["typed_result_requested"]


def typed_result_requested() -> bool:
    """Whether the active session's run asked for a result with a schema.

    A run cannot ask for one yet, so this is always ``False``. The typed result of a run
    (``output_schema``) answers here once it exists: read the active session
    (:func:`clio_agent.gact.context.active_session_id`) and say whether it carries a
    schema. It is called where the agent is built for a turn, with that context bound.
    """

    return False
