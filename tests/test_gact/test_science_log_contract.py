"""The science log as gact-tui and the agent see it.

The log read (``GET /v1/sessions/{sid}/science-log``) for every entry type, every
refusal's reason code as the tool returns it, and the rows of each study source. The
tools are the functions the ``science-log`` plugin claims, called with the turn's
context, and the calls an observation cites are transcript rows as the tool observer
records them.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.gact.science_log import tools
from clio_agent.gact.science_log.entries import EntryRejected
from clio_agent.gact.science_log.store import science_log
from clio_agent.gact.task_result_spill import save_task_result
from clio_agent.gact.types import Message, Part
from clio_agent.platform_paths import win_extended_path

HEADERS = {"X-GACT-Version": "0.3"}
PERSON = {"approved": True, "answered_by": {"kind": "person", "id": "local"}, "question": "Allow?"}
NO = {**PERSON, "approved": False}


class Study:
    """One conversation in a study: its tools called the way a turn calls them."""

    def __init__(self, app: Any, client: TestClient, sid: str) -> None:
        self.app, self.client, self.sid = app, client, sid
        self.log = science_log(app)
        self._calls = 0

    def tool(self, name: str, *args: Any, sid: str | None = None, **kwargs: Any) -> Any:
        tokens = [context.set_app(self.app), context.set_session_id(sid or self.sid)]
        try:
            result = getattr(tools, name)(*args, **kwargs)
            return asyncio.run(result) if asyncio.iscoroutine(result) else result
        finally:
            for token in reversed(tokens):
                context.reset(token)

    def entry(self, kind: str, fields: dict[str, Any], links: Any = None, **kw: Any) -> Any:
        return self.tool("log_entry", kind, fields, links, **kw)

    def call(
        self,
        tool: str,
        result: Any,
        *,
        structured: bool = True,
        sid: str | None = None,
        args: dict[str, Any] | None = None,
        started_at: str = "",
    ) -> str:
        """Record one finished call in the transcript; returns its call id."""

        self._calls += 1
        owner = sid or self.sid
        call_id = f"call_{self._calls}"
        began = datetime.now(timezone.utc) + timedelta(seconds=self._calls)
        started = started_at or began.isoformat()
        ended = (datetime.fromisoformat(started) + timedelta(seconds=30)).isoformat()
        self.app.state.messages.setdefault(owner, []).append(
            Message(
                id="msg_" + call_id,
                session_id=owner,
                role="assistant",
                created_at=started,
                updated_at=started,
                parts=[
                    Part(
                        type="tool_call",
                        call_id=call_id,
                        tool_name=tool,
                        input=args or {"setting": 2},
                        metadata={"started_at": started},
                    ),
                    Part(
                        type="tool_result",
                        call_id=call_id,
                        tool_name=tool,
                        content=[Part(type="text", text=json.dumps(result))],
                        structured_content=result if structured else None,
                        metadata={"completed_at": ended},
                    ),
                ],
            )
        )
        return call_id

    def run(
        self,
        experiment: str,
        check: str,
        result: Any,
        field: str,
        *,
        tool: str = "run_python",
        **kw: Any,
    ) -> Any:
        """An observation that resolves ``check`` from a new call's result."""

        call_id = self.call(tool, result, **kw)
        return self.entry(
            "observation",
            {"from_calls": [call_id], "outcome": {"call": call_id, "field": field}},
            {"experiment": experiment, "check": check},
            sid=kw.get("sid"),
        )

    def read(self) -> dict[str, Any]:
        response = self.client.get(f"/v1/sessions/{self.sid}/science-log", headers=HEADERS)
        assert response.status_code == 200, response.text
        return response.json()

    def entries(self) -> dict[str, dict[str, Any]]:
        return {entry["id"]: entry for entry in self.read()["entries"]}

    def source(self, study: str, source: str, **body: Any) -> dict[str, Any]:
        response = self.client.post(
            f"/v1/studies/{study}/table-query",
            json={"source": source, **body},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
def study(tmp_path: Path) -> Any:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        session = app.state.sessions.create(workspace_id="ws_default", title="Bench study")
        yield Study(app, client, session.id)


def _frame(s: Study) -> dict[str, str]:
    """A question, one idea and one experiment under it."""

    question = s.entry("question", {"statement": "What sets the period?"})
    idea = s.entry(
        "hypothesis",
        {"claim": "Arm length sets it", "refuting_prediction": "No change with length"},
        {"question": question["id"]},
    )
    experiment = s.entry(
        "experiment",
        {"method": "Sweep the arm length", "sample_size": 3},
        {"hypothesis": idea["id"]},
    )
    assert all(row["accepted"] for row in (question, idea, experiment))
    return {"question": question["id"], "idea": idea["id"], "experiment": experiment["id"]}


def _check(s: Study, serves: str, role: str = "objective", **fields: Any) -> Any:
    return s.entry(
        "check",
        {
            "statement": "Ten-cycle time within 0.2 s of 12 s",
            "role": role,
            "method": "check script; verdict in value.ok",
            "basis": "the person's request",
            **fields,
        },
        {"serves": serves},
    )


def _conclude(s: Study, question: str, cites: list[str], **fields: Any) -> Any:
    return s.entry(
        "conclusion",
        {
            "claims": [{"text": "The arm length gives the time", "cites": cites}],
            "confidence": "medium",
            "relation": "answers",
            **fields,
        },
        {"question": question},
    )


def test_a_check_is_refused_without_basis_serves_or_with_two_statements(study: Study) -> None:
    ids = _frame(study)
    before = len(study.read()["entries"])
    no_basis = study.entry(
        "check",
        {"statement": "x", "role": "objective", "method": "m"},
        {"serves": ids["question"]},
    )
    no_serves = study.entry(
        "check", {"statement": "x", "role": "objective", "method": "m", "basis": "b"}
    )
    both = study.entry(
        "check",
        {"statement": "x", "plan_item": 1, "role": "objective", "method": "m", "basis": "b"},
        {"serves": ids["question"]},
    )
    assert [row["reason"] for row in (no_basis, no_serves, both)] == [
        "entry_fields_invalid",
        "entry_links_invalid",
        "check_statement_with_plan_item",
    ]
    assert "basis" in no_basis["error"] and "serves" in no_serves["error"]
    # A plan item needs an approved plan, which this conversation does not have.
    unplanned = study.entry(
        "check",
        {"plan_item": 1, "role": "objective", "method": "m", "basis": "the plan"},
        {"serves": ids["question"]},
    )
    assert unplanned["reason"] == "plan_missing"
    assert len(study.read()["entries"]) == before


def test_an_outcome_is_copied_from_a_cited_call_and_never_typed(study: Study) -> None:
    ids = _frame(study)
    check = _check(study, ids["question"])["id"]
    cited = study.call("run_python", {"value": {"ok": True, "note": "probably fine"}})
    other = study.call("run_python", {"value": {"ok": True}})
    links = {"experiment": ids["experiment"], "check": check}

    def observe(fields: dict[str, Any], links: Any = links) -> str:
        return study.entry("observation", {"from_calls": [cited], **fields}, links)["reason"]

    assert observe({"outcome": {"call": cited, "field": "value.ok"}}, ids["experiment"]) == (
        "entry_links_invalid"
    )
    assert (
        observe(
            {"outcome": {"call": cited, "field": "value.ok"}}, {"experiment": ids["experiment"]}
        )
        == "outcome_without_check"
    )
    assert observe({}) == "outcome_missing"
    assert observe({"outcome": {"call": other, "field": "value.ok"}}) == "outcome_call_uncited"
    assert observe({"outcome": {"call": cited, "field": "value.note"}}) == "outcome_value_invalid"
    assert observe({"outcome": {"call": cited, "field": "value.missing"}}) == (
        "measurement_field_unknown"
    )
    # The verdict in the writer's own words is not a field the entry has.
    assert observe({"outcome": {"call": cited, "field": "value.ok", "value": "pass"}}) == (
        "entry_fields_invalid"
    )
    assert study.entries()[check]["derived"]["state"] == "unresolved"


def test_a_check_keeps_every_outcome_under_its_idea(study: Study) -> None:
    ids = _frame(study)
    check = _check(study, ids["question"])["id"]
    first = study.run(ids["experiment"], check, {"value": False}, "value")
    second = study.run(
        ids["experiment"], check, {"exit_code": 3, "stdout": ""}, "exit_code", tool="shell"
    )
    third = study.run(
        ids["experiment"], check, {"verdict": {"holds": True}}, "verdict.holds", tool="measure"
    )
    entries = study.entries()
    assert [entries[row["id"]]["fields"]["outcome"]["value"] for row in (first, second, third)] == [
        "fail",
        "fail",
        "pass",
    ]
    derived = entries[check]["derived"]
    assert (derived["state"], derived["results"]) == ("mixed", 3)
    assert derived["ideas"] == [
        {
            "hypothesis": ids["idea"],
            "pass": 1,
            "fail": 2,
            "inconclusive": 0,
            "observations": [first["id"], second["id"], third["id"]],
        }
    ]
    assert derived["declared_after_run"] is False and derived["approved_in_plan"] is False
    # The text forms and a zero exit code read the same way.
    for result, field, value in (
        ({"value": "inconclusive"}, "value", "inconclusive"),
        ({"exit_code": 0}, "exit_code", "pass"),
        ({"value": "FAIL"}, "value", "fail"),
    ):
        made = study.run(ids["experiment"], check, result, field)
        assert study.entries()[made["id"]]["fields"]["outcome"]["value"] == value


def test_a_check_written_after_its_run_says_so(study: Study) -> None:
    ids = _frame(study)
    early = study.call("run_python", {"value": True}, started_at="2020-01-01T00:00:00+00:00")
    check = _check(study, ids["experiment"], role="evidence")
    assert check["accepted"]
    made = study.entry(
        "observation",
        {"from_calls": [early], "outcome": {"call": early, "field": "value"}},
        {"experiment": ids["experiment"], "check": check["id"]},
    )
    assert made["accepted"]
    assert study.entries()[check["id"]]["derived"]["declared_after_run"] is True


def test_superseding_asks_only_after_an_outcome(study: Study) -> None:
    ids = _frame(study)
    untested = _check(study, ids["question"])["id"]
    replaced = study.entry(
        "check",
        {"statement": "Within 0.3 s", "role": "objective", "method": "m", "basis": "the person"},
        {"serves": ids["question"], "supersedes": untested},
    )
    assert replaced["accepted"]
    entries = study.entries()
    assert entries[untested]["status"] == "superseded"
    assert entries[untested]["status_reason"] == replaced["id"]
    assert entries[replaced["id"]]["derived"]["changed_after_outcome"] is False

    study.run(ids["experiment"], replaced["id"], {"value": False}, "value")
    fields = {"statement": "Within 0.5 s", "role": "objective", "method": "m", "basis": "person"}
    links = {"serves": ids["question"], "supersedes": replaced["id"]}
    ask = study.log.approval_for_write(study.sid, "check", fields, links)
    assert ask is not None and ask["decision"] == "supersede" and "Within 0.5 s" in ask["prompt"]
    with pytest.raises(EntryRejected) as unasked:
        study.log.write(study.sid, "check", fields, links, "sup-unasked")
    assert unasked.value.reason == "approval_required"
    with pytest.raises(EntryRejected) as refused:
        study.log.write(study.sid, "check", fields, links, "sup-no", decision=NO)
    assert refused.value.reason == "not_approved"
    assert study.entries()[replaced["id"]]["status"] == "open"
    allowed = study.log.write(study.sid, "check", fields, links, "sup-yes", decision=PERSON)
    entries = study.entries()
    assert entries[replaced["id"]]["status"] == "superseded"
    assert entries[replaced["id"]]["status_by"] == PERSON["answered_by"]
    assert entries[replaced["id"]]["derived"]["superseded_by"] == allowed["id"]
    assert entries[allowed["id"]]["derived"]["changed_after_outcome"] is True
    decisions = [row for row in study.read()["stops"] if row["kind"] == "decision"]
    assert [(row["attempted"], row["approved"]) for row in decisions] == [
        ("supersede", False),
        ("supersede", True),
    ]


def test_the_conclusion_gate_names_the_checks_and_records_each_stop(study: Study) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"])["id"]
    first = _conclude(study, ids["question"], [ids["idea"]])
    assert (first["reason"], first["checks"]) == ("check_unresolved", [target])
    failed = study.run(ids["experiment"], target, {"value": False}, "value")
    second = _conclude(study, ids["question"], [failed["id"]])
    assert (second["reason"], second["checks"]) == ("objective_unmet", [target])
    passed = study.run(ids["experiment"], target, {"value": True}, "value")
    # A passing run stands, and the answer still has to name it.
    uncited = _conclude(study, ids["question"], [failed["id"]])
    assert uncited["reason"] == "objective_unmet"
    third = _conclude(study, ids["question"], [passed["id"]])
    assert third["reason"] == "validation_missing"
    stops = study.read()["stops"]
    assert [(row["kind"], row["attempted"], row["reason"]) for row in stops] == [
        ("stop", "conclusion", "check_unresolved"),
        ("stop", "conclusion", "objective_unmet"),
        ("stop", "conclusion", "objective_unmet"),
        ("stop", "conclusion", "validation_missing"),
    ]
    assert stops[0]["checks"] == [target] and stops[0]["branch"] == study.sid
    assert not [e for e in study.read()["entries"] if e["type"] == "conclusion"]
    # The same stops reach the agent through its read.
    assert [row["reason"] for row in study.tool("query_log", {"type": "check"})["stops"]] == [
        row["reason"] for row in stops
    ]

    accepted = _conclude(
        study, ids["question"], [passed["id"]], unvalidated=["Lift: no solver here"]
    )
    assert accepted["accepted"]
    record = study.entries()[accepted["id"]]
    assert record["fields"]["unvalidated"] == ["Lift: no solver here"]
    assert record["derived"]["checks"] == [
        {"id": target, "role": "objective", "status": "open", "state": "mixed"}
    ]
    [stood] = record["derived"]["targets"]
    assert stood["cited"] == [passed["id"]] and stood["hypothesis"] == ids["idea"]
    assert stood["others"] == [{"observation": failed["id"], "value": "fail"}]


def test_a_failed_evidence_check_informs_and_does_not_refuse(study: Study) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"])["id"]
    evidence = _check(study, ids["idea"], role="evidence", statement="Textbook law holds")["id"]
    passed = study.run(ids["experiment"], target, {"value": True}, "value")
    informed = study.run(ids["experiment"], evidence, {"value": False}, "value")
    accepted = _conclude(study, ids["question"], [passed["id"], informed["id"]])
    assert accepted["accepted"]
    states = {
        row["id"]: row["state"] for row in study.entries()[accepted["id"]]["derived"]["checks"]
    }
    assert states == {target: "pass", evidence: "fail"}


def test_no_run_overtakes_another_across_ideas(study: Study) -> None:
    ids = _frame(study)
    other = study.entry(
        "hypothesis",
        {"claim": "Temperature sets it", "refuting_prediction": "No change with temperature"},
        {"question": ids["question"], "arises_from": ids["idea"]},
    )
    second = study.entry(
        "experiment", {"method": "Sweep the temperature"}, {"hypothesis": other["id"]}
    )
    target = _check(study, ids["question"])["id"]
    passed = study.run(ids["experiment"], target, {"value": True}, "value")
    failed = study.run(second["id"], target, {"value": False}, "value")
    on_failure = _conclude(study, ids["question"], [failed["id"]], unvalidated=["nothing else"])
    assert on_failure["reason"] == "objective_unmet"
    accepted = _conclude(study, ids["question"], [passed["id"]], unvalidated=["nothing else"])
    assert accepted["accepted"]
    [stood] = study.entries()[accepted["id"]]["derived"]["targets"]
    assert stood["hypothesis"] == ids["idea"] and stood["others"] == []
    assert stood["elsewhere"] == [
        {"observation": failed["id"], "value": "fail", "hypothesis": other["id"]}
    ]
    assert study.entries()[accepted["id"]]["derived"]["one_idea"] is True


def test_a_waive_carries_the_persons_answer(study: Study) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"])["id"]
    failed = study.run(ids["experiment"], target, {"value": False}, "value")
    ask = study.log.approval_for_status(study.sid, target, "waived", "out of reach here")
    assert ask is not None
    assert ask["prompt"] == (
        "Waive check 'Ten-cycle time within 0.2 s of 12 s': out of reach here. Allow?"
    )
    with pytest.raises(EntryRejected) as refused:
        study.log.set_status(study.sid, target, "waived", "out of reach here", "w1", decision=NO)
    assert refused.value.reason == "not_approved"
    assert study.entries()[target]["status"] == "open"
    study.log.set_status(study.sid, target, "waived", "out of reach here", "w2", decision=PERSON)
    waived = study.entries()[target]
    assert (waived["status"], waived["status_reason"]) == ("waived", "out of reach here")
    assert waived["status_by"] == {"kind": "person", "id": "local"}
    accepted = _conclude(study, ids["question"], [failed["id"]], unvalidated=["The target"])
    assert accepted["accepted"]
    assert study.entries()[accepted["id"]]["derived"]["checks"] == [
        {"id": target, "role": "objective", "status": "waived", "state": "fail"}
    ]
    # Superseded is only ever derived from the check that replaces it.
    direct = study.tool("set_status", target, "superseded", "changed my mind")
    assert direct["reason"] == "status_invalid"


def test_the_log_read_carries_every_entry_type(study: Study) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"], kind="target")["id"]
    call = study.call("measure", {"reading": {"seconds": 12.1}, "ok": True})
    assert study.tool("link", ids["experiment"], "ran", f"call:{study.sid}/{call}")["accepted"]
    run = study.entry(
        "observation",
        {
            "from_calls": [call],
            "result": "12.1 s at 0.35 m",
            "measurements": [
                {"metric": "ten_cycle_time", "source": {"call": call, "field": "reading.seconds"}}
            ],
            "outcome": {"call": call, "field": "ok"},
        },
        {"experiment": ids["experiment"], "check": target},
    )
    evidence = study.entry(
        "evidence",
        {"interpretation": "Longer arm, longer period", "strength": "moderate"},
        {"observation": run["id"], "supports": ids["idea"]},
    )
    conflict = study.entry(
        "conflict", {"description": "Two runs disagree"}, {"between": [run["id"], evidence["id"]]}
    )
    second = study.entry("question", {"statement": "Does temperature matter?"})
    reframe = study.entry(
        "reframe",
        {"rationale": "Length alone does not explain it"},
        {"old_question": ids["question"], "new_question": second["id"], "evidence": run["id"]},
    )
    conclusion = _conclude(study, ids["question"], [run["id"]], unvalidated=["Humidity"])
    for made in (run, evidence, conflict, second, reframe, conclusion):
        assert made["accepted"], made
    read = study.read()
    assert read["in_study"] and read["study"] == ids["question"]
    by_type: dict[str, list[dict[str, Any]]] = {}
    for entry in read["entries"]:
        by_type.setdefault(entry["type"], []).append(entry)
    assert set(by_type) == {
        "question",
        "hypothesis",
        "experiment",
        "observation",
        "evidence",
        "conflict",
        "reframe",
        "conclusion",
        "check",
    }
    [observation] = by_type["observation"]
    assert observation["fields"]["outcome"] == {
        "call": f"call:{study.sid}/{call}",
        "field": "ok",
        "value": "pass",
        "raw": True,
    }
    assert observation["fields"]["measurements"][0]["value"] == 12.1
    assert observation["fields"]["lineage"][0]["tool"] == "measure"
    [check] = by_type["check"]
    assert check["status"] == "open" and check["fields"]["kind"] == "target"
    assert check["derived"]["state"] == "pass" and check["derived"]["question"] == ids["question"]
    assert check["derived"]["newest_outcome"] == observation["id"]
    # Its run ended and the conclusion cites its observation, which records the verdict.
    assert by_type["experiment"][0]["status"] == "done"
    assert read["stops"] == []
    # The agent's read returns the same checks, and its type filter takes "check".
    queried = study.tool("query_log", {"type": "check"})
    assert [entry["id"] for entry in queried["entries"]] == [target]
    assert queried["entries"][0]["derived"]["results"] == 1


def test_the_study_sources_have_their_rows(study: Study) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"], kind="target")["id"]
    call = study.call("measure", {"seconds": 12.1, "ok": True})
    run = study.entry(
        "observation",
        {
            "from_calls": [call],
            "measurements": [
                {
                    "metric": "ten_cycle_time",
                    "source": {"call": call, "field": "seconds"},
                    "unit": "s",
                    "conditions": {"arm_m": 0.35},
                }
            ],
            "outcome": {"call": call, "field": "ok"},
        },
        {"experiment": ids["experiment"], "check": target},
    )
    study_id = ids["question"]
    checks = study.source(study_id, "checks")
    assert checks["totalRows"] == 1
    row = {name: values[0] for name, values in checks["columns"].items()}
    assert {
        key: row[key]
        for key in (
            "id",
            "role",
            "kind",
            "status",
            "state",
            "results",
            "passes",
            "failures",
            "declared_after_run",
            "changed_after_outcome",
            "approved_in_plan",
            "newest_outcome",
        )
    } == {
        "id": target,
        "role": "objective",
        "kind": "target",
        "status": "open",
        "state": "pass",
        "results": 1,
        "passes": 1,
        "failures": 0,
        "declared_after_run": False,
        "changed_after_outcome": False,
        "approved_in_plan": False,
        "newest_outcome": run["id"],
    }
    assert row["statement"] and row["method"] and row["basis"] and row["resolved_at"]
    assert row["serves"] == ids["question"] and row["branch"] == study.sid
    measurements = study.source(study_id, "measurements")
    assert measurements["columns"]["value"] == [12.1]
    assert measurements["columns"]["condition.arm_m"] == [0.35]
    entries = study.source(study_id, "entries")
    assert sorted(set(entries["columns"]["type"])) == [
        "check",
        "experiment",
        "hypothesis",
        "observation",
        "question",
    ]
    bad = study.client.post(
        f"/v1/studies/{study_id}/table-query", json={"source": "nothing"}, headers=HEADERS
    )
    assert bad.status_code == 400 and bad.json()["error"]["error"] == "study_uri_invalid"


def test_the_refusals_that_guard_links_citations_and_sources(study: Study) -> None:
    orphan = study.entry(
        "hypothesis", {"claim": "c", "refuting_prediction": "p"}, {"question": "e_none"}
    )
    assert orphan["reason"] == "study_missing"
    ids = _frame(study)
    call = study.call("measure", {"seconds": 12.1})

    def refused(kind: str, fields: dict[str, Any], links: Any = None) -> str:
        return study.entry(kind, fields, links)["reason"]

    assert refused("theory", {}) == "entry_type_unknown"
    assert refused("question", {"statement": "q", "budget": {"amount": 1, "unit": "run"}}) == (
        "budget_not_root"
    )
    assert refused("hypothesis", {"claim": "c"}, {"question": ids["question"]}) == (
        "entry_fields_invalid"
    )
    assert refused("experiment", {"method": "m"}, {"hypothesis": "e_missing"}) == (
        "link_target_unknown"
    )
    assert refused("experiment", {"method": "m"}, {"hypothesis": ids["question"]}) == (
        "link_target_type"
    )
    observe = {"experiment": ids["experiment"]}
    assert refused("observation", {"from_calls": []}, observe) == "lineage_missing"
    assert refused("observation", {"from_calls": ["call:nowhere/call_x"]}, observe) == (
        "lineage_call_unknown"
    )
    assert (
        refused(
            "observation",
            {
                "from_calls": [call],
                "measurements": [{"metric": "m", "source": {"call": call, "field": "no"}}],
            },
            observe,
        )
        == "measurement_field_unknown"
    )
    assert (
        refused(
            "observation",
            {
                "from_calls": [call],
                "measurements": [{"metric": "m", "source": {"call": "call_zz", "field": "x"}}],
            },
            observe,
        )
        == "measurement_call_uncited"
    )
    assert (
        refused(
            "conclusion",
            {
                "claims": [{"text": "x", "cites": ["e_missing"]}],
                "confidence": "low",
                "relation": "answers",
            },
            {"question": ids["question"]},
        )
        == "citation_unknown"
    )
    assert refused("view", {"title": "t", "purpose": "p"}, {"serves": ids["question"]}) == (
        "view_needs_dashboard"
    )
    assert refused(
        "view", {"title": "t", "purpose": "p", "dashboard_id": "rep_x"}, {"serves": ids["question"]}
    ) == ("view_dashboard_missing")
    assert study.tool("link", ids["idea"], "proves", ids["question"])["reason"] == (
        "link_relation_invalid"
    )
    assert study.tool("link", ids["idea"], "relates_to", "e_missing")["reason"] == "entry_unknown"
    assert study.tool("set_status", ids["idea"], "refuted", " ")["reason"] == (
        "status_reason_missing"
    )
    assert study.tool("set_status", ids["idea"], "waived", "why")["reason"] == "status_invalid"


def test_a_budget_is_charged_by_every_observation(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        session = app.state.sessions.create(workspace_id="ws_default", title="Budgeted")
        s = Study(app, client, session.id)
        question = s.entry("question", {"statement": "q", "budget": {"amount": 2, "unit": "runs"}})
        idea = s.entry(
            "hypothesis", {"claim": "c", "refuting_prediction": "p"}, {"question": question["id"]}
        )
        experiment = s.entry("experiment", {"method": "m"}, {"hypothesis": idea["id"]})
        call = s.call("measure", {"v": 1})
        links = {"experiment": experiment["id"]}
        assert s.entry("observation", {"from_calls": [call]}, links)["reason"] == "cost_missing"
        assert s.entry("observation", {"from_calls": [call], "cost": 2}, links)["accepted"]
        assert s.entry("observation", {"from_calls": [call], "cost": 1}, links)["reason"] == (
            "budget_exhausted"
        )


def test_a_study_reads_another_study_of_its_workspace_and_cites_only_its_own(
    study: Study,
) -> None:
    ids = _frame(study)
    target = _check(study, ids["question"])["id"]
    passed = study.run(ids["experiment"], target, {"value": True}, "value")
    answer = _conclude(study, ids["question"], [passed["id"]], unvalidated=["Humidity"])
    later = study.app.state.sessions.create(workspace_id="ws_default", title="Follow-up")
    elsewhere = study.app.state.sessions.create(workspace_id="ws_other", title="Elsewhere")

    listed = study.tool("list_studies", sid=later.id)
    assert listed["own_study"] == ""
    [row] = listed["studies"]
    assert {
        key: row[key]
        for key in ("study", "question", "concluded", "ideas", "runs", "results", "checks")
    } == {
        "study": ids["question"],
        "question": "What sets the period?",
        "concluded": True,
        "ideas": 1,
        "runs": 0,
        "results": 1,
        "checks": 1,
    }
    assert study.tool("query_log", None, sid=later.id)["reason"] == "study_missing"
    earlier = study.tool("query_log", {"study": ids["question"], "type": "check"}, sid=later.id)
    assert earlier["study"] == ids["question"]
    assert earlier["entries"][0]["derived"]["state"] == "pass"
    outside = study.tool("query_log", {"study": ids["question"]}, sid=elsewhere.id)
    assert outside["reason"] == "study_outside_workspace"
    assert study.tool("list_studies", sid=elsewhere.id)["studies"] == []
    assert study.tool("query_log", {"study": "e_nothing"}, sid=later.id)["reason"] == (
        "study_not_found"
    )

    new = study.entry(
        "question",
        {"statement": "Does it hold when warmer?"},
        {"builds_on": answer["id"]},
        sid=later.id,
    )
    assert new["accepted"] and new["study"] == new["id"]
    idea = study.entry(
        "hypothesis",
        {"claim": "It holds", "refuting_prediction": "The time moves"},
        {"question": new["id"]},
        sid=later.id,
    )
    experiment = study.entry(
        "experiment", {"method": "Repeat warmer"}, {"hypothesis": idea["id"]}, sid=later.id
    )
    own_call = study.call("measure", {"v": 1}, sid=later.id)
    borrowed = study.entry(
        "evidence",
        {"interpretation": "The first study says so", "strength": "weak"},
        {"observation": passed["id"], "supports": idea["id"]},
        sid=later.id,
    )
    assert borrowed["reason"] == "link_target_unknown"
    own_check = study.entry(
        "check",
        {"statement": "s", "role": "objective", "method": "m", "basis": "b"},
        {"serves": new["id"]},
        sid=later.id,
    )
    earlier_call = study.app.state.messages[study.sid][0].parts[0].call_id
    cited = study.entry(
        "observation",
        {
            "from_calls": [f"call:{study.sid}/{earlier_call}"],
            "outcome": {"call": earlier_call, "field": "value"},
        },
        {"experiment": experiment["id"], "check": own_check["id"]},
        sid=later.id,
    )
    assert cited["reason"] == "lineage_call_outside_branch"
    quoted = study.entry(
        "conclusion",
        {
            "claims": [{"text": "x", "cites": [passed["id"]]}],
            "confidence": "low",
            "relation": "answers",
        },
        {"question": new["id"]},
        sid=later.id,
    )
    assert quoted["reason"] == "citation_unknown"
    assert own_call
    # builds_on leaves the study and nothing else does.
    stray = study.entry(
        "question", {"statement": "Another"}, {"builds_on": new["id"]}, sid=later.id
    )
    assert stray["reason"] == "link_target_unknown"
    follow_up = Study(study.app, study.client, later.id).read()
    assert follow_up["builds_on"] == [
        {
            "from": new["id"],
            "entry": answer["id"],
            "type": "conclusion",
            "study": ids["question"],
            "session_id": study.sid,
            "question": "What sets the period?",
            "summary": "The arm length gives the time",
        }
    ]


PLAN = """# Plan

## Stages

1. Sweep the arm length.

## Acceptance checklist

1. The law predicts three settings it was not fitted on
2. The write-up names the apparatus
"""


def test_a_checklist_item_becomes_a_check_and_the_plan_closes_on_it(study: Study) -> None:
    from clio_agent.gact.session_plan import PlanError, update_plan

    ids = _frame(study)
    bound_fields = {"role": "objective", "method": "script; value.ok", "basis": "the approved plan"}
    serves = {"serves": ids["question"]}
    no_plan = study.entry("check", {**bound_fields, "plan_item": 1}, serves)
    assert no_plan["reason"] == "plan_missing"
    update_plan(study.app, study.sid, content=PLAN, status="active")
    assert study.entry("check", {**bound_fields, "plan_item": 3}, serves)["reason"] == (
        "plan_item_unknown"
    )
    check = study.entry("check", {**bound_fields, "plan_item": 1}, serves)
    entry = study.entries()[check["id"]]
    assert entry["fields"]["statement"] == "The law predicts three settings it was not fitted on"
    assert entry["derived"]["approved_in_plan"] is True

    def refused(**kwargs: Any) -> str:
        with pytest.raises(PlanError) as error:
            update_plan(study.app, study.sid, **kwargs)
        return str(error.value.reason)

    words = [{"item": 1, "evidence": "it looked right"}]
    assert refused(evidence=words) == "plan_evidence_bound"
    assert refused(status="done") == "plan_checks_open"
    stop = study.read()["stops"][-1]
    assert (stop["attempted"], stop["reason"], stop["checks"]) == (
        "close_plan",
        "plan_checks_open",
        [check["id"]],
    )
    failed = study.run(ids["experiment"], check["id"], {"value": False}, "value")
    assert refused(status="done") == "plan_checks_open"  # a target with no passing run
    rows = update_plan(
        study.app, study.sid, evidence=[{"item": 2, "evidence": "section 1 names it"}]
    )["checklist"]
    assert rows[0] == {
        "item": 1,
        "text": entry["fields"]["statement"],
        "evidence": "",
        "check": check["id"],
    }
    passed = study.run(ids["experiment"], check["id"], {"value": True}, "value")
    closed = update_plan(study.app, study.sid, status="done")
    assert closed["status"] == "done"
    assert closed["checklist"][0]["evidence"] == f"check {check['id']}: pass ({passed['id']})"
    assert failed["id"] not in closed["checklist"][0]["evidence"]


def test_an_export_names_its_format_and_refuses_an_empty_one(study: Study) -> None:
    _frame(study)
    assert study.tool("export_measurements", None, "xlsx")["reason"] == "export_format_invalid"
    assert study.tool("export_measurements", None, "csv")["reason"] == "export_empty"


def test_kernel_execute_emits_structured_value_and_preserves_model_text_repr(
    tmp_path: Path,
) -> None:
    from clio_agent.gact.code_mode import kernel_main
    from clio_agent.gact.code_mode.tool import model_text

    loop = asyncio.new_event_loop()
    try:
        namespace: dict[str, Any] = {"__name__": "__main__"}
        cases = [
            ("True", True, "True"),
            ("'pass'", "pass", "'pass'"),
            ("{'ok': True, 'count': 3}", {"ok": True, "count": 3}, "{'ok': True, 'count': 3}"),
        ]
        with open(tmp_path / "kernel_capture.log", "wb+") as capture:
            for code, expected_value, expected_repr in cases:
                done = kernel_main._execute(loop, namespace, code, capture)
                assert done["ok"] is True
                assert done["value"] == expected_value
                assert type(done["value"]) is type(expected_value)
                assert done["value_repr"] == expected_repr
                # Must stay strict-JSON serializable (allow_nan=False).
                json.dumps(done, allow_nan=False)
                rendered = model_text(
                    {
                        "status": "completed",
                        "output": done["output"],
                        "value": done["value"],
                        "value_repr": done["value_repr"],
                        "error": done["error"],
                        "calls": 0,
                        "failed_calls": 0,
                    }
                )
                assert f"Value: {expected_repr}" in rendered
    finally:
        loop.close()

    # Non-finite floats and cyclic containers degrade safely without raising or producing NaN.
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    structured_nan = kernel_main._structured_value({"bad": float("nan"), "loop": cyclic})
    assert isinstance(structured_nan["bad"], str)
    assert isinstance(structured_nan["loop"], dict)
    assert isinstance(structured_nan["loop"]["self"], str)
    json.dumps(structured_nan, allow_nan=False)


def test_shell_bash_json_stdout_spilled_stdout_and_plain_text_errors(
    study: Study, tmp_path: Path
) -> None:
    ids = _frame(study)
    check = _check(study, ids["question"])["id"]
    payload = {
        "no_match": True,
        "by_entry": [
            {"err": 0.0125, "matching": True},
            {"err": 0.4, "matching": False},
        ],
    }
    shell_call = study.call(
        "shell_bash",
        {"exit_code": 0, "stdout": json.dumps(payload), "stderr": ""},
    )
    obs_pass = study.entry(
        "observation",
        {
            "from_calls": [shell_call],
            "measurements": [
                {
                    "metric": "entry0_err",
                    "source": {"call": shell_call, "field": "stdout.by_entry.0.err"},
                }
            ],
            "outcome": {"call": shell_call, "field": "stdout.no_match"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_pass["accepted"], obs_pass
    entry_pass = study.entries()[obs_pass["id"]]
    assert entry_pass["fields"]["outcome"]["value"] == "pass"
    assert entry_pass["fields"]["outcome"]["raw"] is True
    assert entry_pass["fields"]["measurements"][0]["value"] == 0.0125

    obs_fail = study.entry(
        "observation",
        {
            "from_calls": [shell_call],
            "outcome": {"call": shell_call, "field": "stdout.by_entry.1.matching"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_fail["accepted"], obs_fail
    assert study.entries()[obs_fail["id"]]["fields"]["outcome"]["value"] == "fail"

    spill_file = tmp_path / "stdout_spill.txt"
    spill_file.write_text(json.dumps({"no_match": True, "count": 7}), encoding="utf-8")
    spilled_call = study.call(
        "shell_bash",
        {
            "exit_code": 0,
            "stdout": '{"no_match": ',
            "stdout_truncated": True,
            "stdout_spill": {"path": str(spill_file)},
            "stderr": "",
        },
    )
    obs_spill = study.entry(
        "observation",
        {
            "from_calls": [spilled_call],
            "measurements": [
                {
                    "metric": "spilled_count",
                    "source": {"call": spilled_call, "field": "stdout.count"},
                }
            ],
            "outcome": {"call": spilled_call, "field": "stdout.no_match"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_spill["accepted"], obs_spill
    entry_spill = study.entries()[obs_spill["id"]]
    assert entry_spill["fields"]["outcome"]["value"] == "pass"
    assert entry_spill["fields"]["measurements"][0]["value"] == 7

    plain_call = study.call(
        "shell_bash",
        {"exit_code": 0, "stdout": "all checks finished without json\n", "stderr": ""},
    )
    rejected = study.entry(
        "observation",
        {
            "from_calls": [plain_call],
            "outcome": {"call": plain_call, "field": "stdout.no_match"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert rejected["accepted"] is False
    assert rejected["reason"] == "measurement_field_unknown"
    assert "plain text, not a JSON object or list" in rejected["error"]


def test_observations_reject_edited_saved_task_fields(
    study: Study, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    ids = _frame(study)
    check = _check(study, ids["question"])["id"]
    value = {"score": 17, "verdict": "pass", "detail": "report\n" * 500}

    def record() -> tuple[str, Path]:
        saved = save_task_result(study.app, study.sid, "task_run", value, json.dumps(value))
        row = {"handle": "task_run", "pending": False, "status": "completed", **saved}
        return study.call("get_task_result", row), Path(
            win_extended_path(saved["result_file"]["path"])
        )

    call, path = record()
    edited = path.read_bytes().replace(b"17", b"91").replace(b'"pass"', b'"fail"')
    path.write_bytes(edited)
    for prefix in ("result.", ""):
        measurement = {"metric": "score", "source": {"call": call, "field": prefix + "score"}}
        for fields, links in (
            ({"measurements": [measurement]}, {"experiment": ids["experiment"]}),
            (
                {"outcome": {"call": call, "field": prefix + "verdict"}},
                {"experiment": ids["experiment"], "check": check},
            ),
        ):
            refused = study.entry("observation", {"from_calls": [call], **fields}, links)
            assert not refused["accepted"] and refused["reason"] == "measurement_field_unknown"

    alternate, _ = record()
    obs = study.entry(
        "observation",
        {
            "from_calls": [alternate],
            "measurements": [{"metric": "score", "source": {"call": alternate, "field": "score"}}],
            "outcome": {"call": alternate, "field": "result.verdict"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs["accepted"], obs
    stored = study.entries()[obs["id"]]["fields"]
    assert stored["measurements"][0]["value"] == 17
    assert stored["outcome"]["value"] == "pass"
    assert path.read_bytes() == edited


def test_background_task_citation_via_wait_tasks_and_settled_launch_receipt(
    study: Study, tmp_path: Path
) -> None:
    from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot

    ids = _frame(study)
    check = _check(study, ids["question"])["id"]

    # 1. Citing wait_tasks outcomes (nested value.ok and nested exit_code).
    wait_code = study.call(
        "wait_tasks",
        {
            "outcomes": [
                {
                    "handle": "t_wait_1",
                    "status": "completed",
                    "result": {"status": "completed", "value": {"ok": True, "score": 0.91}},
                }
            ]
        },
    )
    obs_wait_code = study.entry(
        "observation",
        {
            "from_calls": [wait_code],
            "measurements": [
                {
                    "metric": "bg_score",
                    "source": {"call": wait_code, "field": "outcomes.0.result.value.score"},
                }
            ],
            "outcome": {"call": wait_code, "field": "outcomes.0.result.value.ok"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_wait_code["accepted"], obs_wait_code
    entry_wait_code = study.entries()[obs_wait_code["id"]]
    assert entry_wait_code["fields"]["outcome"]["value"] == "pass"
    assert entry_wait_code["fields"]["measurements"][0]["value"] == 0.91

    wait_shell = study.call(
        "wait_tasks",
        {
            "outcomes": [
                {
                    "handle": "t_wait_2",
                    "status": "completed",
                    "result": {"exit_code": 2, "stdout": ""},
                }
            ]
        },
    )
    obs_wait_shell = study.entry(
        "observation",
        {
            "from_calls": [wait_shell],
            "outcome": {"call": wait_shell, "field": "outcomes.0.result.exit_code"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_wait_shell["accepted"], obs_wait_shell
    assert study.entries()[obs_wait_shell["id"]]["fields"]["outcome"]["value"] == "fail"

    # Saved result_path on a wait_tasks outcome resolves through the saved JSON file.
    saved_result = tmp_path / "task_result.json"
    saved_result.write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    wait_saved = study.call(
        "wait_tasks",
        {
            "outcomes": [
                {"handle": "t_wait_3", "status": "completed", "result_path": str(saved_result)}
            ]
        },
    )
    obs_saved = study.entry(
        "observation",
        {
            "from_calls": [wait_saved],
            "outcome": {"call": wait_saved, "field": "outcomes.0.result.exit_code"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_saved["accepted"], obs_saved
    assert study.entries()[obs_saved["id"]]["fields"]["outcome"]["value"] == "pass"

    # 2. Citing a settled background launch receipt backed by app.state.task_history.
    history = study.app.state.task_history
    now_iso = datetime.now(timezone.utc).isoformat()
    handle = "t_bg_settled_1"
    result_ref = history.write_content(
        study.sid,
        {
            "status": "completed",
            "value": {"ok": True, "err": 0.003},
            "value_repr": "{'ok': True, 'err': 0.003}",
        },
    )
    history.record_snapshot(
        TaskSnapshot(
            handle=handle,
            kind="Code",
            owner=TaskOwner(human_id="local", session_id=study.sid, assignment_id="assign_bg_1"),
            label="bg verification",
            invocation_id="inv_bg_settled_1",
            tool="run_code_task",
            created_at=now_iso,
            updated_at=now_iso,
            status="completed",
            settlement="confirmed",
            terminal_at=now_iso,
            result=result_ref,
        ),
        observation_id="obs_bg_settled_1",
    )
    launch_call = study.call("run_python", {"accepted": True, "handle": handle})
    obs_launch = study.entry(
        "observation",
        {
            "from_calls": [launch_call],
            "measurements": [
                {"metric": "bg_err", "source": {"call": launch_call, "field": "value.err"}}
            ],
            "outcome": {"call": launch_call, "field": "value.ok"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_launch["accepted"], obs_launch
    entry_launch = study.entries()[obs_launch["id"]]
    assert entry_launch["fields"]["outcome"]["value"] == "pass"
    assert entry_launch["fields"]["measurements"][0]["value"] == 0.003

    # A still-running background launch receipt produces a clear pending-task error.
    pending_handle = "t_bg_pending_1"
    history.record_snapshot(
        TaskSnapshot(
            handle=pending_handle,
            kind="Code",
            owner=TaskOwner(human_id="local", session_id=study.sid, assignment_id="assign_bg_2"),
            label="bg still running",
            invocation_id="inv_bg_pending_1",
            tool="run_code_task",
            created_at=now_iso,
            updated_at=now_iso,
            status="running",
            activity="executing",
        ),
        observation_id="obs_bg_pending_1",
    )
    pending_call = study.call("run_python", {"accepted": True, "handle": pending_handle})
    obs_pending = study.entry(
        "observation",
        {
            "from_calls": [pending_call],
            "outcome": {"call": pending_call, "field": "value.ok"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_pending["accepted"] is False
    assert obs_pending["reason"] == "call_still_running"
    assert "is still running; its result is not in yet" in obs_pending["error"]

    # 3. Real TaskAwareClient envelopes (foreground shell_bash, bare {"handle": ...}
    # backgrounded task settled in TaskHistory via ClientGetTaskResult, and still-running
    # bare {"handle": ...} receipt).
    fg_min_shell = study.call(
        "shell_bash",
        {
            "handle": "task_fg_min_1",
            "pending": False,
            "result": {
                "result": {
                    "structuredContent": {
                        "cwd": "/work",
                        "exit_code": 0,
                        "stdout": json.dumps({"ok": True, "count": 9}),
                    }
                }
            },
        },
    )
    obs_fg_min = study.entry(
        "observation",
        {
            "from_calls": [fg_min_shell],
            "measurements": [
                {
                    "metric": "min_count",
                    "source": {"call": fg_min_shell, "field": "stdout.count"},
                }
            ],
            "outcome": {"call": fg_min_shell, "field": "exit_code"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_fg_min["accepted"], obs_fg_min
    assert study.entries()[obs_fg_min["id"]]["fields"]["outcome"]["value"] == "pass"
    assert study.entries()[obs_fg_min["id"]]["fields"]["measurements"][0]["value"] == 9

    bg_shell_handle = "task_bg_shell_settled_1"
    bg_shell_call = study.call("shell_bash", {"handle": bg_shell_handle})
    bg_shell_ref = history.write_content(
        study.sid,
        {
            "resultType": "complete",
            "taskId": "mcp_bg_shell_1",
            "status": "completed",
            "createdAt": now_iso,
            "lastUpdatedAt": now_iso,
            "ttlMs": 60000,
            "result": {
                "content": [{"type": "text", "text": "exit 0"}],
                "structuredContent": {
                    "cwd": "/work",
                    "exit_code": 0,
                    "stdout": json.dumps({"verified": True}),
                },
                "isError": False,
            },
        },
    )
    history.record_snapshot(
        TaskSnapshot(
            handle=bg_shell_handle,
            kind="Shell",
            owner=TaskOwner(human_id="local", session_id=study.sid, assignment_id="assign_bg_3"),
            label="bg shell settled",
            invocation_id=bg_shell_call,
            tool="bash",
            created_at=now_iso,
            updated_at=now_iso,
            backend=BackendReference(
                owner="native",
                server="clio-shell",
                task_id="mcp_bg_shell_1",
            ),
            status="completed",
            settlement="confirmed",
            terminal_at=now_iso,
            result=bg_shell_ref,
        ),
        observation_id="obs_bg_shell_settled_1",
    )
    obs_bg_shell = study.entry(
        "observation",
        {
            "from_calls": [bg_shell_call],
            "measurements": [
                {
                    "metric": "bg_verified",
                    "source": {"call": bg_shell_call, "field": "stdout.verified"},
                }
            ],
            "outcome": {"call": bg_shell_call, "field": "exit_code"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_bg_shell["accepted"], obs_bg_shell
    assert study.entries()[obs_bg_shell["id"]]["fields"]["outcome"]["value"] == "pass"
    assert study.entries()[obs_bg_shell["id"]]["fields"]["measurements"][0]["value"] is True

    bg_running_handle = "task_bg_shell_running_1"
    bg_running_call = study.call("shell_bash", {"handle": bg_running_handle})
    history.record_snapshot(
        TaskSnapshot(
            handle=bg_running_handle,
            kind="Shell",
            owner=TaskOwner(human_id="local", session_id=study.sid, assignment_id="assign_bg_4"),
            label="bg shell running",
            invocation_id=bg_running_call,
            tool="bash",
            created_at=now_iso,
            updated_at=now_iso,
            backend=BackendReference(
                owner="native",
                server="clio-shell",
                task_id="mcp_bg_shell_2",
            ),
            status="running",
            activity="executing",
        ),
        observation_id="obs_bg_shell_running_1",
    )
    obs_bg_running = study.entry(
        "observation",
        {
            "from_calls": [bg_running_call],
            "outcome": {"call": bg_running_call, "field": "exit_code"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_bg_running["accepted"] is False
    assert obs_bg_running["reason"] == "call_still_running"
    assert (
        f"call:{study.sid}/{bg_running_call} is still running; its result is not in yet"
        in obs_bg_running["error"]
    )

    def _native_envelope(
        handle_id: str, structured_payload: dict[str, object]
    ) -> dict[str, object]:
        return {
            "handle": handle_id,
            "status": "completed",
            "pending": False,
            "result": {
                "task_id": f"mcp_{handle_id}",
                "status": "completed",
                "result": {
                    "content": [{"type": "text", "text": json.dumps(structured_payload)}],
                    "structuredContent": structured_payload,
                    "isError": False,
                },
            },
        }

    fg_shell_env = study.call(
        "shell_bash",
        _native_envelope(
            "task_fg_shell_1",
            {
                "command": "python verify.py",
                "exit_code": 0,
                "stdout": json.dumps({"no_match": True, "by_entry": [{"matching": 4}]}),
                "stderr": "",
            },
        ),
    )
    obs_fg_shell = study.entry(
        "observation",
        {
            "from_calls": [fg_shell_env],
            "measurements": [
                {
                    "metric": "matched_rows",
                    "source": {"call": fg_shell_env, "field": "stdout.by_entry.0.matching"},
                }
            ],
            "outcome": {"call": fg_shell_env, "field": "stdout.no_match"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_fg_shell["accepted"], obs_fg_shell
    assert study.entries()[obs_fg_shell["id"]]["fields"]["outcome"]["value"] == "pass"
    assert study.entries()[obs_fg_shell["id"]]["fields"]["measurements"][0]["value"] == 4

    wait_env = study.call(
        "wait_tasks",
        {
            "outcomes": [
                _native_envelope(
                    "task_bg_py_env",
                    {
                        "status": "completed",
                        "value": {"ok": False},
                        "value_repr": "{'ok': False}",
                    },
                )
            ]
        },
    )
    obs_wait_env = study.entry(
        "observation",
        {
            "from_calls": [wait_env],
            "outcome": {"call": wait_env, "field": "outcomes.0.result.value.ok"},
        },
        {"experiment": ids["experiment"], "check": check},
    )
    assert obs_wait_env["accepted"], obs_wait_env
    assert study.entries()[obs_wait_env["id"]]["fields"]["outcome"]["value"] == "fail"


def test_finish_state_unifies_unsettled_and_narrows_work_after_last_entry(
    study: Study,
) -> None:
    """Open conflicts and checks never trap undecided_after_conclusion; experiment status
    comes from run and verdict facts rather than stored flags; views, screenshots, and
    dashboards never trigger work_after_last_entry while real runs still do."""
    from clio_agent.gact.science_log.finish_state import (
        empirical_calls_since,
        unconcluded_study_message,
        undecided_after_conclusion,
    )

    q = study.entry("question", {"statement": "Does drag stay under 12 N?"})["id"]
    h = study.entry(
        "hypothesis",
        {"claim": "Yes", "refuting_prediction": "Drag > 12 N"},
        {"question": q},
    )["id"]
    h2 = study.entry(
        "hypothesis",
        {"claim": "Alternative model", "refuting_prediction": "Drag < 10 N"},
        {"question": q},
    )["id"]
    exp = study.entry("experiment", {"method": "Measure drag"}, {"hypothesis": h})["id"]
    assert study.entries()[exp]["status"] == "planned"
    chk = _check(study, q, role="objective")["id"]
    unconcluded_before = unconcluded_study_message(list(study.entries().values()), study.sid)
    assert chk in unconcluded_before
    assert "no outcome" in unconcluded_before
    assert exp not in unconcluded_before
    h3 = study.entry(
        "hypothesis",
        {"claim": "Ruled-out regime", "refuting_prediction": "Drag < 11 N"},
        {"question": q},
    )["id"]
    exp3 = study.entry("experiment", {"method": "Measure ruled-out regime"}, {"hypothesis": h3})[
        "id"
    ]
    assert study.tool("set_status", h3, "refuted", "9.4 N < 11 N")["accepted"]
    # Explicit abandoned act remains valid on an experiment; stored running/done flags are refused.
    assert study.tool("set_status", exp3, "abandoned", "hypothesis refuted")["accepted"]
    assert study.entries()[exp3]["status"] == "abandoned"
    rejected_done = study.tool("set_status", exp, "done", "manual flag")
    assert rejected_done["accepted"] is False
    assert rejected_done["reason"] == "status_invalid"

    run = study.call("run_python", {"status": "completed", "value": {"ok": True, "drag": 9.4}})
    assert study.tool("link", exp, "ran", f"call:{study.sid}/{run}")["accepted"]
    obs = study.entry(
        "observation",
        {
            "from_calls": [run],
            "measurements": [{"metric": "drag", "source": {"call": run, "field": "value.drag"}}],
            "outcome": {"call": run, "field": "value.ok"},
        },
        {"experiment": exp, "check": chk},
    )["id"]
    # Runs have ended, hypothesis verdict not yet recorded -> awaiting_verdict.
    assert study.entries()[exp]["status"] == "awaiting_verdict"
    ev = study.entry(
        "evidence",
        {"interpretation": "9.4 N drag supports the <= 12 N bound.", "strength": "strong"},
        {"observation": [obs], "supports": h},
    )["id"]
    conflict = study.entry(
        "conflict",
        {"description": "CFD vs wind-tunnel offset of 0.4 N remains unexplained"},
        {"between": [h, h2]},
    )
    assert conflict["accepted"], conflict

    concl = study.entry(
        "conclusion",
        {
            "claims": [{"text": "Drag is 9.4 N.", "cites": [ev, obs]}],
            "confidence": "high",
            "caveats": ["0.4 N offset noted."],
            "unvalidated": ["Full wind-tunnel cross-check not run"],
            "relation": "answers",
        },
        {"question": q},
    )
    assert concl["accepted"], concl
    # Question and hypotheses are undecided; experiment, open conflict and open check are NOT.
    effective = list(study.entries().values())
    undecided = undecided_after_conclusion(effective, study.sid)
    undecided_types = {row["type"] for row in undecided}
    assert undecided_types == {"question", "hypothesis"}
    assert "experiment" not in undecided_types
    assert "conflict" not in undecided_types
    assert "check" not in undecided_types

    # The conclusion's claim cites the experiment's observation: that is its verdict.
    assert study.entries()[exp]["status"] == "done"
    assert study.tool("set_status", h, "supported", "9.4 N <= 12 N")["accepted"]
    assert study.entries()[exp]["status"] == "done"
    assert study.tool("set_status", h2, "refuted", "9.4 N < 10 N")["accepted"]
    assert study.tool("set_status", q, "answered", "settled")["accepted"]
    assert undecided_after_conclusion(list(study.entries().values()), study.sid) == []
    assert unconcluded_study_message(list(study.entries().values()), study.sid) == ""

    # Post-entry presentation/browser/screenshot calls (with real Part.id != Part.call_id) do NOT count.
    since = "2026-12-19T12:00:00+00:00"
    post_messages = [
        Message(
            id="msg_post_1",
            session_id=study.sid,
            role="assistant",
            created_at="2026-12-19T12:01:00+00:00",
            updated_at="2026-12-19T12:01:05+00:00",
            parts=[
                Part(
                    id="prt_1",
                    type="tool_call",
                    call_id="c_dash",
                    tool_name="publish_dashboard_report",
                    input={"title": "Drag"},
                    metadata={"started_at": "2026-12-19T12:01:01+00:00"},
                ),
                Part(
                    id="prt_2",
                    type="tool_call",
                    call_id="c_py_shot",
                    tool_name="run_python",
                    input={"code": "p = browser.open('http://127.0.0.1:18802'); p.screenshot()"},
                    metadata={"started_at": "2026-12-19T12:01:02+00:00"},
                ),
                Part(
                    id="prt_3",
                    type="tool_call",
                    call_id="c_b_open",
                    tool_name="browser_open",
                    input={"url": "http://127.0.0.1:18802"},
                    metadata={
                        "started_at": "2026-12-19T12:01:02+00:00",
                        "parent_call_id": "c_py_shot",
                    },
                ),
                Part(
                    id="prt_4",
                    type="tool_call",
                    call_id="c_b_shot",
                    tool_name="browser_screenshot",
                    input={"page_id": "p1"},
                    metadata={
                        "started_at": "2026-12-19T12:01:03+00:00",
                        "parent_call_id": "c_py_shot",
                    },
                ),
            ],
        )
    ]
    assert empirical_calls_since(post_messages, since) == {}

    # A real pure-Python computation DOES count, unless its tool_result failed.
    post_messages[0].parts.append(
        Part(
            id="prt_5",
            type="tool_call",
            call_id="c_py_calc",
            tool_name="run_python",
            input={"code": "sum(range(100))"},
            metadata={"started_at": "2026-12-19T12:02:00+00:00"},
        )
    )
    assert dict(empirical_calls_since(post_messages, since, app=study.app)) == {"run_python": 1}

    # Read-only native tools (READ_ONLY_ATTR) and workspace MCP tools with readOnlyHint=True
    # do NOT count as empirical mutating calls, whereas workspace MCP tools without
    # readOnlyHint DO count.
    from types import SimpleNamespace

    bench_defs = {
        "bench_apparatus": {
            "name": "bench_apparatus",
            "annotations": {"readOnlyHint": True},
        },
        "bench_measure": {
            "name": "bench_measure",
            "annotations": {},
        },
    }
    ro_messages = [
        Message(
            id="msg_ro_1",
            session_id=study.sid,
            role="assistant",
            created_at="2026-12-19T12:05:00+00:00",
            updated_at="2026-12-19T12:05:05+00:00",
            parts=[
                Part(
                    id="prt_ro_1",
                    type="tool_call",
                    call_id="c_search",
                    tool_name="search_tools",
                    input={"query": "bench"},
                    metadata={"started_at": "2026-12-19T12:05:01+00:00"},
                ),
                Part(
                    id="prt_ro_2",
                    type="tool_call",
                    call_id="c_mem",
                    tool_name="memory_read",
                    input={"scope": "workspace"},
                    metadata={"started_at": "2026-12-19T12:05:02+00:00"},
                ),
                Part(
                    id="prt_ro_3",
                    type="tool_call",
                    call_id="c_app",
                    tool_name="bench_apparatus",
                    input={},
                    metadata={"started_at": "2026-12-19T12:05:03+00:00"},
                ),
            ],
        )
    ]
    prev_agent = getattr(study.app.state, "agent", None)
    study.app.state.agent = SimpleNamespace(
        tool_executor=SimpleNamespace(get_all_tool_definitions=lambda: bench_defs)
    )
    try:
        assert dict(empirical_calls_since(ro_messages, since, app=study.app)) == {}
        ro_messages[0].parts.append(
            Part(
                id="prt_ro_4",
                type="tool_call",
                call_id="c_meas",
                tool_name="bench_measure",
                input={"arm_length_m": 1.0},
                metadata={"started_at": "2026-12-19T12:05:04+00:00"},
            )
        )
        assert dict(empirical_calls_since(ro_messages, since, app=study.app)) == {
            "bench_measure": 1
        }
    finally:
        study.app.state.agent = prev_agent

    # Authoring a dashboard JSON file published via publish_dashboard_report does NOT count.
    dash_messages = [
        Message(
            id="msg_dash_1",
            session_id=study.sid,
            role="assistant",
            created_at="2026-12-19T12:06:00+00:00",
            updated_at="2026-12-19T12:06:05+00:00",
            parts=[
                Part(
                    id="prt_dw_1",
                    type="tool_call",
                    call_id="c_dw",
                    tool_name="fs_write_file",
                    input={"filepath": "dashboards/study_checks.json", "content": "{}"},
                    metadata={"started_at": "2026-12-19T12:06:01+00:00"},
                ),
                Part(
                    id="prt_dw_2",
                    type="tool_call",
                    call_id="c_dp",
                    tool_name="publish_dashboard_report",
                    input={"definition_path": "dashboards/study_checks.json"},
                    metadata={"started_at": "2026-12-19T12:06:02+00:00"},
                ),
            ],
        )
    ]
    assert dict(empirical_calls_since(dash_messages, since, app=study.app)) == {}

    # stop_decision watermarks work_after_last_entry so an interposed non-empirical turn
    # (held_before=False) never re-fires on an already-held call until new empirical work runs.
    from clio_agent.gact import context as gact_context
    from clio_agent.gact.science_log.finish_state import stop_decision

    late_ts = "2999-01-01T00:01:00+00:00"
    study.app.state.messages[study.sid].append(
        Message(
            id="msg_late_work",
            session_id=study.sid,
            role="assistant",
            created_at=late_ts,
            updated_at=late_ts,
            parts=[
                Part(
                    id="prt_late_work",
                    type="tool_call",
                    call_id="c_late_meas",
                    tool_name="bench_measure",
                    input={"arm_length_m": 1.2},
                    metadata={"started_at": late_ts},
                )
            ],
        )
    )
    tokens = [gact_context.set_app(study.app), gact_context.set_session_id(study.sid)]
    try:
        first_hold = stop_decision(study.sid, held_before=False)
        assert first_hold is not None and first_hold["state"] == "work_after_last_entry"
        # Even when held_before resets to False on an interposed plan_reminder/conversational turn,
        # the already-held call does not re-trigger work_after_last_entry.
        assert stop_decision(study.sid, held_before=False) is None
    finally:
        for token in reversed(tokens):
            gact_context.reset(token)


def test_study_report_compiles_checks_normalizes_citations_and_versions(
    study: Study,
) -> None:
    """SL10: compile_study_report fills ## Checks from study://<study>/checks, normalizes
    science-entry:// citations (no raw e_... in visible prose), versions v1 -> v2, and
    tracks out_of_date / newer_entries when later log entries land."""
    from clio_agent.gact.routes.science_log import science_log_view
    from clio_agent.gact.science_log.report import (
        CHECKS_PLACEHOLDER,
        parse_report_header,
        report_status,
        save_study_report,
    )

    q1 = study.entry("question", {"statement": "Can the wing lift 120 N?"})["id"]
    old_target = _check(study, q1, role="objective", statement="Old mass target under 2.5 kg")["id"]
    q2 = study.entry(
        "question",
        {"statement": "Can the wing lift 120 N under 2.1 kg?"},
        {"reframes": q1},
    )["id"]

    target_pass = _check(study, q2, role="objective", statement="Cruise lift at least 120 N")["id"]
    target_waived = _check(study, q2, role="objective", statement="Wind-tunnel smoke test")["id"]
    ev_conv = _check(
        study,
        q2,
        role="evidence",
        kind="convergence",
        statement="Grid convergence within 1%",
    )["id"]

    idea = study.entry(
        "hypothesis",
        {"claim": "Eppler 423 wing meets lift", "refuting_prediction": "Lift < 120 N"},
        {"question": q2},
    )["id"]
    exp = study.entry("experiment", {"method": "VLM lift + grid study"}, {"hypothesis": idea})["id"]

    c_pass = study.call("run_python", {"ok": True, "lift_n": 124.0})
    obs_pass = study.entry(
        "observation",
        {
            "from_calls": [c_pass],
            "result": "124 N lift",
            "outcome": {"call": c_pass, "field": "ok"},
        },
        {"experiment": exp, "check": target_pass},
    )["id"]
    reframe = study.entry(
        "reframe",
        {"rationale": "Payload tightened the mass limit"},
        {"old_question": q1, "new_question": q2, "evidence": obs_pass},
    )
    assert reframe["accepted"], reframe
    c_fail = study.call("run_python", {"ok": False})
    obs_fail = study.entry(
        "observation",
        {
            "from_calls": [c_fail],
            "result": "Coarse mesh diverged by 3.2%",
            "outcome": {"call": c_fail, "field": "ok"},
        },
        {"experiment": exp, "check": ev_conv},
    )["id"]
    study.log.set_status(
        study.sid, target_waived, "waived", "tunnel booked next month", "w_rep", decision=PERSON
    )
    concl = study.entry(
        "conclusion",
        {
            "answer": "Eppler 423 clears 120 N lift; wind-tunnel test was waived.",
            "claims": [{"text": "Lift reached 124 N.", "cites": [obs_pass]}],
            "confidence": "medium",
            "relation": "answers",
            "unvalidated": ["Full-scale aeroelastic flutter test"],
        },
        {"question": q2},
    )
    assert concl["accepted"], concl
    # Add a pending evidence check before compiling v1 so ## Checks exercises the "No result" row
    # without tripping the conclusion gate's unresolved-check refusal.
    ev_pending = _check(
        study,
        q2,
        role="evidence",
        kind="known_case",
        statement="NACA 2412 benchmark match",
    )["id"]

    draft = (
        "# Wing lift study\n\n"
        f"See [{obs_pass}](science-entry:{obs_pass}) and bare {idea} for details.\n\n"
        "## Checks\n\n"
        "| Check | Result |\n| --- | --- |\n| Agent tried to fake this | Passed |\n\n"
        f"{CHECKS_PLACEHOLDER}\n"
    )
    status_v1 = save_study_report(study.app, study.sid, q1, draft)
    assert status_v1["exists"] is True
    assert status_v1["version"] == 1
    assert status_v1["artifact_id"]
    assert status_v1["out_of_date"] is False
    assert status_v1["newer_entries"] == 0

    ws = study.app.state.workspaces.get(study.app.state.sessions.get(study.sid).workspace_id)
    report_path = Path(ws.root_path) / status_v1["path"]
    text_v1 = report_path.read_text(encoding="utf-8")
    header = parse_report_header(text_v1)
    assert header is not None
    assert header["study"] == q1
    assert header["version"] == 1
    assert "Agent tried to fake this" not in text_v1
    assert "*Filled in from the log. The agent did not write this table.*" in text_v1
    assert "| Cruise lift at least 120 N | Target | 1 | Met |" in text_v1
    assert "| Old mass target under 2.5 kg | Target, replaced | 0 | No result |" in text_v1
    assert (
        "| Wind-tunnel smoke test | Target | 0 | Waived (by person: tunnel booked next month) |"
        in text_v1
    )
    assert (
        "| Grid convergence within 1% | Evidence (Convergence) | 1 | "
        "Failed — Coarse mesh diverged by 3.2% |" in text_v1
    )
    assert "| NACA 2412 benchmark match | Evidence (Known case) | 0 | No result |" in text_v1
    assert "## Not checked" in text_v1
    assert "- Full-scale aeroelastic flutter test" in text_v1
    assert f"[Result 1](science-entry://{q1}/{obs_pass})" in text_v1
    assert "bare Idea 1" in text_v1
    # No raw entry id leaked outside URLs / header comment.
    body_without_header = text_v1.split("\n\n", 1)[1]
    assert f"[{obs_pass}]" not in body_without_header
    assert f"bare {idea}" not in body_without_header
    assert obs_fail != obs_pass

    # Adding a newer entry marks the report out_of_date with newer_entries == 1.
    view_fresh = science_log_view(study.app, study.sid)
    assert view_fresh["report"]["out_of_date"] is False
    assert view_fresh["report"]["version"] == 1

    study.entry("experiment", {"method": "Follow-up sweep"}, {"hypothesis": idea})
    stale = report_status(study.app, study.sid, q1)
    assert stale["out_of_date"] is True
    assert stale["newer_entries"] == 1

    # Writing again advances the version to 2 and clears out_of_date.
    status_v2 = save_study_report(study.app, study.sid, q1, draft)
    assert status_v2["version"] == 2
    assert status_v2["out_of_date"] is False
    assert status_v2["newer_entries"] == 0
    assert ev_pending != ev_conv
    assert old_target != target_pass


def test_report_writer_acl_and_session_tool_posture(study: Study) -> None:
    """SL10: study_report_side allows read-only tools + write_study_report and denies all
    other writes, shell/python execution, and science-log mutation tools."""
    from clio_agent.gact.agents.session_tool_posture import restrict_tools_to_session_posture
    from clio_agent.gact.agents.tool_instrumentation import native_tool
    from clio_agent.gact.runtime.grant_resolver import resolve
    from clio_agent.gact.runtime.plan_acl import REPORT_WRITER_POLICY_MODE
    from clio_agent.gact.science_log.report import (
        WRITE_STUDY_REPORT_TOOL_NAME,
        build_write_study_report_tool,
    )
    from clio_agent.gact.science_log.tools import (
        build_log_entry_tool,
        build_query_log_tool,
        build_set_status_tool,
    )
    from clio_agent.gact.side_sessions import (
        REPORT_WRITER_SIDE_PROFILE,
        SIDE_SESSION_METADATA_KEY,
        is_report_writer_side_session,
        policy_mode,
    )

    parent = study.app.state.sessions.get(study.sid)
    assert parent is not None
    side = study.app.state.sessions.create(
        workspace_id=parent.workspace_id,
        title="Study report: test",
        parent_session_id=parent.id,
        metadata={
            SIDE_SESSION_METADATA_KEY: {
                "parent_session_id": parent.id,
                "read_only": False,
                "posture": "study_report",
                "study": "e_study",
                "ephemeral": True,
            }
        },
        approval_profile=REPORT_WRITER_SIDE_PROFILE,
    )
    assert is_report_writer_side_session(side) is True
    assert policy_mode(side) == REPORT_WRITER_POLICY_MODE

    # ACL resolution: write_study_report allowed; every other effectful tool denied.
    allow_report = resolve(
        "tool",
        WRITE_STUDY_REPORT_TOOL_NAME,
        policies=[],
        mode=REPORT_WRITER_POLICY_MODE,
    )
    assert allow_report == "allow"
    for blocked in ("fs_write", "run_python", "shell_bash", "log_entry", "set_status"):
        decision = resolve("tool", blocked, policies=[], mode=REPORT_WRITER_POLICY_MODE)
        assert decision == "deny", f"{blocked} should be denied in {REPORT_WRITER_POLICY_MODE}"

    # Tool posture: report side session sees query_log + write_study_report, never log_entry/set_status/fs_write.
    def _dummy_write() -> str:
        return "nope"

    fs_write_tool = native_tool(
        _dummy_write,
        presentation="fields:path",
        name="fs_write",
        domain="workspace",
        desc="write file",
        args={},
    )
    candidate_tools = [
        build_query_log_tool(),
        build_log_entry_tool(),
        build_set_status_tool(),
        build_write_study_report_tool(),
        fs_write_tool,
    ]
    tokens = [context.set_app(study.app), context.set_session_id(side.id)]
    try:
        kept_side = restrict_tools_to_session_posture(candidate_tools)
    finally:
        for token in reversed(tokens):
            context.reset(token)
    side_names = {t.name for t in kept_side}
    assert "query_log" in side_names
    assert WRITE_STUDY_REPORT_TOOL_NAME in side_names
    assert "log_entry" not in side_names
    assert "set_status" not in side_names
    assert "fs_write" not in side_names

    # Ordinary parent session must NOT see write_study_report.
    tokens = [context.set_app(study.app), context.set_session_id(parent.id)]
    try:
        kept_parent = restrict_tools_to_session_posture(candidate_tools)
    finally:
        for token in reversed(tokens):
            context.reset(token)
    assert WRITE_STUDY_REPORT_TOOL_NAME not in {t.name for t in kept_parent}


def test_session_export_includes_science_log_section_in_sl1_words(study: Study) -> None:
    """CQ20: build_transcript attaches science_log and document_body renders #science-log
    with checks, waivers, and Not checked lines using SL1 plain words (no raw entry IDs)."""
    from clio_agent.gact.session_export import build_transcript
    from clio_agent.gact.session_export_document import document_body

    q = study.entry("question", {"statement": "Does the rotor clear 1500 rpm?"})["id"]
    target = _check(study, q, role="objective", statement="Rotor reaches 1500 rpm")["id"]
    waived = _check(study, q, role="objective", statement="Thermal soak at 80 C")["id"]
    ev_chk = _check(
        study,
        q,
        role="evidence",
        kind="invariant",
        statement="Energy balance closes within 1%",
    )["id"]
    idea = study.entry(
        "hypothesis",
        {"claim": "Stiffened shaft clears 1500 rpm", "refuting_prediction": "Vibrates below 1500"},
        {"question": q},
    )["id"]
    exp = study.entry("experiment", {"method": "Spin-up test"}, {"hypothesis": idea})["id"]
    c1 = study.call("run_python", {"ok": True})
    obs1 = study.entry(
        "observation",
        {"from_calls": [c1], "result": "Reached 1540 rpm", "outcome": {"call": c1, "field": "ok"}},
        {"experiment": exp, "check": target},
    )["id"]
    c2 = study.call("run_python", {"ok": True})
    study.entry(
        "observation",
        {"from_calls": [c2], "result": "Residual 0.3%", "outcome": {"call": c2, "field": "ok"}},
        {"experiment": exp, "check": ev_chk},
    )
    study.log.set_status(study.sid, waived, "waived", "oven unavailable", "w_exp", decision=PERSON)
    concl = study.entry(
        "conclusion",
        {
            "answer": "Stiffened shaft clears 1500 rpm; thermal soak was waived.",
            "claims": [{"text": "Spin-up reached 1540 rpm.", "cites": [obs1]}],
            "confidence": "high",
            "relation": "answers",
            "unvalidated": ["High-temperature creep over 100 hours"],
        },
        {"question": q},
    )
    assert concl["accepted"], concl

    transcript = build_transcript(study.app, study.sid)
    assert transcript["science_log"]["in_study"] is True
    assert transcript["science_log"]["study"] == q

    manifest = {"mode": "transcript", "files": [], "artifacts": [], "tool_output_files": []}
    html_out = document_body(transcript, manifest)
    assert '<a href="#science-log">Science log</a>' in html_out
    assert '<section id="science-log" class="export-section">' in html_out
    assert "Does the rotor clear 1500 rpm?" in html_out
    assert "Stiffened shaft clears 1500 rpm; thermal soak was waived." in html_out
    assert "Rotor reaches 1500 rpm" in html_out
    assert "Waived (by person: oven unavailable)" in html_out
    assert "Evidence (Invariant)" in html_out
    assert "Not checked" in html_out
    assert "High-temperature creep over 100 hours" in html_out
    assert "Idea 1" in html_out
    assert "Result 1" in html_out
    # Raw entry IDs must not appear in visible Science log section HTML.
    science_section = html_out.split('<section id="science-log"', 1)[1].split("</section>", 1)[0]
    for eid in (q, target, waived, ev_chk, idea, exp, obs1):
        assert eid not in science_section


def test_experiment_status_comes_only_from_runs_linked_to_it(
    study: Study, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An experiment's runs are the calls its ``ran`` links name. Their tasks and relay
    operations make it running, awaiting_verdict and done; any other call, whatever its
    tool, and any call an observation only cites, leaves it planned."""
    from clio_agent.arc.task_types import TaskKind, TaskOwner, TaskSnapshot, TaskStatus
    from clio_agent.gact.routes import _compute_operations
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

    relay = tmp_path / "relay"
    operations = relay / "state" / "operations"
    operations.mkdir(parents=True)
    monkeypatch.setattr(_compute_operations, "sites_file", lambda: relay / "config" / "sites.yaml")
    monkeypatch.setattr(_compute_operations, "_relay_record", lambda app: None)

    def operation(op_id: str, state: str, jobs: list[dict[str, Any]]) -> None:
        doc = {"operation_id": op_id, "kind": "run", "site": "ares", "state": state, "jobs": jobs}
        (operations / f"{op_id}.json").write_text(json.dumps(doc), encoding="utf-8")

    history = study.app.state.task_history
    owner = TaskOwner(human_id="local", session_id=study.sid, assignment_id="assign_exp_status")
    clock = [datetime.now(timezone.utc)]
    created: dict[str, str] = {}

    def task(
        handle: str,
        call: str,
        tool: str,
        status: TaskStatus,
        kind: TaskKind = "Shell",
        card: Any = None,
    ) -> None:
        clock[0] += timedelta(seconds=10)
        now = clock[0].isoformat()
        ended = status in {"completed", "failed"}
        history.record_snapshot(
            TaskSnapshot(
                handle=handle,
                kind=kind,
                owner=owner,
                label=tool,
                description=tool,
                description_missing=False,
                invocation_id=call,
                tool=tool,
                # A handle's creation time is part of its identity; only its state moves.
                created_at=created.setdefault(handle, now),
                updated_at=now,
                status=status,
                raw_status=status,
                terminal_at=now if ended else None,
                settlement="confirmed" if ended else "unknown",
                metadata={RELAY_JOB_META: card} if card else None,
            ),
            observation_id=f"obs_{handle}_{status}",
        )

    def ran(experiment: str, call: str) -> dict[str, Any]:
        return study.tool("link", experiment, "ran", f"call:{study.sid}/{call}")

    q = study.entry("question", {"statement": "Does porosity stay below 0.5%?"})["id"]
    hyps = [
        study.entry(
            "hypothesis",
            {"claim": f"Claim {n}", "refuting_prediction": f"Not {n}"},
            {"question": q},
        )["id"]
        for n in range(4)
    ]
    exp, exp2, exp3, exp4 = (
        study.entry("experiment", {"method": f"Method {n}"}, {"hypothesis": hyps[n]})["id"]
        for n in range(4)
    )
    assert study.entries()[exp]["status"] == "planned"

    # Calls nobody linked to the experiment, finished or still running, are not its runs.
    study.call("fs_write_file", {"status": "written"})
    study.call("bash", {"entries": ["pilot.py"]}, args={"command": "ls"})
    startup = study.call("run_python", {"status": "completed", "value": {"slices": 934}})
    loose = study.call("shell_bash", {"handle": "task_loose"}, args={"command": "sleep 600"})
    task("task_loose", loose, "shell_bash", "running")
    # An observation cites what it read; citing a startup read does not make it a run.
    cited = study.entry(
        "observation", {"from_calls": [startup], "result": "934 slices load"}, {"experiment": exp4}
    )
    assert cited["accepted"], cited
    assert {study.entries()[e]["status"] for e in (exp, exp2, exp3, exp4)} == {"planned"}

    # Only an experiment has runs, and only a recorded call can be one.
    refused = ran(hyps[0], loose)
    assert (refused["accepted"], refused["reason"]) == (False, "run_link_needs_experiment")
    missing = ran(exp, "call_absent")
    assert (missing["accepted"], missing["reason"]) == (False, "lineage_call_unknown")

    # A linked background run: running while its task runs, then awaiting the verdict.
    bg_handle = "task_exp_pilot_1"
    bg_call = study.call("shell_bash", {"handle": bg_handle}, args={"command": "python pilot.py"})
    task(bg_handle, bg_call, "shell_bash", "running")
    assert ran(exp, bg_call)["accepted"]
    linked = study.entries()[exp]
    assert [run["call"] for run in linked["runs"]] == [f"call:{study.sid}/{bg_call}"]
    assert all(link["relation"] != "ran" for link in linked["links"])
    assert linked["status"] == "running"
    task(bg_handle, bg_call, "shell_bash", "completed")
    assert study.entries()[exp]["status"] == "awaiting_verdict"

    obs = study.entry(
        "observation",
        {"from_calls": [bg_call], "result": "porosity 0.18%"},
        {"experiment": exp},
    )
    assert obs["accepted"], obs
    assert study.entries()[exp]["status"] == "awaiting_verdict"

    # Status reads never rehydrate a cold message ledger.
    class _ColdLedgerProxy:
        def __init__(self, inner: dict[str, Any]) -> None:
            self._inner = inner

        def peek_resident(self, _sid: str) -> None:
            return None

        def get(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("science-log status must not cold-rehydrate message ledgers")

    orig_messages = study.app.state.messages
    study.app.state.messages = _ColdLedgerProxy(orig_messages)
    try:
        assert study.entries()[exp]["status"] == "awaiting_verdict"
    finally:
        study.app.state.messages = orig_messages

    assert study.tool("set_status", hyps[0], "supported", "0.18% < 0.5%")["accepted"]
    assert study.entries()[exp]["status"] == "done"

    # A linked relay run follows its job: its operation outranks the task that submitted it.
    relay_handle, op_id = "task_relay_33717", "op_ares_33717"
    relay_call = study.call(
        "relay_run", {"handle": relay_handle, "accepted": True, "status": "running"}
    )
    card = {"operation_id": op_id, "site": "ares"}
    task(relay_handle, relay_call, "relay_run", "running", kind="MCP", card=card)
    operation(op_id, "running", [{"job_id": "33717", "state": "running"}])
    assert ran(exp2, relay_call)["accepted"]
    assert study.entries()[exp2]["status"] == "running"
    task(relay_handle, relay_call, "relay_run", "completed", kind="MCP", card=card)
    assert study.entries()[exp2]["status"] == "running"
    operation(op_id, "completed", [{"job_id": "33717", "state": "completed"}])
    assert study.entries()[exp2]["status"] == "awaiting_verdict"

    # A relay run that settled without a job is no run: relay's card says so, or its
    # operation document ended with no job the scheduler got.
    unsent = study.call("relay_run", {"handle": "task_relay_unsent", "status": "completed"})
    task(
        "task_relay_unsent",
        unsent,
        "relay_run",
        "completed",
        kind="MCP",
        card={"operation_id": "op_unsent", "outcome": "not_submitted"},
    )
    refused_op = study.call("relay_run", {"handle": "task_relay_refused", "status": "failed"})
    operation("op_refused", "failed", [])
    task(
        "task_relay_refused",
        refused_op,
        "relay_run",
        "failed",
        kind="MCP",
        card={"operation_id": "op_refused"},
    )
    assert ran(exp3, unsent)["accepted"] and ran(exp3, refused_op)["accepted"]
    assert study.entries()[exp3]["status"] == "planned"

    # A local study's linked run_python is a run like any other.
    local = study.call("run_python", {"status": "completed", "value": {"porosity_pct": 0.2}})
    assert ran(exp4, local)["accepted"]
    assert study.entries()[exp4]["status"] == "awaiting_verdict"


def test_closeout_surfaces_planned_helper_methods_and_report_excludes_stale_work(
    study: Study,
) -> None:
    """Concluding a study surfaces helper sub-agent methods left planned (including when
    their linked runs were superseded), holds stop_decision until settled, and flags any
    unclosed pre-conclusion method in compiled reports."""
    from clio_agent.gact.science_log.finish_state import stop_decision, undecided_after_conclusion
    from clio_agent.gact.science_log.report import CHECKS_PLACEHOLDER, save_study_report
    from clio_agent.gact.task_index_records import session_row

    q = study.entry("question", {"statement": "Does thermal drift bias the reading?"})["id"]
    h = study.entry(
        "hypothesis",
        {"claim": "Drift shifts readings upward", "refuting_prediction": "Slope <= 0"},
        {"question": q},
    )["id"]
    chk = _check(study, q, role="evidence", kind="repeat", statement="Drift check recorded")["id"]

    # Helper sub-agent records a retrospective method and observation under the parent's study.
    helper = study.app.state.sessions.create(
        workspace_id="ws_default",
        title="Helper sweep",
        parent_session_id=study.sid,
        metadata={"subagent_name": "calibration"},
    )
    study.log.history.index.put_lookup(session_row(helper.id, study.sid, ""))
    helper_call = study.call(
        "run_python",
        {"ok": False, "slope": -0.4},
        sid=helper.id,
        started_at=(datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
    )
    helper_exp = study.entry(
        "experiment",
        {"method": "Initial sign-inverted sweep"},
        {"hypothesis": h},
        sid=helper.id,
    )["id"]
    helper_obs = study.entry(
        "observation",
        {"from_calls": [helper_call], "result": "Inverted sign -0.4"},
        {"experiment": helper_exp},
        sid=helper.id,
    )["id"]

    # Parent supersedes the helper's observation, runs its own corrected method, and concludes.
    assert study.tool("set_status", helper_obs, "superseded", "Sign convention was reversed")[
        "accepted"
    ]
    assert study.entries()[helper_exp]["status"] == "planned"

    main_exp = study.entry("experiment", {"method": "Corrected drift sweep"}, {"hypothesis": h})[
        "id"
    ]
    main_call = study.call("run_python", {"ok": True, "slope": 0.42})
    assert study.tool("link", main_exp, "ran", f"call:{study.sid}/{main_call}")["accepted"]
    main_obs = study.entry(
        "observation",
        {
            "from_calls": [main_call],
            "result": "Corrected slope +0.42",
            "outcome": {"call": main_call, "field": "ok"},
        },
        {"experiment": main_exp, "check": chk},
    )["id"]

    concl = study.entry(
        "conclusion",
        {
            "answer": "Thermal drift shifts readings upward (+0.42).",
            "claims": [{"text": "Corrected slope is +0.42.", "cites": [main_obs]}],
            "confidence": "high",
            "relation": "answers",
        },
        {"question": q},
    )
    assert concl["accepted"], concl
    unsettled_ids = {row["id"] for row in concl.get("unsettled") or ()}
    assert {q, h, helper_exp} <= unsettled_ids
    assert main_exp not in unsettled_ids
    assert "Method 1" in concl["not_closed"]
    assert "helper 'calibration'" in concl["not_closed"]
    assert "superseded" in concl["not_closed"]

    # Settling only the question and hypothesis still reports the open helper method.
    assert study.tool("set_status", h, "supported", "Positive drift confirmed")["accepted"]
    q_res = study.tool("set_status", q, "answered", "Answered by corrected sweep")
    assert q_res["accepted"]
    assert [row["id"] for row in q_res.get("unsettled") or ()] == [helper_exp]
    assert "Method 1" in q_res["not_closed"]

    # Stop hook holds the turn once while the helper method remains planned; the next stop
    # with the same undecided set ends the turn instead of re-driving it.
    tokens = [context.set_app(study.app), context.set_session_id(study.sid)]
    try:
        hold = stop_decision(study.sid, held_before=False)
        assert hold is not None and hold["state"] == "undecided_after_conclusion"
        assert "Method 1" in hold["reason"]
        assert stop_decision(study.sid, held_before=True) is None
    finally:
        for token in reversed(tokens):
            context.reset(token)

    # A report compiled before closeout deterministically flags the unclosed method under Not checked.
    ws = study.app.state.workspaces.get(study.app.state.sessions.get(study.sid).workspace_id)
    draft = f"# Thermal drift study\n\nAnswer recorded.\n\n{CHECKS_PLACEHOLDER}\n"
    st_open = save_study_report(study.app, study.sid, q, draft)
    text_open = (Path(ws.root_path) / st_open["path"]).read_text(encoding="utf-8")
    assert "Unclosed method at report time: Method 1" in text_open

    # Deferring the helper method (the person keeps it for later) settles it: it clears
    # undecided_after_conclusion and the report flag, and the method stays deferred.
    close_res = study.tool("set_status", helper_exp, "deferred", "Kept for a later session")
    assert close_res["accepted"]
    assert "unsettled" not in close_res
    assert study.entries()[helper_exp]["status"] == "deferred"
    assert (
        undecided_after_conclusion(list(study.entries().values()), study.sid, app=study.app) == []
    )
    assert study.entries()[concl["id"]]["derived"]["open_items"] == []

    st_closed = save_study_report(study.app, study.sid, q, draft)
    text_closed = (Path(ws.root_path) / st_closed["path"]).read_text(encoding="utf-8")
    assert "Unclosed method at report time" not in text_closed
