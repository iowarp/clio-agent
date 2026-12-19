#!/usr/bin/env python3
"""Write a study described in a JSON file into the science log, through the log's own
write path, as a fixture for looking at the Science log tab at scale.

    bash scripts/cloud/stack.sh agent-stop
    uv run --no-sync python scripts/cloud/seed_study.py STUDY.json [--workspace WS_ID]
    bash scripts/cloud/stack.sh agent-start

The server must be stopped: this builds the same app on the same stores, creates one
conversation, records one finished call per run in its transcript, and calls the
``science-log`` plugin's tools the way a turn calls them. So every entry passes the write
gate (links, citations, lineage, the outcome copied from the call's result, the budget,
the conclusion gate) and every card the tab draws has a recorded entry behind it. Nothing
is written around the log.

The file's shape (the study in ``docs/design/evidence/science-checks-2026-12/large-study``
is one): ``questions`` [{key, statement}], optional ``budget``, optional ``reframe`` {old,
new, rationale, evidence_ideas}, ``checks`` [{key, statement, role, question, kind, method,
basis}], ``ideas`` [{n, question, claim, status, reason, origin, experiments: [{method,
runs: [{text, check, outcome}]}]}], ``run_order`` [[idea, experiment index, run index]],
``conflicts`` [{between: [[idea, experiment index], ...], description}], ``answer``,
``claims`` [{text, cites: [[idea, experiment index]]}] and ``unvalidated``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("study", type=Path)
    parser.add_argument("--workspace", default="")
    args = parser.parse_args()
    data = json.loads(args.study.read_text(encoding="utf-8"))

    from fastapi.testclient import TestClient

    from clio_agent.gact import context
    from clio_agent.gact.app import build_app
    from clio_agent.gact.science_log import tools
    from clio_agent.gact.types import Message, Part

    app = build_app()
    with TestClient(app):
        workspace = args.workspace or next(iter(app.state.workspaces.list())).id
        session = app.state.sessions.create(workspace_id=workspace, title=data["title"])
        sid = session.id
        calls = 0

        def tool(name: str, *call_args: Any) -> Any:
            tokens = [context.set_app(app), context.set_session_id(sid)]
            try:
                result = getattr(tools, name)(*call_args)
                result = asyncio.run(result) if asyncio.iscoroutine(result) else result
            finally:
                for token in reversed(tokens):
                    context.reset(token)
            if isinstance(result, dict) and result.get("accepted") is False:
                raise SystemExit(f"{name} {call_args[:1]} refused: {result.get('error')}")
            return result

        def entry(kind: str, fields: dict[str, Any], links: Any = None) -> str:
            return str(tool("log_entry", kind, fields, links)["id"])

        def call(text: str, passed: bool) -> str:
            nonlocal calls
            calls += 1
            call_id = f"seed_call_{calls}"
            started = datetime.now(timezone.utc) + timedelta(milliseconds=calls)
            ended = started + timedelta(seconds=30 + 7 * (calls % 9))
            result = {"ok": passed, "case": text}
            message = Message(
                id="msg_" + call_id,
                session_id=sid,
                role="assistant",
                created_at=started.isoformat(),
                updated_at=ended.isoformat(),
                parts=[
                    Part(
                        type="tool_call",
                        call_id=call_id,
                        tool_name="run_python",
                        input={"case": text},
                        metadata={"started_at": started.isoformat()},
                    ),
                    Part(
                        type="tool_result",
                        call_id=call_id,
                        tool_name="run_python",
                        content=[Part(type="text", text=json.dumps(result))],
                        structured_content=result,
                        metadata={"completed_at": ended.isoformat()},
                    ),
                ],
            )
            app.state.messages.setdefault(sid, []).append(message)
            store = getattr(app.state, "message_store", None)
            if store is not None:
                store.append(sid, message)
            return call_id

        questions: dict[str, str] = {}
        checks: dict[str, str] = {}
        ideas: dict[int, str] = {}
        experiments: dict[tuple[int, int], str] = {}
        runs: dict[tuple[int, int, int], str] = {}
        run_ids: list[str] = []
        by_n = {idea["n"]: idea for idea in data["ideas"]}
        budget = data.get("budget")
        reframe = data.get("reframe") or {}

        def open_question(key: str) -> None:
            row = next(q for q in data["questions"] if q["key"] == key)
            fields: dict[str, Any] = {"statement": row["statement"]}
            if budget and not questions:
                fields["budget"] = budget
            questions[key] = entry("question", fields)
            for check in data["checks"]:
                if check["question"] != key:
                    continue
                checks[check["key"]] = entry(
                    "check",
                    {
                        "statement": check["statement"],
                        "role": check["role"],
                        "kind": check.get("kind", ""),
                        "method": check["method"],
                        "basis": check["basis"],
                    },
                    {"serves": questions[key]},
                )

        def open_idea(n: int) -> None:
            idea = by_n[n]
            if idea["question"] not in questions:
                if reframe.get("new") == idea["question"]:
                    close_ideas(sorted(ideas))
                    open_question(idea["question"])
                    entry(
                        "reframe",
                        {"rationale": reframe["rationale"]},
                        {
                            "old_question": questions[reframe["old"]],
                            "new_question": questions[reframe["new"]],
                            "evidence": [
                                run_id
                                for (m, _e, _r), run_id in runs.items()
                                if m in reframe["evidence_ideas"]
                            ],
                        },
                    )
                else:
                    open_question(idea["question"])
            links: dict[str, Any] = {"question": questions[idea["question"]]}
            origin = idea.get("origin") or {}
            if origin.get("run"):
                links["arises_from"] = [run_ids[origin["run"] - 1]]
            elif origin.get("ideas"):
                close_ideas(origin["ideas"])
                links["arises_from"] = [ideas[m] for m in origin["ideas"]]
            ideas[n] = entry(
                "hypothesis",
                {
                    "claim": idea["claim"],
                    "refuting_prediction": "A run of its check fails with nothing left to try",
                },
                links,
            )
            for index, experiment in enumerate(idea["experiments"]):
                experiments[(n, index)] = entry(
                    "experiment", {"method": experiment["method"]}, {"hypothesis": ideas[n]}
                )

        closed: set[int] = set()

        def close_ideas(numbers: list[int]) -> None:
            for n in numbers:
                if n in closed or n not in ideas or by_n[n]["status"] == "open":
                    continue
                closed.add(n)
                tool("set_status", ideas[n], by_n[n]["status"], by_n[n]["reason"])

        for n, e, r in data["run_order"]:
            if n not in ideas:
                open_idea(n)
            run = by_n[n]["experiments"][e]["runs"][r]
            call_id = call(run["text"], run["outcome"] == "pass")
            fields: dict[str, Any] = {
                "from_calls": [call_id],
                "result": run["text"],
                "outcome": {"call": call_id, "field": "ok"},
            }
            if budget:
                fields["cost"] = 1
            runs[(n, e, r)] = entry(
                "observation",
                fields,
                {"experiment": experiments[(n, e)], "check": checks[run["check"]]},
            )
            run_ids.append(runs[(n, e, r)])
        close_ideas(sorted(ideas))

        for conflict in data.get("conflicts") or []:
            entry(
                "conflict",
                {"description": conflict["description"]},
                {"between": [experiments[(n, e)] for n, e in conflict["between"]]},
            )

        if data.get("claims"):
            last = data["questions"][-1]["key"]
            targets = [
                c for c in data["checks"] if c["question"] == last and c["role"] == "objective"
            ]
            standing = []
            for check in targets:
                passing = [
                    run_id
                    for (n, e, r), run_id in runs.items()
                    if by_n[n]["experiments"][e]["runs"][r]["check"] == check["key"]
                    and by_n[n]["experiments"][e]["runs"][r]["outcome"] == "pass"
                ]
                if passing:
                    standing.append(passing[-1])
            claims = [{"text": data["answer"], "cites": standing}] if standing else []
            for claim in data["claims"]:
                claims.append(
                    {
                        "text": claim["text"],
                        "cites": [experiments[(n, e)] for n, e in claim["cites"]],
                    }
                )
            entry(
                "conclusion",
                {
                    "claims": claims,
                    "confidence": "medium",
                    "relation": "answers",
                    "unvalidated": data.get("unvalidated") or [],
                },
                {"question": questions[last]},
            )
        study = next(iter(questions.values()))
        print(json.dumps({"session_id": sid, "workspace_id": workspace, "study": study}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
