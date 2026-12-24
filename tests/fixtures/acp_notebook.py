"""A non-coding notebook peer speaking ACP over its actual stdio pipes."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4


def send(**frame: Any) -> None:
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


def main() -> None:
    option = {"id": "compact", "name": "Compact", "type": "boolean", "currentValue": False}
    session = ""
    prompt = None
    for line in sys.stdin:
        frame = json.loads(line)
        params = frame.get("params", {})
        method = frame.get("method")
        if method == "initialize":
            send(
                id=frame["id"],
                result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True}},
            )
        elif method in {"session/new", "session/load"}:
            session = params["sessionId"] if method == "session/load" else uuid4().hex
            send(id=frame["id"], result={"sessionId": session, "configOptions": [option]})
        elif method == "session/set_config_option":
            assert params["configId"] == "compact"
            option["currentValue"] = params["value"]
            send(id=frame["id"], result={"configOptions": [option]})
        elif method == "session/prompt":
            assert session == params["sessionId"]
            prompt = frame["id"]
            text = params["prompt"][0]["text"]
            if text == "Publish notes":
                assert option["currentValue"]
                send(
                    method="session/update",
                    params={
                        "sessionId": session,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "print",
                            "name": "publish_notes",
                            "kind": "execute",
                            "title": "Publish notes",
                            "status": "pending",
                        },
                    },
                )
                send(
                    id="publish",
                    method="session/request_permission",
                    params={
                        "sessionId": session,
                        "toolCall": {
                            "toolCallId": "print",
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
            else:
                send(id=prompt, result={"stopReason": "refusal"})
        elif method == "session/cancel":
            assert session == params["sessionId"] and prompt is not None
            send(id=prompt, result={"stopReason": "cancelled"})
        elif frame.get("id") == "publish":
            assert frame["result"]["outcome"] == {"outcome": "selected", "optionId": "no"}
            send(
                method="session/update",
                params={
                    "sessionId": session,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"Not published: {session}"},
                    },
                },
            )
            send(id=prompt, result={"stopReason": "end_turn"})


if __name__ == "__main__":
    main()
