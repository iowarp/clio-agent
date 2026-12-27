"""An unattended run in plan mode ends with its plan.

``plan_exit`` hands the plan to a person, and in a run a script started there is none
(:mod:`clio_agent.gact.unattended`). No review is posted: an answer made up for it would
either carry the plan out, which ``mode="plan"`` said not to do, or reject it and start
another turn after the run was over. The turn ends as any other, with the plan's text as
its answer, and the session stays in plan mode; sending it a message in edit mode carries
the plan out.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.plan_reuse import save_approved_plan
from clio_agent.gact.plan_review import plan_review_content
from clio_agent.gact.types import Part

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

logger = logging.getLogger(__name__)

#: What the agent reads from ``plan_exit`` in such a run.
HANDED_BACK = (
    "Plan handed back. This run was started from a script and nobody reviews the plan: the "
    "plan in {plan_file} is the run's result and is not carried out now. Your turn ends here."
)
#: ``source`` of the text part that holds the plan.
PLAN_RESULT = "plan_exit"
#: The plan could not be read back whole; ``plan_content_status`` says how.
REASON_PLAN_INCOMPLETE = "unattended_plan_incomplete"


def settle(state: TurnState, pending: Mapping[str, Any], plan_file: str) -> None:
    """Keep the plan ``pending`` hands back as the turn's result, and save it."""

    saved = save_approved_plan(
        state.app, state.sid, plan_file=plan_file, turn_id=state.turn_id, trace_id=state.trace_id
    )
    review = plan_review_content(plan_file)
    if review["plan_content_status"] != "complete":
        logger.warning(
            "reason=%s session=%s plan_file=%s status=%s",
            REASON_PLAN_INCOMPLETE,
            state.sid,
            plan_file,
            review["plan_content_status"],
        )
    state.plan_result = {
        "text": review.pop("plan_content") or f"The plan is in {plan_file}.",
        "metadata": {
            "source": PLAN_RESULT,
            "plan_file": plan_file,
            "artifact_ref": saved,
            "summary": str(pending.get("summary") or ""),
            "risk_notes": str(pending.get("risk_notes") or ""),
            **review,
        },
    }


def append_plan(state: TurnState, agent_id: str) -> None:
    """Land the plan :func:`settle` kept as the turn's answer, after what the agent said."""

    if state.plan_result is None or state.error_info is not None:
        return
    text = state.plan_result["text"]
    state.transcript.append_part(
        Part(
            id="",
            type="text",
            agent_id=agent_id,
            text=text,
            metadata={"signature_field_name": "answer", **state.plan_result["metadata"]},
        ),
        stream_source="batch",
    )
    state.answer_text = text


__all__ = ["HANDED_BACK", "append_plan", "settle"]
