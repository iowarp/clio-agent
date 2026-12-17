"""The states of a study an agent may not end a turn on, read from the log and transcript."""

from __future__ import annotations

from collections import Counter

from clio_agent.gact.science_log.finish_state import (
    calls_since,
    undecided_after_conclusion,
    work_message,
)

QUESTION = {
    "id": "q",
    "type": "question",
    "status": "open",
    "branch": "s",
    "fields": {},
    "created_at": "1",
}
RUNNING = {
    "id": "e",
    "type": "experiment",
    "status": "running",
    "branch": "s",
    "fields": {},
    "created_at": "2",
}
CONCLUSION = {
    "id": "c",
    "type": "conclusion",
    "status": "recorded",
    "branch": "s",
    "fields": {},
    "created_at": "3",
}


def test_an_open_study_without_a_conclusion_may_end_a_turn() -> None:
    assert undecided_after_conclusion([QUESTION, RUNNING], "s") == []


def test_a_concluded_branch_names_what_it_left_undecided() -> None:
    """SABOTAGE: ignore the conclusion and every open study holds every turn."""
    rows = undecided_after_conclusion([QUESTION, RUNNING, CONCLUSION], "s")
    assert [row["id"] for row in rows] == ["q", "e"]


def test_a_withdrawn_conclusion_or_another_branchs_does_not_hold() -> None:
    withdrawn = {**CONCLUSION, "status": "withdrawn"}
    elsewhere = {**CONCLUSION, "branch": "other"}
    assert undecided_after_conclusion([QUESTION, withdrawn], "s") == []
    assert undecided_after_conclusion([QUESTION, elsewhere], "s") == []


def test_an_experiment_started_after_the_conclusion_may_wait_on_the_person() -> None:
    """Live: a review opened in 3D Slicer after a first conclusion looped the hold."""
    review = {**RUNNING, "id": "e2", "created_at": "4"}
    settled = [{**QUESTION, "status": "answered"}, {**RUNNING, "status": "done"}, CONCLUSION]
    assert undecided_after_conclusion([*settled, review], "s") == []


def _call(name: str, at: str) -> dict[str, object]:
    return {"type": "tool_call", "tool_name": name, "metadata": {"started_at": at}, "input": {}}


MESSAGES = [
    {"created_at": "2026-01-01T10:00:00+00:00", "parts": [_call("relay_run", "2026-01-01T10:00:01+00:00")]},
    {
        "created_at": "2026-01-01T11:00:00+00:00",
        "parts": [
            _call("relay_run", "2026-01-01T11:00:01+00:00"),
            _call("fs_read_file", "2026-01-01T11:00:02+00:00"),
            {"type": "tool_call", "tool_name": "relay_run", "metadata": {}, "input": {}},
            {"type": "text", "text": "done"},
        ],
    },
]  # fmt: skip


def test_only_calls_after_the_last_entry_that_run_or_change_something_count() -> None:
    found = calls_since(
        MESSAGES, "2026-01-01T10:30:00+00:00", lambda name, _args: name != "fs_read_file"
    )
    assert found == Counter({"relay_run": 2})  # the second falls back to its message's time


def test_the_message_names_the_calls_and_leaves_the_judgement_to_the_agent() -> None:
    text = work_message(Counter({"relay_run": 3, "shell_bash": 1}), "2026-01-01T10:30:00+00:00")
    assert "no entry after 10:30:00 UTC" in text and "4 calls" in text
    assert "relay_run ×3, shell_bash" in text
    assert "If none of them belongs to the study, end the turn." in text
