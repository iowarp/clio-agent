"""An ACP peer over stdio that asks a person, asks permission and listens while it works."""

from __future__ import annotations

import json
import sys
from typing import Any
from uuid import uuid4

#: What "Print notes" asks, one after the other: a free text, then one of two choices.
QUESTIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "reader": ("Who reads the notes?", {"type": "string", "description": "A first name."}),
    "format": (
        "How should they be printed?",
        {
            "oneOf": [
                {"const": "a4", "title": "On A4 paper"},
                {"const": "poster", "title": "As a poster"},
            ]
        },
    ),
}


def send(**frame: Any) -> None:
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)


def say(session: str, text: str) -> None:
    chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    send(method="session/update", params={"sessionId": session, "update": chunk})


def ask(session: str, name: str) -> None:
    message, spec = QUESTIONS[name]
    schema = {"type": "object", "properties": {name: spec}, "required": [name]}
    params = {"sessionId": session, "mode": "form", "message": message, "requestedSchema": schema}
    send(id=name, method="elicitation/create", params=params)


def main() -> None:
    session, prompt = "", None
    answers: dict[str, str] = {}

    def end(text: str) -> None:
        say(session, text)
        send(id=prompt, result={"stopReason": "end_turn"})

    for line in sys.stdin:
        frame = json.loads(line)
        method, params = frame.get("method"), frame.get("params", {})
        if method == "initialize":
            meta = {"steering": {"supported": True}}
            send(id=frame["id"], result={"protocolVersion": 1, "_meta": meta})
        elif method == "session/new":
            session = uuid4().hex
            send(id=frame["id"], result={"sessionId": session})
        elif method == "session/prompt":
            prompt, text = frame["id"], params["prompt"][0]["text"]
            if text == "Print notes":
                ask(session, "reader")
            elif text == "Take dictation":
                say(session, "Listening. ")
            else:
                call = {"toolCallId": "press", "title": text, "kind": "execute"}
                options = [
                    {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
                    {"optionId": "no", "kind": "reject_once", "name": "Deny"},
                ]
                asked = {"sessionId": session, "toolCall": call, "options": options}
                send(id="press", method="session/request_permission", params=asked)
        elif method == "_session/steering":
            send(id=frame["id"], result={"outcome": "injected"})
            end(f"Noted: {params['prompt'][0]['text']}")
        elif frame.get("id") == "press":
            end(f"Permission: {frame['result']['outcome'].get('optionId')}")
        elif frame.get("id") in QUESTIONS:
            name, answer = frame["id"], frame["result"]
            if answer["action"] != "accept":
                end("Not printed")
                continue
            answers[name] = answer["content"][name]
            if name == "reader":
                ask(session, "format")
            else:
                end(f"Printed: {json.dumps(answers)}")


if __name__ == "__main__":
    main()
