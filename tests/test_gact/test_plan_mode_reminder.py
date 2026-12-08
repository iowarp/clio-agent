"""P1.2 #1064 — periodic plan-mode reminder attachment.

Covers ``plan_mode.plan_mode_reminder``, the per-turn attachment that surfaces
plan mode to the model and survives compaction (a system-prompt-only reminder is lost
once the prefix is compacted). Asserts:

  - a FULL reminder on the first plan-mode turn;
  - a SPARSE one-liner within the suppression window;
  - a FULL re-inject on the turn immediately after a compaction;
  - a FULL re-inject once the suppression window elapses;
  - edit/architect turns get NO attachment (an empty block);
  - the suppression counter lives on ``session.metadata`` — no new store.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clio_agent import paths
from clio_agent.gact.app import build_app
from clio_agent.gact.plan_mode import (
    _PLAN_FILE_METADATA_KEY,
    _PLAN_REMINDER_STATE_KEY,
    PLAN_MODE_REMINDER_MARKER,
    plan_file_exists,
    plan_mode_reminder,
    recorded_plan_file,
)

# Single source of truth for the default full-reminder cadence (P1.6a #1068 deleted the
# duplicate plan_mode._PLAN_REMINDER_FULL_INTERVAL; the composer reads guidance.full_interval).
from clio_agent.gact.planning import _DEFAULT_FULL_INTERVAL
from clio_agent.gact.runtime.grant_resolver import resolve
from clio_agent.gact.summarization_record import summarization_part
from clio_agent.gact.types import Message, Tokens
from clio_agent.tools.execution import tool_workspace_context

pytestmark = pytest.mark.usefixtures("host_agent_executor")

# Sentinels distinguishing the full contract from the sparse one-liner.
_FULL_ONLY = "Asking and handing back:"
_SPARSE_ONLY = "keep the plan current with plan_update"
_USER_TEXT = "investigate the failing test"


def _plan_session(tmp_path: Path, mode: str = "plan"):
    app = build_app(sessions_path=tmp_path / "s.json")
    sess = app.state.sessions.create(workspace_id="ws_default", title="t", mode=mode)
    return app, sess


def _session_plans(app, sess) -> Path:
    """The plans folder of the session's workspace (a first run's own folder, FP-D3)."""
    root = app.state.workspaces.get(sess.workspace_id).root_path
    return (paths.workspace_state_dir(root) / "plans").resolve(strict=False)


def _append_compaction(app, sid: str) -> None:
    """A between-turns compaction record row (its summarization injection)."""
    part = summarization_part(
        "prior work summarized",
        trigger="manual",
        compaction_id="cmp_x",
        derived_from=["a1"],
        compacted_message_ids=["m1", "m2"],
    )
    app.state.messages.setdefault(sid, []).append(
        Message(
            id="msg_summary_x",
            session_id=sid,
            role="assistant",
            created_at="2026-10-01T00:00:00+00:00",
            updated_at="2026-10-01T00:00:00+00:00",
            parts=[part],
            tokens=Tokens(),
            stop_reason="end_turn",
        )
    )


def test_first_plan_turn_gets_full_reminder(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path)
    out = plan_mode_reminder(app, sess.id, sess)
    assert PLAN_MODE_REMINDER_MARKER in out
    assert _FULL_ONLY in out
    assert str(_session_plans(app, sess)) in out
    assert "plan_exit hands the saved plan back for approval" in out
    # The block is the reminder alone; the user's text is never glued onto it.
    assert _USER_TEXT not in out


def test_second_plan_turn_is_sparse_within_window(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)  # turn 1 -> full
    out = plan_mode_reminder(app, sess.id, sess)  # turn 2 -> sparse
    assert PLAN_MODE_REMINDER_MARKER in out
    assert _SPARSE_ONLY in out
    assert _FULL_ONLY not in out
    assert str(_session_plans(app, sess)) in out
    assert "call plan_exit" in out


def test_post_compaction_turn_reinjects_full(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)  # turn 1 -> full
    out_sparse = plan_mode_reminder(app, sess.id, sess)  # turn 2 -> sparse
    assert _FULL_ONLY not in out_sparse
    # A compaction drops the earlier reminder from the model's view -> re-inject full.
    _append_compaction(app, sess.id)
    out_full = plan_mode_reminder(app, sess.id, sess)  # turn 3 -> full again
    assert _FULL_ONLY in out_full


def test_full_reinjects_once_window_elapses(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path)
    seen_full = []
    for _ in range(_DEFAULT_FULL_INTERVAL + 1):
        out = plan_mode_reminder(app, sess.id, sess)
        seen_full.append(_FULL_ONLY in out)
    # Turn 1 full, then sparse until the window elapses at turn (interval+1).
    assert seen_full[0] is True
    assert seen_full[1] is False
    assert seen_full[_DEFAULT_FULL_INTERVAL] is True


@pytest.mark.parametrize("mode", ["edit", "architect"])
def test_non_plan_mode_gets_no_attachment(tmp_path: Path, mode: str) -> None:
    app, sess = _plan_session(tmp_path, mode=mode)
    out = plan_mode_reminder(app, sess.id, sess)
    assert out == ""
    # No suppression state is created for a non-plan session.
    assert _PLAN_REMINDER_STATE_KEY not in (sess.metadata or {})


def test_suppression_state_lives_on_session_metadata(tmp_path: Path) -> None:
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)
    fresh = app.state.sessions.get(sess.id)
    state = fresh.metadata[_PLAN_REMINDER_STATE_KEY]
    assert state["turn_index"] == 1
    assert state["last_full_turn"] == 1
    assert state["compactions_at_last_full"] == 0


# --------------------------------------------------------------------------- #
# P1.3 #1065 — plan-file lifecycle (path + existence + create/edit guidance)   #
# --------------------------------------------------------------------------- #

_LEDGER_HEADERS = "An unknown is working state"
_STRUCTURE_HINT = "Fit the plan to the task"
_STALENESS = "judge whether it still fits this task"
_SHOW_THE_PLAN = "The person reviews the saved plan file itself"
_CREATE_ONLY = "No plan file exists yet"
_EDIT_ONLY = "already exists at"


def test_plan_file_path_recorded_on_first_plan_turn(tmp_path: Path) -> None:
    """The deterministic plan-file path is computed and recorded on session.metadata."""
    app, sess = _plan_session(tmp_path)
    assert _PLAN_FILE_METADATA_KEY not in (sess.metadata or {})
    plan_mode_reminder(app, sess.id, sess)

    fresh = app.state.sessions.get(sess.id)
    plan_file = fresh.metadata[_PLAN_FILE_METADATA_KEY]
    assert plan_file  # a non-empty path was recorded
    recorded = Path(plan_file)
    assert recorded.parent == _session_plans(app, sess)  # directly under the plans dir
    assert recorded.suffix == ".md"
    assert recorded_plan_file(fresh) == plan_file


def test_live_turn_plan_path_matches_workspace_file_boundary(tmp_path: Path) -> None:
    """The recorded plan is writable by plan_update when a server hosts a workspace outside its
    checkout; a file tool cannot write it in plan mode."""

    app, sess = _plan_session(tmp_path)
    workspace = tmp_path / "external-workspace"
    with tool_workspace_context(str(workspace)):
        plan_mode_reminder(app, sess.id, sess)
        plan_file = app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY]
        assert Path(plan_file).parent == (paths.workspace_state_dir(workspace) / "plans").resolve()
        from clio_agent.gact.session_plan import update_plan

        assert update_plan(app, sess.id, content="# Plan")["plan_file"] == plan_file
        assert Path(plan_file).read_text(encoding="utf-8") == "# Plan\n"
        assert (
            resolve(
                "tool",
                "fs_write_file",
                policies=[],
                session_id=sess.id,
                path=plan_file,
                mode="plan",
            )
            == "deny"
        )


def test_plan_injection_resolves_and_creates_workspace_plan_dir_without_tool_context(
    tmp_path: Path,
) -> None:
    """Turn enrichment resolves the session workspace before tool execution binds its context."""

    app, sess = _plan_session(tmp_path)
    workspace = tmp_path / "external-workspace"
    app.state.workspaces.update(sess.workspace_id, root_path=str(workspace))

    plan_mode_reminder(app, sess.id, sess)

    plan_file = Path(app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY])
    expected = (paths.workspace_state_dir(workspace) / "plans").resolve()
    assert plan_file.parent == expected
    assert expected.is_dir()


def test_first_plan_turn_creates_only_the_owned_plan_directory(
    tmp_path: Path,
) -> None:
    """A clean checkout can write its first plan without CLIO pre-writing content."""

    workspace = tmp_path / "clean-checkout"
    owned_plans = paths.workspace_state_dir(workspace) / "plans"
    app, sess = _plan_session(tmp_path)
    app.state.workspaces.update(sess.workspace_id, root_path=str(workspace))
    assert not owned_plans.exists()

    plan_mode_reminder(app, sess.id, sess)

    plan_file = Path(app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY])
    assert owned_plans.is_dir()
    assert plan_file.parent == owned_plans.resolve(strict=False)
    assert not plan_file.exists()


def test_plan_file_path_is_stable_across_turns(tmp_path: Path) -> None:
    """The recorded path does not change turn to turn (recorded once, re-read thereafter)."""
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)
    first = app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY]
    for _ in range(3):
        plan_mode_reminder(app, sess.id, sess)
    later = app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY]
    assert first == later


def test_recorded_plan_path_is_written_by_plan_update_only(tmp_path: Path) -> None:
    """A file-tool write to the recorded plan path is denied in plan mode: plan_update owns it."""
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)
    plan_file = app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY]
    action = resolve(
        "tool",
        "fs_write_file",
        policies=[],
        session_id=sess.id,
        path=plan_file,
        mode="plan",
    )
    assert action == "deny"


def test_reminder_shows_create_guidance_when_file_absent(tmp_path: Path) -> None:
    """With no plan file on disk, the FULL reminder tells the model to CREATE it at the path."""
    app, sess = _plan_session(tmp_path)
    out = plan_mode_reminder(app, sess.id, sess)
    plan_file = app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY]
    assert _CREATE_ONLY in out
    assert _EDIT_ONLY not in out
    assert plan_file in out
    assert not plan_file_exists(app.state.sessions.get(sess.id))


def test_reminder_shows_edit_guidance_when_file_present(tmp_path: Path) -> None:
    """Once the plan file exists on disk, the FULL reminder switches to incremental-edit guidance."""
    app, sess = _plan_session(tmp_path)
    # Turn 1 computes + records the path (file not yet written).
    plan_mode_reminder(app, sess.id, sess)
    plan_file = Path(app.state.sessions.get(sess.id).metadata[_PLAN_FILE_METADATA_KEY])
    # The MODEL writes the plan (simulated) -> existence flips.
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text("# Plan\n", encoding="utf-8")
    assert plan_file_exists(app.state.sessions.get(sess.id))
    # Force a FULL reminder (post-compaction) so the create/edit branch is visible.
    _append_compaction(app, sess.id)
    out = plan_mode_reminder(app, sess.id, sess)
    assert _FULL_ONLY in out
    assert _EDIT_ONLY in out
    assert _CREATE_ONLY not in out


def test_full_reminder_contains_ledger_structure_staleness_and_show_rules(tmp_path: Path) -> None:
    """The FULL reminder carries the epistemic ledger, structure hint, staleness + show rules."""
    app, sess = _plan_session(tmp_path)
    out = plan_mode_reminder(app, sess.id, sess)
    assert _LEDGER_HEADERS in out
    assert _STRUCTURE_HINT in out
    assert _STALENESS in out
    assert _SHOW_THE_PLAN in out


def test_full_reminder_distinguishes_plan_artifact_from_requested_target(tmp_path: Path) -> None:
    """A short create-file request cannot be mistaken for the plan document itself.

    The reminder is a block of its own (the user's request is a separate message), so the
    distinction must live in the reminder's wording alone.
    """

    app, sess = _plan_session(tmp_path)

    out = plan_mode_reminder(app, sess.id, sess)

    assert "The plan file holds your plan, not the deliverable the person asked for" in out
    assert "how the requested result will be made and checked after approval" in out
    assert "The deliverable's names and places come from the person's request" in out


def test_sparse_reminder_stays_a_one_liner(tmp_path: Path) -> None:
    """The SPARSE reminder is a single line: no ledger/structure/staleness/show guidance."""
    app, sess = _plan_session(tmp_path)
    plan_mode_reminder(app, sess.id, sess)  # turn 1 -> full
    out = plan_mode_reminder(app, sess.id, sess)  # turn 2 -> sparse
    assert PLAN_MODE_REMINDER_MARKER in out
    assert "\n" not in out  # the sparse block itself is one line
    for absent in (_LEDGER_HEADERS, _STRUCTURE_HINT, _STALENESS, _SHOW_THE_PLAN):
        assert absent not in out


@pytest.mark.parametrize("mode", ["edit", "architect"])
def test_non_plan_mode_records_no_plan_file(tmp_path: Path, mode: str) -> None:
    """edit/architect sessions get no plan reminder AND no recorded plan-file path."""
    app, sess = _plan_session(tmp_path, mode=mode)
    out = plan_mode_reminder(app, sess.id, sess)
    assert out == ""
    fresh = app.state.sessions.get(sess.id)
    assert _PLAN_FILE_METADATA_KEY not in (fresh.metadata or {})
    assert recorded_plan_file(fresh) is None
