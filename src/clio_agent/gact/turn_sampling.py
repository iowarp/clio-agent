"""Sampling for one turn: the session's own ``sampling`` setting.

The values are overlaid onto the turn's LOCAL agent copy as ``parameters``, the place
:func:`clio_agent.providers.lm_spec.build_spec` reads an agent's sampling from, as
:mod:`clio_agent.gact.turn_reasoning` does for the thinking level. Nothing global changes,
and every session of the tree gets the same values. A value the model's provider does not
take is left out of the request by :mod:`clio_agent.lm.request_builder`, which logs it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from clio_agent.gact.session_settings import session_value

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.types import AgentDef

#: ``AgentDef.metadata`` key naming what the session set, for the turn's provenance.
TURN_SAMPLING_KEY = "turn_sampling"


def apply_turn_sampling(agent_def: AgentDef, *, app: FastAPI, session_id: str) -> AgentDef:
    """``agent_def`` with the session's sampling values, or unchanged when it has none."""

    values = session_value("sampling", session_id=session_id, app=app)
    if not values:
        return agent_def
    return agent_def.model_copy(
        update={
            "parameters": {**(agent_def.parameters or {}), **values},
            "metadata": {**agent_def.metadata, TURN_SAMPLING_KEY: dict(values)},
        }
    )


def turn_sampling_provenance(agent_def: AgentDef) -> dict[str, Any]:
    """``{"sampling": ...}`` for the turn's runtime record, empty when nothing was set."""

    values = agent_def.metadata.get(TURN_SAMPLING_KEY)
    return {"sampling": {"requested": dict(values), "source": "session"}} if values else {}


__all__ = ["TURN_SAMPLING_KEY", "apply_turn_sampling", "turn_sampling_provenance"]
