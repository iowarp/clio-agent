"""Delegate a forecast through a trusted plugin, not a coding session or a local model."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from conftest import MODEL_ID, Clio, assert_peer_idle_order, tool_turn, wait_for

from clio import A2aExternalAgent, Agent, LMStudio, Status
from clio.deploy import Remote, shared_client

pytestmark = pytest.mark.e2e


class Weather:
    """A loopback A2A service that owns the task and context IDs it returns."""

    def __init__(self) -> None:
        self.url = ""
        self.token = uuid4().hex
        self.cards = 0
        self.messages: list[dict[str, Any]] = []
        self.tasks: dict[str, str] = {}
        self.cancelled: list[str] = []
        self.forecast = f"Rain at station {uuid4().hex}"
        #: Name task states as protocol 1.0 does (``TASK_STATE_COMPLETED``).
        self.protocol_1_0 = False

    def status(self, state: str, **more: Any) -> dict[str, Any]:
        if self.protocol_1_0:
            state = "TASK_STATE_" + state.replace("-", "_").upper()
        return {"state": state, **more}

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "tasks/get":
            task = params["id"]
            return {
                "kind": "task",
                "id": task,
                "contextId": self.tasks.pop(task),
                "status": self.status("completed"),
                "artifacts": [
                    {"artifactId": "forecast", "parts": [{"kind": "text", "text": self.forecast}]}
                ],
            }
        if method == "tasks/cancel":
            task = params["id"]
            context = self.tasks.pop(task)
            self.cancelled.append(task)
            return {
                "kind": "task",
                "id": task,
                "contextId": context,
                "status": self.status("canceled"),
            }
        if method != "message/send":
            raise ValueError(method)
        message = params["message"]
        self.messages.append(message)
        if message["parts"][0]["text"] == "Oslo forecast":
            return {
                "kind": "message",
                "role": "agent",
                "messageId": uuid4().hex,
                "contextId": message["contextId"],
                "parts": [{"kind": "text", "text": self.forecast}],
            }
        if "taskId" in message:
            task = message["taskId"]
            context = self.tasks[task]
            if message["contextId"] != context or "Oslo" not in message["parts"][0]["text"]:
                raise ValueError("Continuation lost the peer context or the requested location")
            return {
                "kind": "task",
                "id": task,
                "contextId": context,
                "status": self.status("working"),
            }
        task, context = uuid4().hex, uuid4().hex
        self.tasks[task] = context
        return {
            "kind": "task",
            "id": task,
            "contextId": context,
            "status": self.status(
                "input-required",
                message={
                    "kind": "message",
                    "role": "agent",
                    "messageId": uuid4().hex,
                    "parts": [{"kind": "text", "text": "Which city?"}],
                },
            ),
        }


@pytest.fixture
def weather() -> Iterator[Weather]:
    peer = Weather()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if (
                self.path != "/.well-known/agent-card.json"
                or self.headers.get("Authorization") != f"Bearer {peer.token}"
            ):
                self.send_error(404)
                return
            peer.cards += 1
            self.reply(
                {
                    "name": "Weather station",
                    "description": "City forecast",
                    "version": "1.0.0",
                    "url": peer.url + "/rpc",
                    "protocolVersion": "0.3.0",
                    "capabilities": {"streaming": False},
                    "defaultInputModes": ["text/plain"],
                    "defaultOutputModes": ["text/plain"],
                    "skills": [
                        {
                            "id": "forecast",
                            "name": "Forecast",
                            "description": "Rain forecast",
                            "tags": ["rain"],
                        }
                    ],
                }
            )

        def do_POST(self) -> None:
            if self.path != "/rpc" or self.headers.get("Authorization") != f"Bearer {peer.token}":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            response = {"jsonrpc": "2.0", "id": request["id"]}
            try:
                response["result"] = peer.rpc(request["method"], request["params"])
            except (KeyError, ValueError) as exc:
                response["error"] = {"code": -32602, "message": str(exc)}
            self.reply(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        peer.url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield peer
        finally:
            server.shutdown()
            thread.join()


def _install_weather(clio: Clio, root: Path) -> None:
    """Discover the Python declaration only after trust, with a separate operator binding."""
    namespace = root / "ai.iowarp.clio"
    (namespace / "peers").mkdir(parents=True)
    (namespace / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("station-forecast")\n', encoding="utf-8"
    )
    declaration = (
        "from clio import A2aExternalAgent\n"
        "class Weather(A2aExternalAgent):\n"
        "    id = 'weather'\n"
        "    plugins = ['station-forecast']\n"
        "    title = 'Weather'\n"
        "    subagent = 'weather'\n"
        "    required_skills = ('forecast',)\n"
        "    description = 'Weather forecast'\n"
    )
    (namespace / "peers" / "weather.py").write_text(declaration, encoding="utf-8")
    (namespace / "flows").mkdir()
    (namespace / "flows" / "forecast.py").write_text(
        declaration + "from clio import Flow\n"
        "class ForecastFlow(Flow):\n"
        "    id = 'forecast-flow'\n"
        "    async def forward(self, task, ctx):\n"
        "        result = await ctx.call(Weather, 'Oslo forecast')\n"
        "        return {'answer': result.handle + ': ' + result.reply}\n",
        encoding="utf-8",
    )
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "station-forecast",
                "version": "1.0.0",
                "description": "Weather forecast",
            }
        ),
        encoding="utf-8",
    )
    installed = clio.post("/v1/plugins/marketplaces", {"source": str(root)})
    assert not installed["trusted"]
    assert not any(row["id"] == "weather" for row in clio.get("/v1/external-agents")["agents"])
    trusted = clio.post(f"/v1/plugins/marketplaces/{installed['marketplace']}/trust")
    assert "station-forecast" in trusted["plugins"], trusted["diagnostics"]


@pytest.fixture
def weather_server(own_clio: Callable[..., Clio], tmp_path: Path, weather: Weather) -> Clio:
    clio = own_clio(extra_env={"CLIO_PEER_WEATHER": weather.token})
    config = clio.home / "config" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        f"peers:\n  weather:\n    card: {weather.url}/.well-known/agent-card.json\n"
        "    auth:\n      bearer_env: CLIO_PEER_WEATHER\n",
        encoding="utf-8",
    )
    clio.start()
    _install_weather(clio, tmp_path / "station-forecast")
    assert not weather.cards
    agents = clio.get("/v1/external-agents")["agents"]
    assert weather.token not in json.dumps(agents)
    station = next(row for row in agents if row["id"] == "weather")
    assert station["plugin_id"] == "station-forecast"
    assert station["available"] and station["agent_card"]["skills"][0]["id"] == "forecast"
    assert weather.cards
    return clio


# Two real server starts exercise durable continuation, not just an in-memory adapter.
@pytest.mark.timeout(900)
def test_weather_task(weather_server: Clio, weather: Weather) -> None:
    clio = weather_server
    clio.model.play(
        tool_turn(
            "rain forecast",
            "spawn_agent_task",
            {"agent": "weather", "task": "Get the rain forecast."},
            say="Checking the weather.",
            then="Request sent.",
        )
    )

    def delegate() -> tuple[str, str, str]:
        with clio.client() as client:
            parent = client.sessions.create(
                model=f"lm_studio/{MODEL_ID}", approval_mode="bypass"
            ).id
            response = httpx.patch(
                f"{clio.url}/v1/sessions/{parent}/agent",
                headers={"Authorization": f"Bearer {clio.token}"},
                json={"add": ["delegation", "station-forecast"]},
                timeout=30,
            )
            response.raise_for_status()
            client.messages.post(parent, "Get a rain forecast.")
            try:
                tasks = wait_for(
                    lambda: clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"],
                    90,
                    "a weather task",
                )
            except pytest.fail.Exception:
                print("Parent:", client.sessions.get(parent).status)
                print("Messages:", client.messages.list(parent))
                print("Permissions:", client.permissions.list(session_id=parent, status="pending"))
                print(clio.explain())
                raise
            (task,) = tasks
            child = task["child_session_id"]
            wait_for(
                lambda: (
                    any(
                        m.role == "assistant" and "Which city?" in m.text()
                        for m in client.messages.list(child)
                    )
                    and client.sessions.get(child).status == "idle"
                ),
                60,
                "the peer's question",
            )
            assert len(weather.tasks) == 1
            assert "rain forecast" in weather.messages[-1]["parts"][0]["text"]
            assert "taskId" not in weather.messages[-1]
            assert_peer_idle_order(client, child, task["task_id"])
            return parent, child, task["task_id"]

    parent, child, handle = delegate()
    task_id, context_id = next(iter(weather.tasks.items()))
    refusal = clio.post(f"/v1/sessions/{child}/external-agent/steer", {"text": "Change city"})
    assert not refusal["accepted"] and refusal["reason"] == "a2a_steer_unsupported"
    assert len(weather.messages) == 1
    clio.stop()
    clio.start()
    with clio.client() as client:
        binding = client.sessions.get(child).metadata["external_agent"]
        assert binding["a2a_context_id"] == context_id
        assert binding["a2a_active_task_id"] == task_id
        active = client.tasks.query(parent, kind="Subagent", active=True)
        assert len(active) == 1, clio.get(f"/v1/agent-tasks/{handle}")
        (waiting,) = active
        assert waiting.handle == handle and waiting.activity == "waiting_for_input"
        assert client.tasks.result(parent, handle)["pending"]
        client.messages.post(child, "Oslo")
        endpoint = f"/v1/agent-tasks/{handle}"
        terminal = {"completed", "failed", "cancelled"}
        try:
            wait_for(
                lambda: clio.get(endpoint)["status"] in terminal,
                60,
                "forecast",
            )
        except pytest.fail.Exception:
            print("Session:", client.sessions.get(child).status)
            print("Messages:", client.messages.list(child))
            print("Task:", clio.get(endpoint))
            lines = clio.log_path().read_text(encoding="utf-8", errors="replace").splitlines()
            print(
                "\n".join(
                    line
                    for line in lines
                    if " HTTP/1.1" not in line and "session_warmup" not in line
                )[-20000:]
            )
            raise
        assert clio.get(endpoint)["status"] == "completed", client.messages.list(child)
        assert any(weather.forecast in m.text() for m in client.messages.list(child))
    assert len(weather.messages) == 2
    assert (
        weather.messages[1]["taskId"] == task_id and weather.messages[1]["contextId"] == context_id
    )
    report = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")["result"]
    assert weather.forecast in json.dumps(report) and child in json.dumps(report)

    parent, child, handle = delegate()
    pending = next(iter(weather.tasks))
    mismatch = clio.post(
        f"/v1/sessions/{parent}/async-tasks/cancel",
        {"tasks": [handle], "expected_turns": {handle: 2}},
    )
    assert mismatch == {"results": [], "errors": [{"handle": handle, "error": "stale_task_turn"}]}
    assert pending in weather.tasks and not weather.cancelled
    cancelled = clio.post(f"/v1/sessions/{parent}/tasks/cancel", {"tasks": [handle]})
    assert not cancelled["errors"] and weather.cancelled == [pending]
    wait_for(
        lambda: clio.get(f"/v1/agent-tasks/{handle}")["status"] == "cancelled", 30, "cancellation"
    )
    assert not weather.tasks and len(weather.messages) == 3


# Exercise SDK streaming and a trusted flow on a real server without model inference.
@pytest.mark.timeout(420)
def test_weather_sdk(weather_server: Clio, weather: Weather) -> None:
    clio = weather_server

    class Forecast(A2aExternalAgent):
        id = "weather"
        plugins = ["station-forecast"]
        subagent = "weather"
        required_skills = ("forecast",)

    class Desk(Agent):
        plugins = ["station-forecast"]
        flow = "forecast-flow"

    target = Remote(clio.url, token=clio.token)
    clio.model.play([])
    before = len(clio.model.requests())
    try:
        with Forecast(on=target, workspace=clio.workspace, banner=False).session() as chat:
            result = chat.stream("Oslo forecast", timeout=60).finish()
            assert result.completed and weather.forecast in result.text, result.error
            assert chat.session.metadata["external_agent"]["id"] == "weather"
            assert len(weather.messages) == 1
        with Desk(
            on=target, workspace=clio.workspace, model=LMStudio(MODEL_ID), banner=False
        ) as desk:
            result = desk.run("Give the city forecast", timeout=90)
            assert result.completed and weather.forecast in result.text, result.error
            (child_task,) = clio.get(f"/v1/sessions/{result.session_id}/agent-tasks")["tasks"]
            assert child_task["task_id"] in result.text
            assert len(weather.messages) == 2 and len(clio.model.requests()) == before
        with Forecast(on=target, workspace=clio.workspace, banner=False).session() as chat:
            weather.protocol_1_0 = True
            question = chat.stream("Get a forecast", timeout=60).finish()
            assert question.status == Status.input_required and not question.completed
            assert question.error is None and "Which city?" in question.text
            task_id, context_id = next(iter(weather.tasks.items()))
            answer = chat.run("Oslo", timeout=60)
            assert answer.completed and weather.forecast in answer.text
            assert weather.messages[-1]["taskId"] == task_id
            assert weather.messages[-1]["contextId"] == context_id
            assert not weather.tasks and len(clio.model.requests()) == before
    finally:
        shared_client(target).close()
