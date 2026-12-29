"""A flow calls several peers at once: the real coder and a loopback A2A agent."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, Clio
from test_coder_package import coding_server  # noqa: F401 - a fixture
from test_external_agent import Weather, _install_weather, weather  # noqa: F401 - a fixture

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent, coding

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("CLIO_E2E_CODER_PACKAGE") != "1",
        reason="requires the wheel and its pinned coding engine",
    ),
]

#: The flow under test. ``peers.mdx`` ("From a flow") shows parts of it.
FLOW = '''\
"""Several peers at once, from one flow."""

import json

from clio import A2aExternalAgent, CodeReport, CodeTask, Flow
from clio.marketplace.default import ClioCoder
from clio_agent.flows.outcomes import FlowOutcome, GatherFailed


class Weather(A2aExternalAgent):
    id = "weather"
    subagent = "weather"
    plugins = ["station-forecast"]


def told(result):
    """What the journey checks of one gathered call."""
    if isinstance(result, FlowOutcome):
        return {"handle": result.handle, "reason": result.reason, "message": str(result)}
    row = {"handle": result.handle, "session": result.child_session_id, "reply": result.reply}
    if result.target == "coder":
        assert isinstance(result.report, CodeReport)
        row["report"] = result.report.model_dump(mode="json")
    return row


class PeerRound(Flow):
    id = "peer-round"
    description = "Ask several peers at once"

    async def forward(self, task, ctx):
        both = await ctx.gather(
            [
                ctx.call(ClioCoder, CodeTask(task="Write the parser note.")),
                ctx.call(ClioCoder, CodeTask(task="Write the export note.")),
            ]
        )
        mixed = await ctx.gather(
            [
                ctx.call(ClioCoder, CodeTask(task="Write the weather note.")),
                ctx.call(Weather, "Oslo forecast"),
            ]
        )
        in_turn = await ctx.gather(
            [
                ctx.call(ClioCoder, CodeTask(task="Write the first note.")),
                ctx.call(ClioCoder, CodeTask(task="Write the second note.")),
            ],
            limit=1,
        )
        kept = await ctx.gather(
            [
                ctx.call(
                    ClioCoder,
                    CodeTask(task="Write the refused note."),
                    model="no-such-account/model",
                ),
                ctx.call(
                    ClioCoder,
                    CodeTask(task="Write the baseless note.", base_ref="no-such-branch"),
                ),
                ctx.call(ClioCoder, CodeTask(task="Write the kept note.")),
            ],
            return_exceptions=True,
        )
        try:
            await ctx.gather(
                [
                    ctx.call(Weather, "Atlantis forecast"),
                    ctx.call(ClioCoder, CodeTask(task="Write the settled note.")),
                ]
            )
        except GatherFailed as error:
            failed = error.results
        rounds = {
            "both": both,
            "mixed": mixed,
            "in_turn": in_turn,
            "kept": kept,
            "failed": failed,
        }
        return {
            "answer": json.dumps({name: [told(r) for r in row] for name, row in rounds.items()})
        }
'''


def _install_round(clio: Clio, root: Path) -> None:
    """Trust a plugin that carries the flow, as a person installs one."""
    namespace = root / "ai.iowarp.clio"
    (namespace / "flows").mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "peer-round",
                "version": "1.0.0",
                "description": "Ask several peers at once",
            }
        ),
        encoding="utf-8",
    )
    (namespace / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("peer-round")\n', encoding="utf-8"
    )
    (namespace / "flows" / "peer_round.py").write_text(FLOW, encoding="utf-8")
    installed = clio.post("/v1/plugins/marketplaces", {"source": str(root)})
    trusted = clio.post(f"/v1/plugins/marketplaces/{installed['marketplace']}/trust")
    assert "peer-round" in trusted["plugins"], trusted["diagnostics"]


@pytest.fixture
def own_clio(
    own_clio: Callable[..., Clio],
    weather: Weather,  # noqa: F811
) -> Callable[..., Clio]:
    """The coder's server, whose operator has also bound the weather agent."""

    def make() -> Clio:
        clio = own_clio(extra_env={"CLIO_PEER_WEATHER": weather.token})
        config = clio.home / "config" / "config.yaml"
        config.parent.mkdir(exist_ok=True)
        config.write_text(
            f"peers:\n  weather:\n    card: {weather.url}/.well-known/agent-card.json\n"
            "    auth:\n      bearer_env: CLIO_PEER_WEATHER\n",
            encoding="utf-8",
        )
        return clio

    return make


