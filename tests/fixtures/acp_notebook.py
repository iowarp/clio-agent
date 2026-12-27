"""A non-coding notebook peer speaking ACP over its actual stdio pipes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4


def send(**frame: Any) -> None:
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


async def workspace_context(server: dict[str, Any]) -> str:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    assert server["type"] == "http" and server["name"] == "clio-bridge"
    headers = {row["name"]: row["value"] for row in server["headers"]}
    async with Client(StreamableHttpTransport(url=server["url"], headers=headers)) as client:
        result = await client.call_tool("clio_workspace_context", {})
        context = result.structured_content
        assert context is not None and context["available"], context
        return f"{context['workspace']['id']}: {context['session_id']}"


def main() -> None:
    option = {"id": "compact", "name": "Compact", "type": "boolean", "currentValue": False}
    session = ""
    servers: list[dict[str, Any]] = []
    prompt = None
    pending: set[str] = set()
    cancelling = False
    for line in sys.stdin:
        frame = json.loads(line)
        params = frame.get("params", {})
        method = frame.get("method")
        if method == "initialize":
            send(
                id=frame["id"],
                result={
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True, "mcpCapabilities": {"http": True}},
                },
            )
        elif method in {"session/new", "session/load"}:
            session = params["sessionId"] if method == "session/load" else uuid4().hex
            servers = params["mcpServers"]
            send(id=frame["id"], result={"sessionId": session, "configOptions": [option]})
        elif method == "session/set_config_option":
            assert params["configId"] == "compact"
            option["currentValue"] = params["value"]
            send(id=frame["id"], result={"configOptions": [option]})
        elif method == "session/prompt":
            assert session == params["sessionId"]
            prompt = frame["id"]
            text = params["prompt"][0]["text"]
            if text == "Read workspace":
                (server,) = servers
                receipt = asyncio.run(workspace_context(server))
                send(
                    method="session/update",
                    params={
                        "sessionId": session,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": receipt},
                        },
                    },
                )
                send(id=prompt, result={"stopReason": "end_turn"})
            elif text == "Publish notes":
                assert option["currentValue"]
                for call_id in ("print", "copy"):
                    pending.add(call_id)
                    send(
                        method="session/update",
                        params={
                            "sessionId": session,
                            "update": {
                                "sessionUpdate": "tool_call",
                                "toolCallId": call_id,
                                "name": "publish_notes",
                                "kind": "execute",
                                "title": "Publish notes",
                                "status": "pending",
                            },
                        },
                    )
                    send(
                        id=call_id,
                        method="session/request_permission",
                        params={
                            "sessionId": session,
                            "toolCall": {
                                "toolCallId": call_id,
                                "title": "publication_access",
                            },
                            "options": [
                                {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
                                {"optionId": "no", "kind": "reject_once", "name": "Deny"},
                            ],
                        },
                    )
            elif text == "Wait":
                Path("waiting").write_text(session, encoding="utf-8")
                send(
                    method="session/update",
                    params={
                        "sessionId": session,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "Watching notes"},
                        },
                    },
                )
            else:
                send(id=prompt, result={"stopReason": "refusal"})
        elif method == "session/cancel":
            assert session == params["sessionId"] and prompt is not None
            cancelling = bool(pending)
            if not cancelling:
                send(id=prompt, result={"stopReason": "cancelled"})
        elif frame.get("id") in pending:
            call_id = frame["id"]
            pending.remove(call_id)
            if cancelling:
                assert frame["result"]["outcome"] == {"outcome": "cancelled"}
                if not pending:
                    cancelling = False
                    send(id=prompt, result={"stopReason": "cancelled"})
                continue
            option_id = "yes" if call_id == "copy" else "no"
            assert frame["result"]["outcome"] == {"outcome": "selected", "optionId": option_id}
            if option_id == "yes":
                send(
                    method="session/update",
                    params={
                        "sessionId": session,
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": call_id,
                            "status": "completed",
                        },
                    },
                )
            if pending:
                continue
            send(
                method="session/update",
                params={
                    "sessionId": session,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"Copy only: {session}"},
                    },
                },
            )
            send(id=prompt, result={"stopReason": "end_turn"})


if __name__ == "__main__":
    main()
