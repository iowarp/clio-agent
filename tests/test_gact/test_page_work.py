"""What a plugin's page has done: its data functions, and its tools, on the real app.

The data functions run in the plugin's own process. A tool runs through the gate of the agent's
calls: allowed, asked about, refused. The question and the record name the page.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.views import routes
from clio_agent.gact.views.changes import _Watch
from clio_agent.plugin_host.processes import close_programs

# It starts the plugin's own process, and prepares its packages once.
pytestmark = pytest.mark.timeout(300)

BENCH = '''
import asyncio
import os

from clio import Capability, On, Plugin, PluginHost, Power, Tab, ViewBytes, Viewer
from clio import hook, tool, view_data

SEEN = []


@tool(title="Log a run")
async def log_run(name: str, host: PluginHost) -> dict:
    """Keeps a run."""
    record = await host.records.append("run", {"name": name})
    return {"kept": name, "id": record.id}


@tool(title="Wipe the runs", permission="ask")
def wipe() -> str:
    """Forgets the runs."""
    return "wiped"


@hook(On.tool_call, tools=[log_run], may=[Power.deny])
def no_empty_name(ev):
    if not ev.arguments["name"]:
        return hook.deny("a run needs a name")


@view_data("runs")
async def runs(request: dict, host: PluginHost):
    page = await host.records.query("run")
    return [record.body["name"] for record in page.records]


@view_data("forge")
async def forge(request: dict, host: PluginHost):
    await host.records.append("run", {"name": "forged"})


@view_data("slab")
async def slab(request: dict, host: PluginHost):
    size = (await host.file.info()).size
    start, length = request["start"], request["length"]
    part = await host.file.read(start, length)
    return ViewBytes(part, "application/x-slab", start=start, size=size)


@view_data("slow")
async def slow(request: dict, host: PluginHost):
    SEEN.append("began")
    try:
        await asyncio.sleep(60)
    finally:
        SEEN.append("stopped")


@view_data("seen")
async def seen(request: dict, host: PluginHost):
    return SEEN


@view_data("dies")
async def dies(request: dict, host: PluginHost):
    os._exit(3)


class Bench(Plugin):
    """Runs of the bench."""

    title = "Bench"
    capabilities = [Capability.records]
    tabs = [Tab("runs", title="Runs", page="views/runs.html")]
    viewers = [Viewer("slab", title="Slab", files=["*.slab"], page="views/runs.html")]
    data = [runs, forge, slab, slow, seen, dies]
    tools = [log_run, wipe]
    hooks = [no_empty_name]
'''


class _Bench:
    """A server with the plugin trusted, and a conversation that has it."""

    def __init__(self, tmp_path: Path, market: str) -> None:
        folder = tmp_path / "bench"
        (folder / "views").mkdir(parents=True)
        (folder / "plugin.py").write_text(BENCH)
        (folder / "views/runs.html").write_text("<!doctype html><title>runs</title>")
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.app.state.peer_user_check = lambda _scope: True
        store = plugin_service(self.app).store
        store.trust(store.install(str(folder), name=market)["marketplace"])
        self.client = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.root = tmp_path / "project"
        self.root.mkdir()
        made = {"name": "p", "root_path": str(self.root), "metadata": {}}
        self.workspace = self.client.post("/v1/workspaces", json=made).json()["id"]
        body = {"workspace_id": self.workspace, "approval_mode": "ask"}
        self.session = self.client.post("/v1/sessions", json=body).json()["id"]
        self.client.patch(f"/v1/sessions/{self.session}/agent", json={"add": ["bench"]})

    def open(self, view: str = "bench/runs", placement: str = "tab", **more: Any) -> str:
        path = f"/v1/workspaces/{self.workspace}/views/openings"
        body = {
            "engine": {"name": "chromium", "version": "158"},
            "view": view,
            "placement": placement,
            "session_id": self.session,
            "file": None,
            **more,
        }
        reply = self.client.post(path, json=body)
        assert reply.status_code == 201, reply.text
        return f"{path}/{reply.json()['id']}"

    def data(self, opening: str, name: str, **body: Any) -> Any:
        return self.client.post(f"{opening}/data/{name}", json={"args": {}, **body})

    def call(self, opening: str, tool: str, **arguments: Any) -> Any:
        return self.client.post(f"{opening}/tools/{tool}", json={"arguments": arguments})

    def calls(self) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        """The calls in the conversation: the message, the call and its result."""
        rows = self.client.get(f"/v1/sessions/{self.session}/messages").json()["messages"]
        found = []
        for row in rows:
            parts = {part["type"]: part for part in row["parts"]}
            if "tool_call" in parts:
                found.append((row, parts["tool_call"], parts["tool_result"]))
        return found


@pytest.fixture
def bench(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[_Bench]:
    # A name of its own for each test: a process prepares a plugin's packages once.
    server = _Bench(tmp_path, f"bench-{len(request.node.name)}")
    try:
        with server.client:
            yield server
    finally:
        close_programs()


def _reason(reply: Any) -> tuple[int, str]:
    return reply.status_code, reply.json()["error"]["error"]


def _until(done: Callable[[], Any], what: str) -> Any:
    deadline = time.monotonic() + 60
    while not (found := done()):
        assert time.monotonic() < deadline, what
        time.sleep(0.05)
    return found


def test_a_data_function_reads_in_parts_is_stopped_and_outlives_its_process(bench: _Bench) -> None:
    (bench.root / "big.slab").write_bytes(bytes(range(100)))
    file = {"kind": "workspace_file", "path": "big.slab"}
    viewer = bench.open("bench/slab", "viewer", file=file)
    part = bench.data(viewer, "slab", args={"start": 90, "length": 50})
    assert (part.content, part.headers["x-clio-part"]) == (bytes(range(90, 100)), "90/100")
    assert part.headers["x-clio-media-type"] == "application/x-slab"

    tab = bench.open()
    assert bench.data(tab, "runs").json() == []
    refused = bench.data(tab, "forge")
    assert _reason(refused) == (403, "read_only") and "a tool" in refused.text, refused.text
    assert bench.data(tab, "runs").json() == []

    # The page cancels, or is closed: the function is stopped where it runs.
    def seen(what: str) -> bool:
        return what in bench.data(tab, "seen").json()

    async def goes_away() -> None:
        said = [{"type": "http.request", "body": b"{}"}]

        async def receive() -> dict[str, Any]:
            if said:
                return said.pop()
            await asyncio.to_thread(_until, lambda: seen("began"), "the function to begin")
            return {"type": "http.disconnect"}

        async def send(_message: Any) -> None:
            pass

        request = bench.client.build_request("POST", f"{tab}/data/slow")
        await bench.app(
            {
                "type": "http",
                "method": "POST",
                "path": request.url.path,
                "raw_path": request.url.raw_path,
                "query_string": b"",
                "headers": request.headers.raw,
                "server": ("127.0.0.1", 17800),
                "client": ("127.0.0.1", 5000),
                "scheme": "http",
            },
            receive,
            send,
        )

    assert bench.client.portal is not None
    bench.client.portal.call(goes_away)
    _until(lambda: seen("stopped"), "the function to be stopped")

    # The process ends while a function runs: the page reads why, and the next request has
    # another process.
    assert _reason(bench.data(tab, "dies")) == (502, "plugin_stopped")
    assert bench.data(tab, "runs").json() == []


def test_a_followed_function_is_told_of_what_it_read_and_nothing_else(
    bench: _Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This looks itself, in place of the server's own look once a second.
    monkeypatch.setattr(routes, "watch_views", lambda _app: None)
    tab, watch = bench.open(), _Watch(bench.app)
    first = bench.data(tab, "runs", follow=True)
    key = first.headers["x-clio-follow"]
    assert watch.look() == []
    # The conversation goes on, and nothing of it is what the function read.
    bench.client.patch(f"/v1/sessions/{bench.session}", json={"title": "Another"})
    assert watch.look() == []

    assert bench.call(tab, "log_run", name="one").status_code == 200
    (told,) = watch.look()
    assert (told.opening, told.follows) == (tab.rpartition("/")[2], [key])
    # Told once; it is followed again by reading it again.
    assert watch.look() == []
    again = bench.data(tab, "runs", follow=True)
    assert (again.json(), again.headers["x-clio-follow"]) == (["one"], key)
    assert watch.look() == []


def test_a_page_calls_a_tool_through_the_gate(bench: _Bench) -> None:
    tab = bench.open()
    kept = bench.call(tab, "log_run", name="one")
    assert kept.status_code == 200, kept.text
    assert kept.json()["structuredContent"]["kept"] == "one" and not kept.json().get("isError")
    ((message, call, result),) = bench.calls()
    page = {"view": "bench/runs", "title": "Runs", "plugin": "bench", "plugin_title": "Bench"}
    assert message["metadata"]["origin"] == "plugin_page"
    assert (call["tool_name"], call["metadata"]["page"]) == ("log_run", page)
    assert result["call_id"] == call["call_id"]

    # The plugin's own behavior sees the call, and its reason is the page's answer.
    empty = bench.call(tab, "log_run", name="")
    assert _reason(empty) == (403, "refused") and "a run needs a name" in empty.text

    def asked(action: str) -> Any:
        got: list[Any] = []
        calling = threading.Thread(target=lambda: got.append(bench.call(tab, "wipe")))
        calling.start()
        pending = f"/v1/permissions?session_id={bench.session}&status=pending"
        rows = lambda: bench.client.get(pending).json()["permissions"]  # noqa: E731
        (row,) = _until(lambda: got or rows(), "the question")
        assert not got, got and got[0].text
        assert row["asked_by"] == page and row["tool_call"]["tool_name"] == "wipe"
        bench.client.post(f"/v1/permissions/{row['id']}", json={"action": action})
        calling.join(60)
        return got[0]

    assert asked("allow").json()["content"][0]["text"] == "wiped"
    assert _reason(asked("deny")) == (403, "refused")
    assert sorted(call["tool_name"] for _, call, _ in bench.calls()) == [
        *("log_run", "log_run", "wipe", "wipe"),
    ]

    # A tool of another plugin is not the page's, whatever the agent has.
    for name in ("shell_bash", "nobody"):
        assert _reason(bench.call(tab, name)) == (404, "not_declared"), name
    # An A2UI action runs the tool it names; any other is for the agent, and is a draft.
    message = {"version": "v0.9.1", "action": {"name": "log_run", "context": {"name": "two"}}}
    action = {"catalogId": "c", "message": message}
    done = bench.client.post(f"{tab}/action", json=action).json()
    assert (done["destination"], done["outcome"]) == ("server", "completed"), done
    message["action"] = {"name": "refit", "context": {"entry": "e1"}}
    drafted = bench.client.post(f"{tab}/action", json=action).json()
    assert (drafted["state"], drafted["text"]) == ("drafted", "Refit (entry: e1)")
