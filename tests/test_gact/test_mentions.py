"""What a plugin adds to ``@``, on the real app: listed, described, and refused for a plugin the
person did not accept. The functions run in the plugin's own process."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.context_reference_delivery import enrich_with_context_references
from clio_agent.gact.context_references import authorize_context_reference_parts_sync
from clio_agent.gact.types import Message, Part
from clio_agent.plugin_host.processes import close_programs

# It starts the plugin's own process.
pytestmark = pytest.mark.timeout(300)

LAB = '''
from clio import Mention, Plugin, PluginHost, view_data

RUNS = {"r1": "Annealed at 700 K", "r2": "As cast"}


@view_data("find-runs")
async def find_runs(request: dict, host: PluginHost):
    if request["text"] == "broken":
        raise ValueError("the run list is locked")
    return [{"id": key, "title": f"Run {key}", "detail": said}
            for key, said in RUNS.items() if request["text"] in said]


@view_data("describe-run")
async def describe_run(request: dict, host: PluginHost):
    return {"title": f"Run {request['id']}", "text": RUNS[request["id"]], "file": "runs/log.txt"}


@view_data("lines")
async def lines(request: dict, host: PluginHost):
    text = (await host.file.read()).decode()
    return [{"id": f"/{row}"} for row in text.split() if f"/{row}".startswith(request["text"])]


@view_data("line")
async def line(request: dict, host: PluginHost):
    return {"text": f"a word of {(await host.file.info()).name}"}


class Lab(Plugin):
    """Runs of the lab."""

    mentions = [
        Mention("run", title="Runs", titles={"es": "Ejecuciones"}, find=find_runs,
                describe=describe_run),
        Mention("word", title="Words", files=["*.words"], find=lines, describe=line),
    ]
    data = [find_runs, describe_run, lines, line]
'''


def test_what_a_plugin_adds_to_at(tmp_path: Path) -> None:
    folder, project = tmp_path / "lab", tmp_path / "project"
    folder.mkdir()
    (project / "runs").mkdir(parents=True)
    (folder / "plugin.py").write_text(LAB)
    (project / "runs/log.txt").write_text("log")
    (project / "a.words").write_text("entry end")
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    store = plugin_service(app).store
    market = store.install(str(folder), name="bench")["marketplace"]
    client = TestClient(app, base_url="http://127.0.0.1:17800")
    with client:
        try:
            _named(app, client, store, market, project)
        finally:
            close_programs()


def _named(app: Any, client: TestClient, store: Any, market: str, project: Path) -> None:
    made = {"name": "p", "root_path": str(project), "metadata": {}}
    workspace = client.post("/v1/workspaces", json=made).json()["id"]
    session = client.post("/v1/sessions", json={"workspace_id": workspace}).json()["id"]
    where = f"/v1/workspaces/{workspace}"

    def mentions() -> dict[str, dict]:
        reply = client.get(f"{where}/mentions", params={"session_id": session})
        rows = {row["id"]: row for row in reply.json()["mentions"]}
        return {name: row for name, row in rows.items() if name.startswith("lab/")}

    def find(q: str, mention: str = "") -> dict:
        asked = {"q": q, "session_id": session, "mention": mention}
        reply = client.get(f"{where}/references", params=asked)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def picked(kind: str, ref_id: str) -> tuple[Part, str]:
        """The message's part, and what the agent reads, as a sent message has them."""
        part = Part(type="context_ref", ref_kind=kind, ref_id=ref_id, label="mine")
        (kept,) = authorize_context_reference_parts_sync(
            app, app.state.sessions.get(session), [part]
        )
        message = Message(
            id="m", turn_id="", session_id=session, role="user", created_at="", updated_at="",
            parts=[kept], metadata={},
        )  # fmt: skip
        return kept, enrich_with_context_references(app, session, "Why?", message)

    # Nobody accepted it: it names nothing, and nothing of it runs.
    assert mentions() == {}
    assert find("", "lab/run")["degradations"][0]["reason"] == "mention_unknown"
    assert find("a.words::/en")["references"] == []
    with pytest.raises(Exception, match="no plugin 'lab'"):
        picked("plugin_item", "lab/run/r1")

    store.trust(market)
    client.patch(f"/v1/sessions/{session}/agent", json={"add": ["lab"]})
    listed = mentions()
    assert listed["lab/run"]["title"] == "Runs" and listed["lab/word"]["files"] == ["*.words"]

    (row,) = find("cast", "lab/run")["references"]
    assert (row["kind"], row["id"], row["label"]) == ("plugin_item", "lab/run/r2", "Run r2")
    failed = find("broken", "lab/run")
    assert failed["references"] == []
    assert "the run list is locked" in failed["degradations"][0]["detail"]

    kept, read = picked("plugin_item", "lab/run/r1")
    assert kept.label == "Run r1"
    assert "Annealed at 700 K" in read and str(project / "runs/log.txt") in read

    found = find("a.words::/en")["references"]
    assert [row["id"] for row in found] == ["a.words::/entry", "a.words::/end"]
    kept, read = picked("workspace_file", "a.words::/entry")
    assert kept.label == "a.words › /entry" and "a word of a.words" in read
