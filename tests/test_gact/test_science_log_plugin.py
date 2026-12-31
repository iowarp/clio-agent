"""The Science log plugin as CLIO ships it: a study through the plugin's own tools and data functions, on CLIO's records.

The calls an observation cites are rows of the transcript, as CLIO records them.
"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio.host import Answer
from clio_agent.gact.app import build_app
from clio_agent.gact.types import Message, Part
from clio_agent.gact.views.data import plugin_declaration
from clio_agent.plugin_host import HostAccess, host_for
from clio_agent.plugin_host.questions import HostQuestions
from clio_agent.plugins.code import load_attribute
from clio_agent.plugins.declaration import DataPart, PluginDeclaration, ToolPart
from tests._marketplace import MARKETPLACE_ROOT

pytestmark = pytest.mark.marketplace
ROOT = MARKETPLACE_ROOT / "plugins" / "science-log"


@cache
def stated() -> PluginDeclaration:
    return plugin_declaration(ROOT)


@cache
def code(name: str) -> Any:
    """The function of a tool or a data function of the plugin."""

    parts = (*stated().of(ToolPart), *stated().of(DataPart))
    part = next(part for part in parts if part.name == name)
    return load_attribute(str(ROOT), part.file.rpartition("/")[2], part.attr).function


class Study:
    """One conversation in a study."""

    def __init__(self, app: Any, sid: str) -> None:
        self.app, self.sid, self._calls = app, sid, 0

    def host(self, sid: str = "", *, data: bool = False) -> Any:
        self._calls += 1
        return host_for(
            "science-log",
            stated().capabilities,
            sid or self.sid,
            app=self.app,
            access=HostAccess.data if data else HostAccess.full,
            call="" if data else f"call:{sid or self.sid}/write_{self._calls}",
            turn="",
            declaration=stated(),
            marketplace="clio",
            root=ROOT,
        )

    def tool(self, name: str, *args: Any, sid: str = "", **kwargs: Any) -> Any:
        return asyncio.run(code(name)(*args, host=self.host(sid), **kwargs))

    def entry(self, kind: str, fields: dict[str, Any], links: Any = None, **kw: Any) -> Any:
        return self.tool("log_entry", kind, fields, links=links, **kw)

    def read(self, name: str = "study", **request: Any) -> Any:
        return asyncio.run(code(name)(request, host=self.host(data=True)))

    def call(self, result: Any) -> str:
        """Record one finished call; gives its reference."""

        self._calls += 1
        name = f"call_{self._calls}"
        at = (datetime.now(UTC) + timedelta(milliseconds=self._calls)).isoformat()
        about = {"call_id": name, "tool_name": "run_python"}
        made = Part(type="tool_call", input={"setting": 2}, metadata={"started_at": at}, **about)
        given = Part(
            type="tool_result",
            content=[Part(type="text", text=json.dumps(result))],
            structured_content=result,
            metadata={"completed_at": at},
            **about,
        )
        row = Message(
            id="msg_" + name,
            session_id=self.sid,
            role="assistant",
            created_at=at,
            updated_at=at,
            parts=[made, given],
        )
        self.app.state.messages.setdefault(self.sid, []).append(row)
        return f"call:{self.sid}/{name}"

    def frame(self) -> dict[str, str]:
        """A question, an idea under it, a method and a target."""

        question = self.entry("question", {"statement": "What sets the period?"})
        idea = self.entry(
            "hypothesis",
            {"claim": "Arm length sets it", "refuting_prediction": "No change with length"},
            {"question": question["id"]},
        )
        method = self.entry("experiment", {"method": "Sweep it"}, {"hypothesis": idea["id"]})
        check = self.check("Within 0.2 s of 12 s", {"serves": question["id"]})
        ids = {"question": question, "idea": idea, "experiment": method, "check": check}
        assert all(row["accepted"] for row in ids.values()), ids
        return {name: row["id"] for name, row in ids.items()}

    def check(self, statement: str, links: dict[str, str]) -> dict[str, Any]:
        fields = {"role": "objective", "method": "value.ok", "basis": "the request"}
        return self.entry("check", {"statement": statement, **fields}, links)

    def run(self, ids: dict[str, str], result: dict[str, Any], **fields: Any) -> dict[str, Any]:
        """A result of the target, with its verdict and a time read from a new call."""

        ref = self.call(result)
        time = {"metric": "time", "source": {"call": ref, "field": "seconds"}}
        return self.entry(
            "observation",
            {
                "from_calls": [ref],
                "outcome": {"call": ref, "field": "ok"},
                "measurements": [time],
                **fields,
            },
            {"experiment": ids["experiment"], "check": ids["check"]},
        )

    def conclude(self, ids: dict[str, str], cites: list[str], **fields: Any) -> dict[str, Any]:
        claims = [{"text": "The length gives the time", "cites": cites}]
        return self.entry(
            "conclusion",
            {"claims": claims, "confidence": "medium", "relation": "answers", **fields},
            {"question": ids["question"]},
        )


@pytest.fixture
def study(tmp_path: Path) -> Any:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app):
        session = app.state.sessions.create(workspace_id="ws_default", title="Bench study")
        yield Study(app, session.id)


def test_a_study_is_written_gated_and_read(study: Study) -> None:
    ids = study.frame()
    refused = study.conclude(ids, [ids["idea"]])
    assert (refused["reason"], refused["checks"]) == ("check_unresolved", [ids["check"]])
    first = study.run(ids, {"ok": False, "seconds": 14.2})
    assert study.conclude(ids, [first["id"]])["reason"] == "objective_unmet"
    second = study.run(ids, {"ok": True, "seconds": 11.9})
    assert second["accepted"], second
    assert study.conclude(ids, [second["id"]])["reason"] == "validation_missing"
    done = study.conclude(ids, [second["id"]], unvalidated=["Humidity"])
    assert done["accepted"], done
    assert {ids["question"], ids["idea"]} <= {row["id"] for row in done["unsettled"]}

    seen = study.read()
    assert (seen["in_study"], seen["study"]) == (True, ids["question"])
    by_id = {entry["id"]: entry for entry in seen["entries"]}
    derived = by_id[ids["check"]]["derived"]
    assert (derived["state"], derived["results"], derived["passes"]) == ("mixed", 2, 1)
    fields = by_id[second["id"]]["fields"]
    assert (fields["measurements"][0]["value"], fields["outcome"]["value"]) == (11.9, "pass")
    assert fields["lineage"][0]["tool"] == "run_python"
    assert [stop["reason"] for stop in seen["stops"]] == [
        "check_unresolved",
        "objective_unmet",
        "validation_missing",
    ]
    rows = study.read("rows", uri=f"study://{ids['question']}/measurements")
    assert [(row["metric"], row["value"]) for row in rows] == [("time", 14.2), ("time", 11.9)]
    found = study.tool("query_log", filter={"type": "observation", "limit": 1})
    assert [entry["id"] for entry in found["entries"]] == [second["id"]]


def test_a_waive_and_a_changed_check_take_the_persons_answer(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    answers = iter((False, True, True))

    async def ask(self: Any, question: str, **_: Any) -> Answer:
        asked.append(question)
        yes = next(answers)
        return Answer(choice="Yes" if yes else "No", approved=yes, responder="local")

    ids = study.frame()
    monkeypatch.setattr(HostQuestions, "ask", ask)
    assert study.tool("set_status", ids["check"], "waived", "no clock")["reason"] == "not_approved"
    study.run(ids, {"ok": True, "seconds": 12})
    changed = study.check("Within 1 s", {"serves": ids["question"], "supersedes": ids["check"]})
    assert changed["accepted"], changed
    waived = study.tool("set_status", changed["id"], "waived", "no clock")
    assert waived["answered_by"] == {"kind": "person", "id": "local"}
    assert asked[1].startswith("Change check 'Within 0.2 s of 12 s' to 'Within 1 s'")
    seen = study.read()
    status = {entry["id"]: entry["status"] for entry in seen["entries"]}
    assert (status[ids["check"]], status[changed["id"]]) == ("superseded", "waived")
    assert [(row["attempted"], row["approved"]) for row in seen["stops"]] == [
        ("waive", False),
        ("supersede", True),
        ("waive", True),
    ]


def test_a_run_moves_its_experiment_and_a_budget_is_charged(study: Study) -> None:
    question = study.entry("question", {"statement": "Q", "budget": {"amount": 2, "unit": "runs"}})
    idea = study.entry(
        "hypothesis", {"claim": "c", "refuting_prediction": "r"}, {"question": question["id"]}
    )
    method = study.entry("experiment", {"method": "m"}, {"hypothesis": idea["id"]})["id"]

    def status() -> str:
        return next(e["status"] for e in study.read()["entries"] if e["id"] == method)

    assert status() == "planned"
    ref = study.call({"ok": True})
    assert study.tool("link", method, "ran", ref)["accepted"]
    assert study.tool("link", idea["id"], "ran", ref)["reason"] == "run_link_needs_experiment"
    cited = {"from_calls": [ref]}
    for cost, reason in ((None, "cost_missing"), (2, None), (1, "budget_exhausted")):
        fields = {**cited, **({"cost": cost} if cost else {})}
        assert study.entry("observation", fields, {"experiment": method}).get("reason") == reason
    assert status() == "awaiting_verdict"
    assert study.tool("set_status", idea["id"], "refuted", "it did not")["accepted"]
    assert status() == "done"


def test_entries_written_by_one_message_are_all_kept(study: Study) -> None:
    ids = study.frame()

    def idea(number: int) -> dict[str, Any]:
        claim = {"claim": f"Idea {number}", "refuting_prediction": "It does not hold"}
        return study.entry("hypothesis", claim, {"question": ids["question"]})

    with ThreadPoolExecutor(12) as pool:
        written = list(pool.map(idea, range(36)))
    assert all(row["accepted"] for row in written)
    assert len({row["id"] for row in written}) == 36


def test_another_study_is_read_and_built_on(study: Study) -> None:
    ids = study.frame()
    other = study.app.state.sessions.create(workspace_id="ws_default", title="Next").id
    fields = {"claim": "c", "refuting_prediction": "r"}
    alone = study.entry("hypothesis", fields, {"question": "x"}, sid=other)
    assert alone["reason"] == "study_missing"
    builds_on = {"builds_on": ids["question"]}
    made = study.entry("question", {"statement": "And friction?"}, builds_on, sid=other)
    assert made["accepted"] and made["study"] == made["id"]
    listed = study.tool("list_studies", sid=other)
    assert (listed["own_study"], len(listed["studies"])) == (made["id"], 2)
    read = study.tool("query_log", filter={"study": ids["question"]}, sid=other)
    assert len(read["entries"]) == 4
    same = study.entry("question", {"statement": "Again"}, builds_on)
    assert same["reason"] == "link_target_unknown"


def test_the_code_uses_the_plugin_host_only() -> None:
    for path in (ROOT / "ai.iowarp.clio" / "source").glob("*.py"):
        assert "clio_agent" not in path.read_text(encoding="utf-8"), path
