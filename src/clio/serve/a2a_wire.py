"""The A2A protocol's objects as this SDK writes them: the card, tasks and their updates.

They are written as protocol 0.3 has them (``message/send``, ``"state": "completed"``),
which is what CLIO's own client reads. :func:`as_v1` gives the same object as protocol 1.0
spells it (``TASK_STATE_COMPLETED``), for a caller that uses the 1.0 method names.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from clio.serve.a2a import A2ASkill

CARD_PATHS = ("/.well-known/agent-card.json", "/.well-known/agent.json")
VERSIONS = ("0.3.0", "1.0")
#: The one artifact of a task: the agent's answer.
ANSWER = "answer"

#: What a method name asks for, and whether it is one of protocol 1.0.
METHODS: dict[str, tuple[str, bool]] = {
    "message/send": ("send", False),
    "message/stream": ("stream", False),
    "tasks/get": ("get", False),
    "tasks/cancel": ("cancel", False),
    "tasks/resubscribe": ("watch", False),
    "SendMessage": ("send", True),
    "SendStreamingMessage": ("stream", True),
    "GetTask": ("get", True),
    "CancelTask": ("cancel", True),
    "SubscribeToTask": ("watch", True),
}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
PUSH_NOT_SUPPORTED = -32003
NOT_SUPPORTED = -32004
CONTENT_NOT_SUPPORTED = -32005


class RpcError(Exception):
    """A request that is answered with a JSON-RPC error."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def card(
    *,
    name: str,
    description: str,
    version: str,
    url: str,
    skills: Sequence[A2ASkill],
    bearer: bool,
) -> dict[str, Any]:
    """The agent card at ``url``."""

    out: dict[str, Any] = {
        "protocolVersion": VERSIONS[0],
        "name": name,
        "description": description,
        "version": version,
        "url": url,
        "preferredTransport": "JSONRPC",
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": spoken}
            for spoken in reversed(VERSIONS)
        ],
        "capabilities": {"streaming": True, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": skill.id,
                "name": skill.name or skill.id,
                "description": skill.description,
                "tags": list(skill.tags),
                "examples": list(skill.examples),
            }
            for skill in skills
        ],
    }
    if bearer:
        out["securitySchemes"] = {"bearer": {"type": "http", "scheme": "bearer"}}
        out["security"] = [{"bearer": []}]
    return out


def text_of(message: Any) -> str:
    """The text of a message a caller sent.

    Raises:
        RpcError: It is no message, or holds what the agent is not given.
    """

    parts = message.get("parts") if isinstance(message, dict) else None
    if not isinstance(parts, list) or not parts:
        raise RpcError(INVALID_PARAMS, "params.message.parts must be a list with a text part")
    texts: list[str] = []
    for part in parts:
        text = part.get("text") if isinstance(part, dict) else None
        if not isinstance(text, str):
            raise RpcError(
                CONTENT_NOT_SUPPORTED, "This agent takes text parts only (text/plain), as text"
            )
        texts.append(text)
    said = "\n".join(texts).strip()
    if not said:
        raise RpcError(INVALID_PARAMS, "The message holds no text")
    return said


def status(state: str, said: str, task: str, context: str) -> dict[str, Any]:
    """A task's status, with what the agent says about it."""

    out: dict[str, Any] = {"state": state, "timestamp": datetime.now(timezone.utc).isoformat()}
    if said:
        out["message"] = {
            "kind": "message",
            "role": "agent",
            "messageId": uuid4().hex,
            "taskId": task,
            "contextId": context,
            "parts": [{"kind": "text", "text": said}],
        }
    return out


def artifact(text: str, data: Any = None) -> dict[str, Any]:
    """The agent's answer, with its typed value when it has one."""

    parts: list[dict[str, Any]] = [{"kind": "text", "text": text}]
    if data is not None:
        parts.append({"kind": "data", "data": data if isinstance(data, dict) else {"value": data}})
    return {"artifactId": ANSWER, "name": ANSWER, "parts": parts}


def as_v1(value: Any) -> Any:
    """``value``, an object of protocol 0.3, as protocol 1.0 spells it."""

    if isinstance(value, list):
        return [as_v1(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        if key in ("kind", "final"):
            continue
        if key == "data":  # the agent's own value
            out[key] = item
        elif key == "state":
            out[key] = "TASK_STATE_" + str(item).upper().replace("-", "_")
        elif key == "role":
            out[key] = f"ROLE_{str(item).upper()}"
        else:
            out[key] = as_v1(item)
    return out


def event_v1(event: dict[str, Any]) -> dict[str, Any]:
    """An event of a task's stream in the envelope protocol 1.0 puts it in."""

    names = {"status-update": "statusUpdate", "artifact-update": "artifactUpdate"}
    return {names.get(str(event.get("kind")), "task"): as_v1(event)}
