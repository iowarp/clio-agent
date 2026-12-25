import json
import sys
from pathlib import Path


def send(**frame):
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


async def context(server):
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    assert server["type"] == "http" and server["name"] == "clio-bridge"
    headers = {item["name"]: item["value"] for item in server["headers"]}
    async with Client(StreamableHttpTransport(url=server["url"], headers=headers)) as client:
        result = await client.call_tool("clio_workspace_context", {})
        assert result.data["available"] and result.data["workspace"]["id"] == "ws_default"
        return result.data["session_id"]


if __name__ == "__main__":
    import asyncio

    for line in sys.stdin:
        frame = json.loads(line)
        method = frame.get("method")
        if method == "initialize":
            caps = {"mcpCapabilities": {"http": True}}
            send(id=frame["id"], result={"protocolVersion": 1, "agentCapabilities": caps})
        elif method == "session/new":
            (server,) = frame["params"]["mcpServers"]
            send(id=frame["id"], result={"sessionId": "bridge-receipt"})
        elif method == "session/prompt":
            sid = asyncio.run(context(server))
            update = {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": sid},
            }
            send(method="session/update", params={"sessionId": "bridge-receipt", "update": update})
            send(id=frame["id"], result={"stopReason": "end_turn"})
    sys.exit(0)


import httpx
import pytest
from conftest import MODEL_ID, tool_parts, tool_turn, wait_for
from test_external_agent import weather, weather_server


@pytest.mark.timeout(600)
def test_settled_identity(weather_server, weather):
    server = weather_server
    server.model.play(
        tool_turn(
            "forecast receipt",
            "spawn_agent_task",
            {"agent": "weather", "task": "Get the rain forecast."},
            say="Getting weather.",
            then="Sent.",
        ),
        default={"text": "Received."},
    )
    with server.client() as client:
        parent = client.sessions.create(model=f"lm_studio/{MODEL_ID}", approval_mode="bypass").id
        httpx.patch(
            server.url + f"/v1/sessions/{parent}/agent",
            headers=server._headers(),
            json={"add": ["delegation", "station-forecast"]},
            timeout=30,
        ).raise_for_status()
        client.messages.post(parent, "Get the forecast receipt.")
        endpoint = f"/v1/sessions/{parent}/agent-tasks"
        (task,) = wait_for(lambda: server.get(endpoint)["tasks"], 90, "weather delegation")
        handle, child = task["task_id"], task["child_session_id"]
        wait_for(
            lambda: any("Which city?" in m.text() for m in client.messages.list(child))
            and client.sessions.get(child).status == "idle",
            60,
            "weather question",
        )
        (remote,) = weather.tasks.items()
        client.messages.post(child, "Oslo")
        wait_for(
            lambda: server.get(f"/v1/agent-tasks/{handle}")["status"] == "completed",
            90,
            "settlement",
        )
        wait_for(lambda: client.sessions.get(parent).status == "idle", 60, "settled parent")
        before = client.tasks.result(parent, handle)
        assert not before["pending"] and weather.forecast in json.dumps(before["result"])
        assert child in json.dumps(before["result"])
    server.stop()
    server.start()
    wait_for(
        lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"], 90, "configured agent"
    )
    with server.client() as client:
        (restored,) = server.get(endpoint)["tasks"]
        assert restored["task_id"] == handle and restored["child_session_id"] == child
        after = client.tasks.result(parent, handle)
        assert not after["pending"] and after["status"] == before["status"]
        assert after["result"] == before["result"]
        server.model.play(
            tool_turn(
                "retrieve the stored result",
                "get_task_result",
                {"handle": handle},
                say="Reading.",
                then="Retrieved: {{tool_result}}",
            ),
            default={"text": "Received."},
        )
        client.messages.post(parent, "Retrieve the stored result.")
        wait_for(
            lambda: any(
                p.type == "tool_result"
                for p in tool_parts(client.messages.list(parent), "get_task_result")
            ),
            90,
            "parent read",
        )
        wait_for(lambda: client.sessions.get(parent).status == "idle", 60, "parent response")
        (part,) = [
            p
            for p in tool_parts(client.messages.list(parent), "get_task_result")
            if p.type == "tool_result"
        ]
        (body,) = server.get(f"/v1/sessions/{parent}/tools?ids={part.call_id}")["tools"]
        assert body["state"] == "succeeded" and body["session_id"] == parent
        assert all(value in json.dumps(body["output"]) for value in (handle, weather.forecast))
        assert len(weather.messages) == 2 and not weather.tasks
        assert (weather.messages[1]["taskId"], weather.messages[1]["contextId"]) == remote
        print(
            "SETTLED parent, child, handle, result equal after restart; no redispatch",
            parent,
            child,
            handle,
        )


@pytest.mark.timeout(420)
def test_generic_mcp(own_clio, tmp_path):
    server = own_clio()
    server.start()
    root = tmp_path / "context-peer"
    ns = root / "ai.iowarp.clio"
    (ns / "peers").mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "context-peer",
                "version": "1.0.0",
                "description": "Read scoped context",
            }
        ),
        encoding="utf-8",
    )
    (ns / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("context-peer")\n', encoding="utf-8"
    )
    (ns / "peers" / "context.py").write_text(
        "from clio import AcpExternalAgent\nclass ContextPeer(AcpExternalAgent):\n"
        "    id = 'context-peer'\n    mcp_bridge = True\n"
        f"    command = {sys.executable!r}\n    args = ('-I', '-B', {str(Path(__file__).resolve())!r})\n",
        encoding="utf-8",
    )
    market = server.post("/v1/plugins/marketplaces", {"source": str(root)})["marketplace"]
    trusted = server.post(f"/v1/plugins/marketplaces/{market}/trust")
    assert "context-peer" in trusted["plugins"], trusted["diagnostics"]
    url = "/v1/external-agents/context-peer"
    availability = server.get(url + "/availability")["availability"]
    if not availability["available"]:
        assert availability["reason"] == "peer_services_isolated", availability
        with pytest.raises(httpx.HTTPStatusError) as refused:
            server.post(url + "/sessions", {"workspace_id": "ws_default"})
        assert "peer_services_isolated" in refused.value.response.text
        print("GENERIC HTTP MCP BLOCKED by active host policy: peer_services_isolated")
        return
    sid = server.post(url + "/sessions", {"workspace_id": "ws_default"})["session"]["id"]
    with server.client() as client:
        client.messages.post(sid, "Read context.")
        (answer,) = wait_for(
            lambda: [
                m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason
            ],
            90,
            "MCP receipt",
        )
        assert answer.text().strip() == sid, answer.error_info
        print("GENERIC HTTP MCP workspace and session confirmed", sid)
