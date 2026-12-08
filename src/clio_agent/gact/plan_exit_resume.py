"""Model context for resuming after a human plan-exit decision."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_CONSTRAINT_LIFT_HEADER = "[STATE TRANSITION OVERRIDE]"


def approved_plan_resume_text(
    decision: str, plan_file: str, approved_plan: Mapping[str, Any], feedback: str = ""
) -> str:
    """Compose the context that makes an approved plan the task the model now carries out.

    The approval replaces the original request: a request that asked only for a plan is
    answered by doing the plan, through to completion and validation. Consent for later steps
    reaches the person through CLIO's own asks (or, under ``ask``, a prompt for each action),
    never through a prose "shall I proceed?".
    """

    base = (
        f"{_CONSTRAINT_LIFT_HEADER} The person approved your plan at {plan_file}. Plan mode is "
        "over, and the approved plan is now the task, even where the original request asked only "
        "for a plan. Carry it out yourself through to completion and validation, without stopping "
        "to ask whether to proceed."
    )
    consent = (
        " Each action will be put to the person for approval as you take it."
        if decision in ("ask", "interactive")
        else " Steps that need the person's consent reach them through CLIO's own asks as you "
        "take them."
    )
    stop = (
        " Track the plan's work stages with write_todos as you carry them out. When a stage's "
        "result changes what the plan assumed (a pilot reading, a failing check), follow the "
        "rule the plan states for it; where the plan has none and the choice is the person's, "
        "ask it with ask_user."
    )
    note = f"\n\nThe person added this with their approval: {feedback}" if feedback.strip() else ""
    content = str(approved_plan.get("content") or "")
    status = str(approved_plan.get("content_status") or "")
    partial = (
        ""
        if status == "complete"
        else f"\n\nThe copy below is not the whole approved plan; read {plan_file} for all of it."
    )
    safe_content = content.replace("</approved-plan>", "[closing tag removed]")
    return (
        base
        + consent
        + stop
        + note
        + partial
        + "\n<approved-plan>\n"
        + safe_content
        + "</approved-plan>"
    )


def rejected_plan_resume_text(feedback: str, plan_file: str) -> str:
    """Compose revision context for a rejected plan exit."""

    note = feedback or "(no additional feedback provided)"
    return (
        "Your request to exit plan mode was REJECTED — you are STILL in plan mode. Revise the plan "
        f"at {plan_file} per the reviewer's feedback, then call plan_exit again.\n\n"
        f"Reviewer feedback: {note}"
    )
