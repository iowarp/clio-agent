"""Journey: declare a check, fail once (conclusion and close refused), pass, conclude and close.

Drives a real ``clio-agent serve`` over HTTP with the scripted model:
1. Open a study, activate a plan with one acceptance checklist item, and bind an
   ``objective`` check to ``plan_item: 1``.
2. Run 1 via ``run_python`` returns a failing verdict (``{"ok": False, "error": 0.18}``);
   log the observation, then try to close the plan and log a standing conclusion. Both are
   refused (``plan_checks_open`` and ``objective_unmet``), both stops are persisted, and
   the exported study and ``study://<study>/checks`` show ``fail``.
3. Run 2 via ``run_python`` returns a passing verdict (``{"ok": True, "error": 0.02}``);
   log the passing observation, settle the experiment/hypothesis/question, log the
   conclusion (accepted), and close the plan (accepted, checklist item 1 carries the
   passing check evidence).
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from conftest import Clio, part_text, tool_parts, wait_for

pytestmark = pytest.mark.e2e

_PLAN_ITEM_TEXT = "Solver error stays at or below 0.05 on the benchmark run."
_PLAN_MD = f"""# Solver error check

## Acceptance checklist

1. {_PLAN_ITEM_TEXT}
"""


def _rule(
    when: dict[str, Any], *, calls: list[dict[str, Any]] | None = None, text: str = ""
) -> dict[str, Any]:
    reply: dict[str, Any] = {}
    if text:
        reply["text"] = text
    if calls:
        reply["calls"] = calls
    return {"when": when, "reply": reply}


def _call(name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"name": name, "arguments": arguments}]


def _wait_settled(clio: Clio, client: Any, sid: str, marker: str, timeout: float = 180.0) -> None:
    """Wait until an assistant message carries ``marker`` and the session settles to ``idle``."""

    def ready() -> bool:
        if client.sessions.get(sid).status != "idle":
            return False
        messages = client.messages.list(sid)
        return any(
            msg.role == "assistant" and any(marker in part_text(part) for part in msg.parts)
            for msg in messages
        )

    try:
        wait_for(ready, timeout, f"session {sid} to settle with {marker!r}", step=0.5)
    except pytest.fail.Exception as exc:
        pytest.fail(f"{exc}{clio.explain()}")


def _first_row(table: dict[str, Any]) -> dict[str, Any]:
    return {column: values[0] for column, values in table["columns"].items()}


def _turn_one_rules() -> list[dict[str, Any]]:
    return [
        # Handle the open-plan reminder cleanly after Turn 1 finishes while the plan stays active.
        _rule(
            {"user": "The turn ended with the plan still open"},
            text="Awaiting the improved solver run before closing the plan.",
        ),
        _rule(
            {"tool_count": 0},
            calls=_call(
                "search_tools",
                {"query": "select:plan_update,run_python,log_entry,link,set_status"},
            ),
        ),
        _rule(
            {"tool_count": 1},
            calls=_call(
                "log_entry",
                {
                    "type": "question",
                    "fields": {
                        "statement": (
                            "Does the solver keep error at or below 0.05 on the benchmark?"
                        )
                    },
                },
            ),
        ),
        _rule(
            {"tool_count": 2},
            calls=_call(
                "log_entry",
                {
                    "type": "hypothesis",
                    "fields": {
                        "claim": "The solver reaches error <= 0.05 on the benchmark.",
                        "refuting_prediction": "Error exceeds 0.05 on the benchmark run.",
                    },
                    "links": {"question": "{{tool_json:log_entry:0.id}}"},
                },
            ),
        ),
        _rule(
            {"tool_count": 3},
            calls=_call("plan_update", {"content": _PLAN_MD, "status": "active"}),
        ),
        _rule(
            {"tool_count": 4},
            calls=_call(
                "log_entry",
                {
                    "type": "check",
                    "fields": {
                        "role": "objective",
                        "plan_item": 1,
                        "method": (
                            "Run the benchmark solver in run_python; pass when value.ok is true."
                        ),
                        "basis": "Requested in the user prompt and bound to checklist item 1.",
                    },
                    "links": {"serves": "{{tool_json:log_entry:0.id}}"},
                },
            ),
        ),
        _rule(
            {"tool_count": 5},
            calls=_call(
                "log_entry",
                {
                    "type": "experiment",
                    "fields": {
                        "method": "Execute solver benchmark in run_python and record error.",
                        "sample_size": 2,
                    },
                    "links": {"hypothesis": "{{tool_json:log_entry:1.id}}"},
                },
            ),
        ),
        _rule(
            {"tool_count": 6},
            calls=_call("run_python", {"code": "{'ok': False, 'error': 0.18}"}),
        ),
        _rule(
            {"tool_count": 7},
            calls=_call(
                "link",
                {
                    "from_id": "{{tool_json:log_entry:3.id}}",
                    "relation": "ran",
                    "to_id": "{{call_ref:run_python:0}}",
                },
            ),
        ),
        _rule(
            {"tool_count": 8},
            calls=_call(
                "log_entry",
                {
                    "type": "observation",
                    "fields": {
                        "from_calls": ["{{call_ref:run_python:0}}"],
                        "outcome": {"call": "{{call_ref:run_python:0}}", "field": "value.ok"},
                        "measurements": [
                            {
                                "metric": "error",
                                "source": {
                                    "call": "{{call_ref:run_python:0}}",
                                    "field": "value.error",
                                },
                            }
                        ],
                    },
                    "links": {
                        "experiment": "{{tool_json:log_entry:3.id}}",
                        "check": "{{tool_json:log_entry:2.id}}",
                    },
                },
            ),
        ),
        # Refused: plan cannot close while the objective check has no passing run.
        _rule(
            {"tool_count": 9},
            calls=_call("plan_update", {"status": "done"}),
        ),
        # Refused: standing conclusion cannot land while the objective check has no passing run.
        _rule(
            {"tool_count": 10},
            calls=_call(
                "log_entry",
                {
                    "type": "conclusion",
                    "fields": {
                        "claims": [
                            {
                                "text": "Baseline run measured error 0.18 against the 0.05 target.",
                                "cites": ["{{tool_json:log_entry:4.id}}"],
                            }
                        ],
                        "confidence": "low",
                        "relation": "answers",
                        "unvalidated": ["No independent second-solver check run in this study."],
                    },
                    "links": {"question": "{{tool_json:log_entry:0.id}}"},
                },
            ),
        ),
        _rule(
            {"tool_count": 11, "after_tool": "log_entry"},
            text=(
                "Baseline failed check {{tool_json:log_entry:2.id}}; "
                "conclusion refused ({{tool_json:log_entry:5.reason}})."
            ),
        ),
    ]


def _turn_two_rules() -> list[dict[str, Any]]:
    return [
        _rule(
            {"tool_count": 11},
            calls=_call("run_python", {"code": "{'ok': True, 'error': 0.02}"}),
        ),
        _rule(
            {"tool_count": 12},
            calls=_call(
                "link",
                {
                    "from_id": "{{tool_json:log_entry:3.id}}",
                    "relation": "ran",
                    "to_id": "{{call_ref:run_python:-1}}",
                },
            ),
        ),
        _rule(
            {"tool_count": 13},
            calls=_call(
                "log_entry",
                {
                    "type": "observation",
                    "fields": {
                        "from_calls": ["{{call_ref:run_python:-1}}"],
                        "outcome": {"call": "{{call_ref:run_python:-1}}", "field": "value.ok"},
                        "measurements": [
                            {
                                "metric": "error",
                                "source": {
                                    "call": "{{call_ref:run_python:-1}}",
                                    "field": "value.error",
                                },
                            }
                        ],
                    },
                    "links": {
                        "experiment": "{{tool_json:log_entry:3.id}}",
                        "check": "{{tool_json:log_entry:2.id}}",
                    },
                },
            ),
        ),
        _rule(
            {"tool_count": 14},
            calls=_call(
                "set_status",
                {
                    "entry_id": "{{tool_json:log_entry:1.id}}",
                    "status": "supported",
                    "reason": "Improved solver achieved error 0.02 <= 0.05.",
                },
            ),
        ),
        _rule(
            {"tool_count": 15},
            calls=_call(
                "set_status",
                {
                    "entry_id": "{{tool_json:log_entry:0.id}}",
                    "status": "answered",
                    "reason": "Benchmark objective check passed on the improved run.",
                },
            ),
        ),
        _rule(
            {"tool_count": 16},
            calls=_call(
                "log_entry",
                {
                    "type": "conclusion",
                    "fields": {
                        "claims": [
                            {
                                "text": (
                                    "The improved solver reached error 0.02, meeting the <= 0.05 "
                                    "objective."
                                ),
                                "cites": ["{{tool_json:log_entry:6.id}}"],
                            }
                        ],
                        "confidence": "high",
                        "relation": "answers",
                        "unvalidated": ["No independent second-solver check run in this study."],
                    },
                    "links": {"question": "{{tool_json:log_entry:0.id}}"},
                },
            ),
        ),
        _rule(
            {"tool_count": 17},
            calls=_call("plan_update", {"status": "done"}),
        ),
        _rule(
            {"tool_count": 18, "after_tool": "plan_update"},
            text="Conclusion {{tool_json:log_entry:7.id}} recorded and plan closed.",
        ),
    ]


# Boots one real server (clio-core daemon included) and drives two multi-step turns with run_python.
@pytest.mark.timeout(600)
def test_science_check_refuses_until_passing_run_and_closes_plan(clio: Clio) -> None:
    clio.model.play(_turn_one_rules())

    with clio.client() as client:
        sid = client.sessions.create(title="Science checks", approval_mode="bypass").id
        client.messages.post(
            sid, "Run the baseline solver and check whether error stays at or below 0.05."
        )
        _wait_settled(clio, client, sid, "Baseline failed check")

        # --- Mid-study assertions: Run 1 failed, both plan close and conclusion refused --- #
        log1 = clio.get(f"/v1/sessions/{sid}/export")["plugins"]["science-log"]["data"]
        assert log1["in_study"] is True, f"study not opened{clio.explain()}"
        checks = {"uri": f"study://{log1['study']}/checks", "session_id": sid}
        by_type1: dict[str, list[dict[str, Any]]] = {}
        for entry in log1["entries"]:
            by_type1.setdefault(str(entry["type"]), []).append(entry)

        assert len(by_type1.get("check", [])) == 1, f"expected one check{clio.explain()}"
        check1 = by_type1["check"][0]
        check_id = str(check1["id"])
        assert check1["fields"]["plan_item"] == 1
        assert check1["fields"]["statement"] == _PLAN_ITEM_TEXT
        assert check1["derived"]["approved_in_plan"] is True
        assert check1["derived"]["state"] == "fail"
        assert (
            check1["derived"]["results"],
            check1["derived"]["passes"],
            check1["derived"]["failures"],
        ) == (
            1,
            0,
            1,
        )
        assert not by_type1.get("conclusion"), f"conclusion should be refused{clio.explain()}"

        obs1 = by_type1["observation"][0]
        assert obs1["fields"]["outcome"]["value"] == "fail"
        assert obs1["fields"]["measurements"][0]["value"] == pytest.approx(0.18)
        assert by_type1["experiment"][0]["status"] == "awaiting_verdict"

        stops1 = log1["stops"]
        assert [(s["attempted"], s["reason"]) for s in stops1] == [
            ("close_plan", "plan_checks_open"),
            ("conclusion", "objective_unmet"),
        ], f"unexpected stops after run 1: {stops1}{clio.explain()}"
        assert all(s["checks"] == [check_id] for s in stops1)

        table1 = clio.post("/v1/data-sources/table-query", checks)
        assert table1["totalRows"] == 1
        row1 = _first_row(table1)
        assert row1["id"] == check_id
        assert row1["state"] == "fail"
        assert (row1["results"], row1["passes"], row1["failures"]) == (1, 0, 1)
        assert row1["approved_in_plan"] is True

        work1 = clio.get(f"/v1/sessions/{sid}/work")
        assert work1["plan"]["status"] == "active", f"plan closed prematurely: {work1}"

        # --- Turn 2: Run 2 passes, conclusion is accepted, plan closes --- #
        clio.model.play(_turn_two_rules())
        client.messages.post(sid, "Run the improved solver and conclude the study.")
        _wait_settled(clio, client, sid, "recorded and plan closed")

        log2 = clio.get(f"/v1/sessions/{sid}/export")["plugins"]["science-log"]["data"]
        entries2 = {str(entry["id"]): entry for entry in log2["entries"]}
        by_type2: dict[str, list[dict[str, Any]]] = {}
        for entry in log2["entries"]:
            by_type2.setdefault(str(entry["type"]), []).append(entry)

        observations = by_type2["observation"]
        assert len(observations) == 2, f"expected two observations{clio.explain()}"
        obs2 = next(obs for obs in observations if str(obs["id"]) != str(obs1["id"]))
        obs2_id = str(obs2["id"])
        assert obs2["fields"]["outcome"]["value"] == "pass"
        assert obs2["fields"]["measurements"][0]["value"] == pytest.approx(0.02)

        check2 = entries2[check_id]
        assert check2["derived"]["state"] == "mixed"
        assert (
            check2["derived"]["results"],
            check2["derived"]["passes"],
            check2["derived"]["failures"],
        ) == (2, 1, 1)
        assert check2["derived"]["newest_outcome"] == obs2_id

        conclusions = by_type2.get("conclusion", [])
        assert len(conclusions) == 1, f"expected one accepted conclusion{clio.explain()}"
        assert by_type2["experiment"][0]["status"] == "done"
        conclusion = conclusions[0]
        assert conclusion["status"] == "recorded"
        assert conclusion["fields"]["claims"][0]["cites"] == [obs2_id]
        assert conclusion["derived"]["checks"] == [
            {"id": check_id, "role": "objective", "status": "open", "state": "mixed"}
        ]
        assert len(log2["stops"]) == 2, f"unexpected extra stops in turn 2: {log2['stops']}"

        table2 = clio.post("/v1/data-sources/table-query", checks)
        assert table2["totalRows"] == 1
        row2 = _first_row(table2)
        assert row2["id"] == check_id
        assert row2["state"] == "mixed"
        assert (row2["results"], row2["passes"], row2["failures"]) == (2, 1, 1)
        assert row2["newest_outcome"] == obs2_id
        assert row2["approved_in_plan"] is True

        work2 = clio.get(f"/v1/sessions/{sid}/work")
        assert work2["plan"]["status"] == "done", f"plan did not close: {work2}"

        # The study is a section of the exported document, before any script, and the record of
        # each call it cites is beside its entries.
        cited = [row["call_id"] for row in obs2["fields"]["lineage"]]
        assert cited and all(log2["calls"][name]["environment"] for name in cited)
        page = httpx.get(
            f"{clio.url}/v1/sessions/{sid}/export",
            params={"mode": "transcript"},
            headers=clio._headers(),
            timeout=60,
        )
        section = page.text.partition("<script")[0]
        section = section.partition('<section id="plugin-science-log"')[2].partition("</section>")[
            0
        ]
        for said in (
            "Science Log</h2>",
            "<h2>Answer</h2>",
            f"<td>{_PLAN_ITEM_TEXT}</td>",
            "Result 2",
        ):
            assert said in section, f"{said!r} is not in the study's section: {section[:3000]}"

        messages = client.messages.list(sid)
        plan_calls = tool_parts(messages, "plan_update")
        expected_evidence = f"check {check_id}: pass ({obs2_id})"
        assert any(expected_evidence in part_text(part) for part in plan_calls), (
            f"closed plan tool result missing {expected_evidence!r}{clio.explain()}"
        )
