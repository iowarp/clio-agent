"""Model context for resuming after a human plan-exit decision."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.plan_checklist import checklist_items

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
        "for a plan. Carry out the approved plan through to completion and validation (including "
        "any workflow or delegated branches the plan specifies), without stopping to ask whether "
        "to proceed."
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
    items = checklist_items(str(approved_plan.get("content") or ""))
    if items:
        listed = "\n".join(f"{index}. {item}" for index, item in enumerate(items, start=1))
        checklist_block = (
            "\n\nAcceptance checklist:\n"
            f"{listed}\n\n"
            'When the work is done, close the plan with plan_update(status="done") and evidence '
            "for each item; in a study, an item that a run can decide is logged as a check with "
            "plan_item set to its item number (giving plan_item in place of statement, so the "
            "check takes the approved item's text and supplies that item's evidence from its "
            "recorded runs). Where a study plan tests multiple hypotheses (H1, H2, ...), branch "
            "separation in the Science log comes from isolated run_workflow (isolate=True, one "
            'target="self" step per hypothesis logging its own experiment and individual per-run '
            "observations) rather than running inline on the root branch even when pilot-sized; "
            "linking its handle with plan_update(waiting_on=[handle]) lets this turn end cleanly "
            "and stay responsive to status checks until the workflow wakes the conversation."
        )
    else:
        checklist_block = ""
    note = f"\n\nThe person added this with their approval: {feedback}" if feedback.strip() else ""
    status = str(approved_plan.get("content_status") or "")
    plan_ref = (
        f"\n\nThe approved plan is held in your current plan state (`{plan_file}`)."
        if status == "complete" or not status
        else f"\n\nThe approved plan is at `{plan_file}`; read it directly for the full text."
    )
    return base + consent + stop + checklist_block + note + plan_ref


def rejected_plan_resume_text(feedback: str, plan_file: str) -> str:
    """Compose revision context for a rejected plan exit."""

    note = feedback or "(no additional feedback provided)"
    return (
        "Your request to exit plan mode was REJECTED — you are STILL in plan mode. Revise the plan "
        f"at {plan_file} per the reviewer's feedback, then call plan_exit again.\n\n"
        f"Reviewer feedback: {note}"
    )
