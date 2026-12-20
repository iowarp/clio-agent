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
    from clio_agent.gact.artifacts.minting import mint_artifact
    from clio_agent.gact.artifacts.records import ArtifactKind, ArtifactVersion, Mechanism
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity
    from clio_agent.gact.artifacts.transform_types import EdgeEvidence, EdgeRole, ProvEdge
    from clio_agent.gact.artifacts.transforms import record_transform
    from clio_agent.gact.science_log import tools
    from clio_agent.gact.session_store import _append_session_message
    from clio_agent.gact.types import Message, Part

    app = build_app()
    with TestClient(app):
        workspace = args.workspace or next(iter(app.state.workspaces.list())).id
        ws_record = app.state.workspaces.get(workspace)
        ws_root = Path(ws_record.root_path).resolve() if ws_record and ws_record.root_path else None
        session = app.state.sessions.create(workspace_id=workspace, title=data["title"])
        sid = session.id
        calls = 0

        # Seed real versioned ``wing.step`` v1..v7 artifacts in the workspace so SL3
        # lineage (e.g. ``wing.step v6 -> v7``) resolves through ArtifactRegistry &
        # TransformRecord ``used`` edges.
        wing_versions: dict[int, ArtifactVersion] = {}
        if ws_root is not None:
            ws_root.mkdir(parents=True, exist_ok=True)
            wing_path = ws_root / "wing.step"
            revisions = (
                (1, "Baseline NACA 2412 foam-core wing, b=2.40m, t/c=12%"),
                (2, "Swept NACA 4412 carbon-spar wing, b=2.60m, taper=0.55"),
                (3, "Elliptic Clark-Y wing with balsa ribs, b=2.70m"),
                (4, "High-camber Eppler 423 wing, thickened D-box, b=2.75m"),
                (5, "Wingletted Eppler 423 wing, twin-web spar, b=2.80m"),
                (6, "Tapered Eppler 423 wing, 3-ply web (mass 2.14 kg), b=2.80m"),
                (7, "Tapered Eppler 423 wing, tapered 2-ply web (mass 2.07 kg), b=2.80m"),
            )
            for rev, note in revisions:
                step_body = (
                    "ISO-10303-21;\n"
                    "HEADER;\n"
                    f"FILE_DESCRIPTION(('{note}'),'2;1');\n"
                    f"FILE_NAME('wing.step','2026-12-01T00:0{rev}:00',('seed'),('clio'),'','','');\n"
                    "ENDSEC;\n"
                    "DATA;\n"
                    f"#1=PRODUCT('WING_REV_{rev}','{note}','',(#2));\n"
                    "ENDSEC;\n"
                    "END-ISO-10303-21;\n"
                )
                wing_path.write_text(step_body, encoding="utf-8", newline="\n")
                ingested = ingest_artifact_identity(app, wing_path, workspace_root=ws_root)
                minted = mint_artifact(
                    app,
                    sid,
                    name="wing.step",
                    workspace_id=workspace,
                    evidence=ingested.evidence,
                    kind=ArtifactKind.DATASET,
                    mechanism=Mechanism.TOOL_SCHEMA,
                    producer={"designation": "seed_study", "session_id": sid, "revision": rev},
                    custody=ingested.custody,
                    path=str(wing_path),
                    ingested=ingested,
                    not_ingested_size=ingested.not_ingested_size,
                )
                if minted is not None:
                    wing_versions[rev] = minted

        def wing_version_for(idea_n: int, run_idx: int) -> ArtifactVersion | None:
            if not wing_versions:
                return None
            if idea_n <= 3:
                rev = 1
            elif idea_n <= 6:
                rev = 2
            elif idea_n <= 8:
                rev = 3
            elif idea_n <= 13:
                rev = 4
            elif idea_n <= 16:
                rev = 5
            elif idea_n < 20:
                rev = 6
            else:
                rev = 7 if run_idx >= 4 else 6
            return wing_versions.get(rev) or wing_versions.get(max(wing_versions))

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

        def append_message(message: Message) -> None:
            _append_session_message(app, sid, message)

        msg_seq = 0

        def say(role: str, text_body: str, *, offset_ms: int = 0) -> None:
            nonlocal msg_seq
            msg_seq += 1
            stamp = (
                datetime.now(timezone.utc) + timedelta(milliseconds=offset_ms or msg_seq)
            ).isoformat()
            append_message(
                Message(
                    id=f"msg_{role}_{msg_seq}",
                    session_id=sid,
                    role=role,  # type: ignore[arg-type]
                    created_at=stamp,
                    updated_at=stamp,
                    parts=[Part(type="text", text=text_body)],
                )
            )

        def call(text: str, passed: bool, *, wing_version: ArtifactVersion | None = None) -> str:
            nonlocal calls
            calls += 1
            call_id = f"seed_call_{calls}"
            started = datetime.now(timezone.utc) + timedelta(milliseconds=100 + calls)
            ended = started + timedelta(seconds=30 + 7 * (calls % 9))
            result = {"ok": passed, "case": text}
            call_args: dict[str, Any] = {"case": text}
            if wing_version is not None:
                call_args["input"] = "wing.step"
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
                        input=call_args,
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
            append_message(message)
            if wing_version is not None:
                used = [
                    ProvEdge(
                        role=EdgeRole.USED,
                        evidence=(
                            EdgeEvidence.HASH_PAIR
                            if wing_version.sha256
                            else EdgeEvidence.SCHEMA_ARG
                        ),
                        artifact_id=wing_version.artifact_id,
                        sha256=wing_version.sha256,
                        name="wing.step",
                        version=wing_version.version,
                        path=wing_version.path,
                        arg="input",
                    )
                ]
                record_transform(
                    app,
                    sid,
                    tool_name="run_python",
                    args=call_args,
                    call_id=call_id,
                    ok=True,
                    result=result,
                    minted=[],
                    workspace_id=workspace,
                    started_at=started.timestamp(),
                    used_edges=used,
                )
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
            if not questions:
                say("user", row["statement"], offset_ms=1)
                check_total = sum(1 for c in data["checks"] if c["question"] == key)
                say(
                    "assistant",
                    (
                        f"Opening the study in the Science log with {check_total} explicit "
                        "targets and validation checks, then testing each candidate hypothesis "
                        "against recorded runs."
                    ),
                    offset_ms=2,
                )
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
                    reframed_statement = next(
                        q["statement"] for q in data["questions"] if q["key"] == idea["question"]
                    )
                    say(
                        "assistant",
                        (
                            f"Initial question sweep exhausted without a feasible point: "
                            f"{reframe['rationale']}. Proposing a reframed question:\n\n"
                            f"> {reframed_statement}"
                        ),
                        offset_ms=90,
                    )
                    say(
                        "user",
                        "Proceed with the reframed envelope and verify every target and method check before concluding.",
                        offset_ms=95,
                    )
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
            call_id = call(
                run["text"],
                run["outcome"] == "pass",
                wing_version=wing_version_for(n, r),
            )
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
            standing: list[str] = []
            for check in targets:
                passing = [
                    run_id
                    for (n, e, r), run_id in runs.items()
                    if by_n[n]["experiments"][e]["runs"][r]["check"] == check["key"]
                    and by_n[n]["experiments"][e]["runs"][r]["outcome"] == "pass"
                ]
                if passing:
                    standing.append(passing[-1])
            claims: list[dict[str, Any]] = []
            cited_standing: set[str] = set()
            for claim in data["claims"]:
                cites = [experiments[(n, e)] for n, e in claim["cites"]]
                for n, e in claim["cites"]:
                    for (rn, re, _rr), run_id in runs.items():
                        if rn == n and re == e and run_id in standing and run_id not in cites:
                            cites.append(run_id)
                            cited_standing.add(run_id)
                claims.append({"text": claim["text"], "cites": cites})
            remaining = [rid for rid in standing if rid not in cited_standing]
            if remaining and claims:
                claims[0]["cites"] = [*claims[0]["cites"], *remaining]
            conclusion_fields: dict[str, Any] = {
                "claims": claims,
                "confidence": "medium",
                "relation": "answers",
                "unvalidated": data.get("unvalidated") or [],
            }
            if data.get("answer"):
                conclusion_fields["answer"] = str(data["answer"]).strip()
            entry("conclusion", conclusion_fields, {"question": questions[last]})
            summary_lines = []
            if data.get("answer"):
                summary_lines.append(f"**Answer:** {str(data['answer']).strip()}")
            if claims:
                summary_lines.append("\n**Supporting findings:**")
                for c_row in claims:
                    summary_lines.append(f"- {c_row['text']}")
            if data.get("unvalidated"):
                summary_lines.append("\n**Not checked in this study:**")
                for u_row in data["unvalidated"]:
                    summary_lines.append(f"- {u_row}")
            if summary_lines:
                say("assistant", "\n".join(summary_lines), offset_ms=600_000)
        study = next(iter(questions.values()))
        print(json.dumps({"session_id": sid, "workspace_id": workspace, "study": study}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
