"""P1.6a #1068 — plan_workflow / plan_small variants shape planning.

The ``plan_workflow`` / ``plan_small`` enter_mode variants (skill_effects.py) record a
``plan_variant`` tag on ``session.metadata``. Before P1.6a that tag was consumed NOWHERE —
the variants changed nothing about planning. These tests pin the consumption contract:

  - ``plan_workflow`` shapes the FULL reminder into a workflow-grade scaffold (explicit
    numbered stages + per-stage checks + a closing risks paragraph);
  - ``plan_small`` shapes it into the lightweight scaffold (short plan, minimal structure)
    with sparser full-reminder cadence;
  - NO tag reproduces the pre-P1.6 reminder BYTE-FOR-BYTE (the regression lock);
  - the variant is CLEARED once the session leaves plan mode (plan_exit approve/exit).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.plan_mode import (
    _PLAN_REMINDER_STATE_KEY,
    _plan_mode_reminder_block,
    plan_mode_reminder,
)
from clio_agent.gact.planning import (
    PLAN_VARIANT_METADATA_KEY,
    PLAN_VARIANT_SMALL,
    PLAN_VARIANT_WORKFLOW,
    plan_variant_guidance,
    recorded_plan_variant,
)
from tests.test_gact import test_plan_exit as plan_approval

pytestmark = pytest.mark.usefixtures("host_agent_executor")

_USER_TEXT = "investigate the failing test"

# --------------------------------------------------------------------------- #
# (3) NO tag == pre-P1.6 output, BYTE-FOR-BYTE (golden captured from HEAD).    #
# --------------------------------------------------------------------------- #

_PLAN = "/tmp/plans/x.md"

_GOLDEN_FULL_CREATE = (
    "## Plan Mode active — nothing changes until the plan is approved\n"
    "\n"
    "You are in plan mode. Until the person approves the plan, the project, the "
    "deliverables and outside systems (jobs, installs, remote state) stay as they are, "
    "so tools that write or change them are refused and plan_update is the one write. "
    "Everything that finds things out stays open: reading and searching, the web and "
    "literature, run_code in its scratch folder (to compute, parse or try something "
    "out), child agents, and ask_user. They are how a plan's unknowns get settled before "
    "approval rather than after.\n"
    "- No plan file exists yet. Write your plan with plan_update(content=...) as soon as "
    "you have something to record, even just the objective and what you are checking; it "
    "is saved at /tmp/plans/x.md, the only writable path in plan mode.\n"
    "- Fit the plan to the task, part by part: a part with nothing to say is left out, "
    "and a one-line fix may need a line per part, while a multi-stage run spells out "
    "every stage. Objective: what is asked and the problem or question it answers, what "
    "a complete result contains, and what is left out. What stays as it is: the "
    "behaviour, files, data, settings or conditions the work must not change. Findings: "
    "what investigation established, each a claim with its reference (a path and line, a "
    "source, a call, a child's handle), including what already exists that the work can "
    "reuse. Names: when the work introduces, renames or tells apart easily confused "
    "things, the one name each goes by. Decisions and assumptions: what the person "
    "decided, and what you assumed, with the default taken and what changes if it is "
    "wrong. Approach: the way chosen, the alternatives weighed and why this one, and, "
    "when the result has distinct parts, each part as it will be (what it holds, where it "
    "meets the others, how it fails). Work: the stages in the order they run, each one "
    "item you could track and check on its own, saying what it changes or produces and "
    "where, which stages it needs first (or that it can run beside others), and how its "
    "result is checked; a stage whose measurement decides a later choice (a test run, a "
    "pilot, a trial query, a render) states the rule for choosing. After approval the "
    "stages are what the todos (write_todos) track, and their progress lives there, not "
    "in the plan. Acceptance checklist: the end results that show the whole request is "
    "met, each with the evidence that will show it (a test result, a job's final state "
    "and output, a figure or page inspected, a measurement with its analysis), including "
    "that what stays as it is still holds; for a question answered by measurement, that "
    "each competing explanation was tested against the result that would refute it. "
    "Risks: what can go wrong while carrying it out (a step that fails, runs long, costs "
    "more than expected or is hard to undo), how you would notice, and what you would "
    "do. The planning skill covers each part in depth.\n"
    "- The plan file holds your plan, not the deliverable the person asked for: it says "
    "how the requested result will be made and checked after approval. The deliverable's "
    "names and places come from the person's request; the plan file's path is CLIO's own.\n"
    "- Write the plan file early and keep it current as you learn: it is your working "
    "memory, it survives compaction, and the person can follow it while you investigate.\n"
    "- An unknown is working state. Before approval each one ends as a finding with its "
    "reference, an answer from the person, an assumption with the default you took and "
    "what changes if it is wrong, or a stage of the work whose measurement decides a "
    "later choice, with the rule for choosing. A question the person must answer goes to "
    "them with ask_user; one that a lookup, a calculation or a source can answer is "
    "yours to answer.\n"
    "- A plan is complete when someone with none of your context could carry it out "
    "without guessing: each piece of work says what it changes or produces and where, "
    "what it needs first, and how its result is checked, and the acceptance checklist "
    "names the evidence that will show the whole result is met. Before handing it back, "
    "read it as that person would; every place they would have to guess is still open.\n"
    "- If a plan already exists, judge whether it still fits this task before editing "
    "it; a new task gets a fresh plan.\n"
    "- The person reviews the saved plan file itself when you hand it back, so the plan "
    "lives whole in the file; your reply says what you found and what is still open.\n"
    "- Asking and handing back: planning can take several turns. A question for the "
    "person goes to them with ask_user, never only in your reply, and plan_exit waits "
    "until those answers are in; plan_exit hands the saved plan back for approval once "
    "it is complete.\n"
    "- Ask only what the person alone knows: today's date, the files, the sources and "
    "their earlier answers are already yours. Put what you need to know now in one "
    "ask_user call, as several questions if there are several. Where you can foresee "
    "the answers, give them as options with your recommended one marked, so the person "
    "can pick it and still write their own. What you can propose yourself (a date, a "
    "size, a budget, a goal) is that recommendation, not an open field. A later round "
    "asks only what the answers newly open."
)

_GOLDEN_FULL_EDIT = (
    "## Plan Mode active — nothing changes until the plan is approved\n"
    "\n"
    "You are in plan mode. Until the person approves the plan, the project, the "
    "deliverables and outside systems (jobs, installs, remote state) stay as they are, "
    "so tools that write or change them are refused and plan_update is the one write. "
    "Everything that finds things out stays open: reading and searching, the web and "
    "literature, run_code in its scratch folder (to compute, parse or try something "
    "out), child agents, and ask_user. They are how a plan's unknowns get settled before "
    "approval rather than after.\n"
    "- A plan file already exists at /tmp/plans/x.md. Update it with plan_update as you "
    "learn (old and new replace one passage).\n"
    "- Fit the plan to the task, part by part: a part with nothing to say is left out, "
    "and a one-line fix may need a line per part, while a multi-stage run spells out "
    "every stage. Objective: what is asked and the problem or question it answers, what "
    "a complete result contains, and what is left out. What stays as it is: the "
    "behaviour, files, data, settings or conditions the work must not change. Findings: "
    "what investigation established, each a claim with its reference (a path and line, a "
    "source, a call, a child's handle), including what already exists that the work can "
    "reuse. Names: when the work introduces, renames or tells apart easily confused "
    "things, the one name each goes by. Decisions and assumptions: what the person "
    "decided, and what you assumed, with the default taken and what changes if it is "
    "wrong. Approach: the way chosen, the alternatives weighed and why this one, and, "
    "when the result has distinct parts, each part as it will be (what it holds, where it "
    "meets the others, how it fails). Work: the stages in the order they run, each one "
    "item you could track and check on its own, saying what it changes or produces and "
    "where, which stages it needs first (or that it can run beside others), and how its "
    "result is checked; a stage whose measurement decides a later choice (a test run, a "
    "pilot, a trial query, a render) states the rule for choosing. After approval the "
    "stages are what the todos (write_todos) track, and their progress lives there, not "
    "in the plan. Acceptance checklist: the end results that show the whole request is "
    "met, each with the evidence that will show it (a test result, a job's final state "
    "and output, a figure or page inspected, a measurement with its analysis), including "
    "that what stays as it is still holds; for a question answered by measurement, that "
    "each competing explanation was tested against the result that would refute it. "
    "Risks: what can go wrong while carrying it out (a step that fails, runs long, costs "
    "more than expected or is hard to undo), how you would notice, and what you would "
    "do. The planning skill covers each part in depth.\n"
    "- The plan file holds your plan, not the deliverable the person asked for: it says "
    "how the requested result will be made and checked after approval. The deliverable's "
    "names and places come from the person's request; the plan file's path is CLIO's own.\n"
    "- Write the plan file early and keep it current as you learn: it is your working "
    "memory, it survives compaction, and the person can follow it while you investigate.\n"
    "- An unknown is working state. Before approval each one ends as a finding with its "
    "reference, an answer from the person, an assumption with the default you took and "
    "what changes if it is wrong, or a stage of the work whose measurement decides a "
    "later choice, with the rule for choosing. A question the person must answer goes to "
    "them with ask_user; one that a lookup, a calculation or a source can answer is "
    "yours to answer.\n"
    "- A plan is complete when someone with none of your context could carry it out "
    "without guessing: each piece of work says what it changes or produces and where, "
    "what it needs first, and how its result is checked, and the acceptance checklist "
    "names the evidence that will show the whole result is met. Before handing it back, "
    "read it as that person would; every place they would have to guess is still open.\n"
    "- If a plan already exists, judge whether it still fits this task before editing "
    "it; a new task gets a fresh plan.\n"
    "- The person reviews the saved plan file itself when you hand it back, so the plan "
    "lives whole in the file; your reply says what you found and what is still open.\n"
    "- Asking and handing back: planning can take several turns. A question for the "
    "person goes to them with ask_user, never only in your reply, and plan_exit waits "
    "until those answers are in; plan_exit hands the saved plan back for approval once "
    "it is complete.\n"
    "- Ask only what the person alone knows: today's date, the files, the sources and "
    "their earlier answers are already yours. Put what you need to know now in one "
    "ask_user call, as several questions if there are several. Where you can foresee "
    "the answers, give them as options with your recommended one marked, so the person "
    "can pick it and still write their own. What you can propose yourself (a date, a "
    "size, a budget, a goal) is that recommendation, not an open field. A later round "
    "asks only what the answers newly open."
)

_GOLDEN_SPARSE = (
    "## Plan Mode active — nothing changes until the plan is approved (/tmp/plans/x.md). "
    "Reading, the web, scratch run_code, child agents and ask_user stay open to settle "
    "what the plan needs; keep the plan current with plan_update. Ask what the person "
    "must decide with ask_user, and call plan_exit once the plan is complete and those "
    "answers are in."
)


def test_no_variant_full_create_is_byte_identical() -> None:
    assert (
        _plan_mode_reminder_block(full=True, plan_file=_PLAN, exists=False) == _GOLDEN_FULL_CREATE
    )


def test_no_variant_full_edit_is_byte_identical() -> None:
    assert _plan_mode_reminder_block(full=True, plan_file=_PLAN, exists=True) == _GOLDEN_FULL_EDIT


def test_no_variant_sparse_is_byte_identical() -> None:
    assert _plan_mode_reminder_block(full=False, plan_file=_PLAN, exists=False) == _GOLDEN_SPARSE


# --------------------------------------------------------------------------- #
# (1) plan_workflow => workflow-grade scaffold in the reminder/prompt path.    #
# --------------------------------------------------------------------------- #


def _plan_session(tmp_path: Path, *, variant: str = "", mode: str = "plan"):
    app = build_app(sessions_path=tmp_path / "s.json")
    sess = app.state.sessions.create(workspace_id="ws_default", title="t", mode=mode)
    if variant:
        app.state.sessions.update(sess.id, metadata_patch={PLAN_VARIANT_METADATA_KEY: variant})
    return app, app.state.sessions.get(sess.id)


def test_plan_workflow_full_reminder_is_workflow_scaffold(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path, variant=PLAN_VARIANT_WORKFLOW)
    out = plan_mode_reminder(app, sess.id, sess)
    # Numbered, per-step-verified workflow structure + an explicit risks/dependencies section.
    assert "numbered" in out.lower()
    assert "End with the risks" in out
    # The generic default structure sentence is REPLACED by the workflow one.
    assert "Fit the plan to the task, part by part" not in out
    assert _USER_TEXT not in out  # the reminder is its own block, no user text glued on


def test_plan_small_full_reminder_is_lightweight(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path, variant=PLAN_VARIANT_SMALL)
    out = plan_mode_reminder(app, sess.id, sess)
    assert "Keep the plan short:" in out
    # No workflow scaffold and no heavy default structure sentence.
    assert "End with the risks" not in out
    assert "Fit the plan to the task, part by part" not in out


def test_plan_small_full_reminder_cadence_is_sparser(tmp_path: Path) -> None:
    """plan_small full reminders are SPARSER than the default 10-turn cadence."""
    default = plan_variant_guidance("")
    small = plan_variant_guidance(PLAN_VARIANT_SMALL)
    assert small.full_interval > default.full_interval


# A window position strictly between the default (10) and small (20) full-reminder intervals:
# the default cadence has elapsed here, the small one has NOT.
_BETWEEN_INTERVALS_DELTA = 15

# Sentinels distinguishing the FULL contract from the SPARSE one-liner at the inject boundary.
_FULL_ONLY = "Asking and handing back:"
_SPARSE_ONLY = "keep the plan current with plan_update"


def _seed_reminder_window(app: Any, sid: str, *, delta: int) -> None:
    """Seed the reminder suppression counter so the NEXT inject sits ``delta`` turns past the last
    full re-inject, with no compaction since — isolating the cadence window from first-turn and
    post-compaction triggers so only ``guidance.full_interval`` decides full-vs-sparse."""

    app.state.sessions.update(
        sid,
        metadata_patch={
            _PLAN_REMINDER_STATE_KEY: {
                # inject bumps turn_index to `1 + delta`; last_full=1 → window delta = `delta`.
                "turn_index": delta,
                "last_full_turn": 1,
                "compactions_at_last_full": 0,
            }
        },
    )


def test_plan_small_cadence_is_sparser_through_inject(tmp_path: Path) -> None:
    """Drive ``plan_mode_reminder`` at a window position between the two intervals: a
    no-variant session (interval 10) re-injects the FULL block while a plan_small session
    (interval 20) still gets the SPARSE one-liner. This pins the sparser cadence at the CALL
    SITE — replacing ``guidance.full_interval`` in the composer with any fixed interval flips it
    red — where the dataclass-field comparison in
    ``test_plan_small_full_reminder_cadence_is_sparser`` cannot.
    """

    (tmp_path / "d").mkdir()
    (tmp_path / "s").mkdir()

    app_d, sess_d = _plan_session(tmp_path / "d")
    _seed_reminder_window(app_d, sess_d.id, delta=_BETWEEN_INTERVALS_DELTA)
    out_default = plan_mode_reminder(
        app_d,
        sess_d.id,
        app_d.state.sessions.get(sess_d.id),
    )
    assert _FULL_ONLY in out_default  # default 10-turn cadence has elapsed → FULL

    app_s, sess_s = _plan_session(tmp_path / "s", variant=PLAN_VARIANT_SMALL)
    _seed_reminder_window(app_s, sess_s.id, delta=_BETWEEN_INTERVALS_DELTA)
    out_small = plan_mode_reminder(
        app_s,
        sess_s.id,
        app_s.state.sessions.get(sess_s.id),
    )
    assert _SPARSE_ONLY in out_small  # small 20-turn cadence has NOT elapsed → SPARSE
    assert _FULL_ONLY not in out_small


def test_recorded_plan_variant_reads_metadata(tmp_path: Path) -> None:
    _, sess = _plan_session(tmp_path, variant=PLAN_VARIANT_WORKFLOW)
    assert recorded_plan_variant(sess) == PLAN_VARIANT_WORKFLOW
    _, plain = _plan_session(tmp_path)
    assert recorded_plan_variant(plain) == ""


# --------------------------------------------------------------------------- #
# (4) the variant CLEARS once the session leaves plan mode (plan_exit resume). #
# --------------------------------------------------------------------------- #


def test_plan_variant_cleared_after_plan_exit_approve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, sess = _plan_session(tmp_path, variant=PLAN_VARIANT_WORKFLOW)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n", encoding="utf-8")
    app.state.sessions.update(sess.id, metadata_patch={"plan_file": str(plan_file)})
    assert recorded_plan_variant(app.state.sessions.get(sess.id)) == PLAN_VARIANT_WORKFLOW

    with TestClient(app) as client:
        review = plan_approval.surface_approval(app, client, sess.id, monkeypatch)
        plan_approval.answer(review, ["auto"])
        fresh = app.state.sessions.get(sess.id)
        assert fresh.mode == "edit"  # left plan mode
        assert recorded_plan_variant(fresh) == ""  # variant cleared


def test_plan_variant_preserved_after_plan_exit_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected plan-exit stays in plan mode — the variant must survive so the revision turn
    still gets the same scaffold."""
    app, sess = _plan_session(tmp_path, variant=PLAN_VARIANT_WORKFLOW)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text("# Plan\n", encoding="utf-8")
    app.state.sessions.update(sess.id, metadata_patch={"plan_file": str(plan_file)})

    with TestClient(app) as client:
        review = plan_approval.surface_approval(app, client, sess.id, monkeypatch)
        plan_approval.answer(review, ["reject"], "add rollback")
        fresh = app.state.sessions.get(sess.id)
        assert fresh.mode == "plan"  # stayed in plan mode
        assert recorded_plan_variant(fresh) == PLAN_VARIANT_WORKFLOW  # variant preserved
