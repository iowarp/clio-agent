"""A conclusion reports which entries of its study still show no outcome."""

from __future__ import annotations

from clio_agent.gact.science_log.unsettled import said, unsettled

STUDY = [
    {"id": "q1", "type": "question", "status": "open", "branch": "main", "fields": {"statement": "How much porosity?"}},
    {"id": "h1", "type": "hypothesis", "status": "refuted", "branch": "main", "fields": {"claim": "none"}},
    {"id": "e1", "type": "experiment", "status": "running", "branch": "main", "fields": {"method": "threshold  ladder"}},
    {"id": "e2", "type": "experiment", "status": "done", "branch": "main", "fields": {}},
    {"id": "o1", "type": "observation", "status": "recorded", "branch": "main", "fields": {}},
    {"id": "e3", "type": "experiment", "status": "planned", "branch": "other", "fields": {}},
]  # fmt: skip


def test_open_questions_and_running_experiments_are_named_decided_ones_are_not() -> None:
    rows = unsettled(STUDY)
    assert [(row["id"], row["status"]) for row in rows] == [
        ("q1", "open"),
        ("e1", "running"),
        ("e3", "planned"),
    ]
    assert rows[1]["label"] == "threshold ladder"


def test_a_branch_reads_only_its_own_entries() -> None:
    assert [row["id"] for row in unsettled(STUDY, branch="main")] == ["q1", "e1"]


def test_the_sentence_names_each_entry_and_is_empty_when_all_are_decided() -> None:
    text = said(unsettled(STUDY, branch="main"))
    assert "question q1 (open): How much porosity?" in text and "set_status" in text
    assert said(unsettled([STUDY[1], STUDY[3], STUDY[4]])) == ""
