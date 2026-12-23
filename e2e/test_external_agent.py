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
from conftest import Clio, tool_turn, wait_for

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

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "tasks/get":
            task = params["id"]
            return {
                "kind": "task",
                "id": task,
                "contextId": self.tasks.pop(task),
                "status": {"state": "completed"},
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
                "status": {"state": "canceled"},
            }
        if method != "message/send":
            raise ValueError(method)
        message = params["message"]
        self.messages.append(message)
        if "taskId" in message:
            task = message["taskId"]
            context = self.tasks[task]
            if message["contextId"] != context or "Oslo" not in message["parts"][0]["text"]:
                raise ValueError("Continuation lost the peer context or the requested location")
            return {
                "kind": "task",
                "id": task,
                "contextId": context,
                "status": {"state": "working"},
            }
        task, context = uuid4().hex, uuid4().hex
        self.tasks[task] = context
        return {
            "kind": "task",
            "id": task,
            "contextId": context,
            "status": {
                "state": "input-required",
                "message": {
                    "kind": "message",
                    "role": "agent",
                    "messageId": uuid4().hex,
                    "parts": [{"kind": "text", "text": "Which city?"}],
                },
            },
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
    """Install the port's manifest representation with a separate operator binding."""
    namespace = root / "ai.iowarp.clio"
    namespace.mkdir(parents=True)
    (namespace / "plugin.py").write_text(
        'from clio_agent.sdk.plugin import Plugin\nplugin = Plugin("weather")\n', encoding="utf-8"
    )
    agent = {
        "id": "weather",
        "title": "Weather",
        "protocol": "a2a",
        "url": "http://127.0.0.1:1",
        "subagent": {"id": "weather", "description": "Weather forecast"},
    }
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "weather",
                "version": "1.0.0",
                "description": "Weather forecast",
                "extensions": {"ai.iowarp.clio": {"external_agent": agent}},
            }
        ),
        encoding="utf-8",
    )
    installed = clio.post("/v1/plugins/marketplaces", {"source": str(root)})
    assert not installed["trusted"]
    assert not any(row["id"] == "weather" for row in clio.get("/v1/external-agents")["agents"])
    trusted = clio.post(f"/v1/plugins/marketplaces/{installed['marketplace']}/trust")
    assert "weather" in trusted["plugins"], trusted["diagnostics"]


# Two real server starts exercise durable continuation, not just an in-memory adapter.
@pytest.mark.timeout(900)
def test_weather_task(own_clio: Callable[..., Clio], tmp_path: Path, weather: Weather) -> None:
    clio = own_clio(extra_env={"CLIO_PEER_WEATHER": weather.token})
    config = clio.home / "config" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        f"peers:\n  weather:\n    card: {weather.url}/.well-known/agent-card.json\n"
        "    auth:\n      bearer_env: CLIO_PEER_WEATHER\n",
        encoding="utf-8",
    )
    clio.start()
    _install_weather(clio, tmp_path / "weather")
    assert not weather.cards
    agents = clio.get("/v1/external-agents")["agents"]
    assert weather.token not in json.dumps(agents)
    station = next(row for row in agents if row["id"] == "weather")
    assert station["available"] and station["agent_card"]["skills"][0]["id"] == "forecast"
    assert weather.cards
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
            parent = client.sessions.create(approval_mode="bypass").id
            response = httpx.patch(
                f"{clio.url}/v1/sessions/{parent}/agent",
                headers={"Authorization": f"Bearer {clio.token}"},
                json={"add": ["delegation", "weather"]},
                timeout=30,
            )
            response.raise_for_status()
            client.messages.post(parent, "Get a rain forecast.")
            tasks = wait_for(
                lambda: clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"],
                90,
                "a weather task",
            )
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
        client.messages.post(child, "Oslo")
        try:
            wait_for(
                lambda: clio.get(f"/v1/agent-tasks/{handle}")["status"]
                in {"completed", "failed", "cancelled"},
                60,
                "forecast",
            )
        except pytest.fail.Exception:
            print("Session:", client.sessions.get(child).status)
            print("Messages:", client.messages.list(child))
            print("Task:", clio.get(f"/v1/agent-tasks/{handle}"))
            lines = clio.log_path().read_text(encoding="utf-8", errors="replace").splitlines()
            print(
                "\n".join(
                    line
                    for line in lines
                    if " HTTP/1.1" not in line and "session_warmup" not in line
                )[-20000:]
            )
            raise
        assert clio.get(f"/v1/agent-tasks/{handle}")["status"] == "completed", client.messages.list(
            child
        )
        assert any(weather.forecast in m.text() for m in client.messages.list(child))
    assert len(weather.messages) == 2
    assert (
        weather.messages[1]["taskId"] == task_id and weather.messages[1]["contextId"] == context_id
    )
    report = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")["result"]
    assert weather.forecast in json.dumps(report) and child in json.dumps(report)

    parent, child, handle = delegate()
    pending = next(iter(weather.tasks))
    cancelled = clio.post(f"/v1/sessions/{parent}/tasks/cancel", {"tasks": [handle]})
    assert not cancelled["errors"] and weather.cancelled == [pending]
    wait_for(
        lambda: clio.get(f"/v1/agent-tasks/{handle}")["status"] == "cancelled", 30, "cancellation"
    )
    assert not weather.tasks and len(weather.messages) == 3