def _writes(note: str, delay_s: float = 0) -> list[dict[str, Any]]:
    """The coder writes ``note.txt`` in its own checkout and says so; ``delay_s`` holds it."""
    user = f"write the {note} note"
    write = {"name": "write_file", "arguments": {"path": "note.txt", "content": f"{note}\n"}}
    return [
        {"when": {"user": user, "step": 0}, "reply": {"calls": [write], "delay_s": delay_s}},
        {"when": {"user": user, "after_tool": "write_file"}, "reply": {"text": f"{note} done"}},
    ]


def _check_note(clio: Clio, row: dict[str, Any], note: str) -> dict[str, Any]:
    """The typed report is of the call's own session, and its checkout holds only its note."""
    report: dict[str, Any] = row["report"]
    assert report["session_id"] == row["session"] and note in report["reply"], report
    assert report["files_total"] == 1 and f"+{note}\n" in report["diff"], report
    checkout = Path(report["worktree_path"])
    assert (checkout / "note.txt").read_text(encoding="utf-8") == f"{note}\n"
    assert Path(report["repo_root"]).samefile(clio.workspace)
    assert not checkout.samefile(clio.workspace)
    return report


# One flow run starts eight coder sessions, two of them one after the other.
@pytest.mark.timeout(600)
def test_a_flow_gathers_peers(
    coding_server: Clio,  # noqa: F811
    weather: Weather,  # noqa: F811
    tmp_path: Path,
) -> None:
    clio = coding_server
    _install_weather(clio, tmp_path / "station-forecast")
    _install_round(clio, tmp_path / "peer-round")
    forecast = weather.rpc

    def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "message/send" and "Atlantis" in params["message"]["parts"][0]["text"]:
            raise ValueError("No such city")
        return forecast(method, params)

    weather.rpc = rpc  # type: ignore[method-assign]
    # Two turns are held open, so that whether they overlap does not depend on the machine.
    notes = ["weather", "first", "second", "kept", "settled"]
    held = [*_writes("parser", 5), *_writes("export", 5)]
    clio.model.play([*held, *(rule for note in notes for rule in _writes(note))])

    class Desk(StandardAgent):
        plugins = [coding, "station-forecast", "peer-round"]
        flow = "peer-round"

    target = Remote(clio.url, token=clio.token)
    try:
        with Desk(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as desk:
            run = desk.run("Ask the peers.", timeout=400)
        assert run.completed, f"{run.error}{clio.explain()}"
        rounds: dict[str, list[dict[str, Any]]] = json.loads(run.text)
        rows = clio.get(f"/v1/sessions/{run.session_id}/tasks/query?kind=Subagent")["tasks"]
        tasks = {row["handle"]: row for row in rows}
        messages = shared_client(target).messages
        answering = {
            handle: next(
                m.created_at
                for m in messages.list(task["owner"]["session_id"])
                if m.role == "assistant"
            )
            for handle, task in tasks.items()
        }
    finally:
        shared_client(target).close()
    assert all(task["terminal_at"] for task in rows), rows  # the flow left nothing running

    def ended(row: dict[str, Any]) -> str:
        return str(tasks[row["handle"]]["terminal_at"])

    # Two coders at once: each in its own session, checkout and branch of one repository.
    parser, export = rounds["both"]
    reports = [_check_note(clio, parser, "parser"), _check_note(clio, export, "export")]
    for key in ("session_id", "worktree_path", "branch"):
        assert reports[0][key] != reports[1][key], reports
    # Both turns had begun to answer before either ended.
    began = [answering[row["handle"]] for row in (parser, export)]
    assert max(began) < min(ended(parser), ended(export)), (began, rows)

    # A typed report from one peer beside text from another.
    coder, station = rounds["mixed"]
    _check_note(clio, coder, "weather")
    assert station["reply"] == weather.forecast and "report" not in station

    # limit=1: the second call is accepted only once the first has ended.
    first, second = rounds["in_turn"]
    _check_note(clio, first, "first")
    _check_note(clio, second, "second")
    assert ended(first) <= tasks[second["handle"]]["created_at"], rows

    # return_exceptions=True: a refused start and a failed task stand beside the result.
    refused, baseless, kept = rounds["kept"]
    assert refused["reason"] == "call_refused" and not refused["handle"]
    assert "no-such-account/model" in refused["message"], refused
    assert baseless["reason"] == "call_failed" and "no-such-branch" in baseless["message"]
    assert tasks[baseless["handle"]]["status"] == "failed"
    _check_note(clio, kept, "kept")

    # Without it GatherFailed is raised, after the other call has finished its work.
    lost, settled = rounds["failed"]
    assert lost["reason"] == "call_failed" and "No such city" in lost["message"], lost
    _check_note(clio, settled, "settled")
    assert tasks[settled["handle"]]["status"] == "completed"
