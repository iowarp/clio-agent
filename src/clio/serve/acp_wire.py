"""ACP's messages: what each says of an agent's work, and what a client's prompt holds.

Only shapes: :mod:`clio.serve.acp` has the pipes, the sessions and the threads.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from clio.serve.conversation import ToolCall
from clio_agent.client.names import Status

if TYPE_CHECKING:
    from clio_agent.client.results import RunResult
    from clio_agent.client.types import Message

PROTOCOL_VERSION = 1
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
NOT_FOUND = -32002

#: What a tool call does, in ACP's words, for the tools CLIO's agents work with most.
KINDS = {
    "fs_read_file": "read",
    "fs_write_file": "edit",
    "fs_edit_file": "edit",
    "shell_bash": "execute",
}
#: The most text of a tool's result that is sent to be read.
_SHOWN_OUTPUT = 20_000


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.data = code, data


def form_field(row: Mapping[str, Any]) -> dict[str, Any]:
    """A field of a tool's form, as the schema of the client's form has it.

    ACP offers choices as text only, so choices of another type are sent as their text.
    """

    def choices(plain: str, titled: str) -> dict[str, Any]:
        values = [str(value) for value in row["enum"]]
        names = row.get("enum_names")
        if not names or len(names) != len(values):
            return {plain: values}
        said = row.get("enum_descriptions") or [None] * len(values)
        return {
            titled: [
                {"const": value, "title": name, **({"description": more} if more else {})}
                for value, name, more in zip(values, names, said, strict=True)
            ]
        }

    kind = row.get("type") or "string"
    given = {
        key: row[key]
        for key in ("title", "description", "default")
        if row.get(key) not in (None, "")
    }
    limits: dict[str, str] = {}
    if row.get("enum") and row.get("multi"):
        items = choices("enum", "anyOf")
        given |= {"type": "array", "items": items | ({"type": "string"} if "enum" in items else {})}
        limits = {"minItems": "min_items", "maxItems": "max_items"}
        if isinstance(given.get("default"), list):
            given["default"] = [str(value) for value in given["default"]]
    elif row.get("enum"):
        given |= {"type": "string", **choices("enum", "oneOf")}
        if "default" in given:
            given["default"] = str(given["default"])
    else:
        given["type"] = kind
        if kind == "string":
            limits = {"minLength": "min_length", "maxLength": "max_length"}
    given |= {to: row[key] for to, key in limits.items() if row.get(key) is not None}
    return given


def as_asked(fields: Sequence[Mapping[str, Any]], content: dict[str, Any]) -> dict[str, Any]:
    """``content`` with each choice as the tool gave it, not as the text it was sent as."""

    for row in fields:
        known = {str(value): value for value in row.get("enum") or ()}
        given = content.get(row["name"])
        if isinstance(given, list):
            content[row["name"]] = [known.get(value, value) for value in given]
        elif isinstance(given, str):
            content[row["name"]] = known.get(given, given)
    return content


def tool_update(call: ToolCall, *, new: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "sessionUpdate": "tool_call" if new else "tool_call_update",
        "toolCallId": call.id,
        "status": call.status,
    }
    if new:
        kind = KINDS.get(call.tool, "other")
        out |= {"name": call.tool, "title": call.title, "kind": kind, "rawInput": call.input}
    if call.output is not None:
        out["rawOutput"] = call.output
        if shown := _readable(call.output):
            content = {"type": "text", "text": shown}
            out["content"] = [{"type": "content", "content": content}]
    return out


def _readable(output: Any) -> str:
    """A tool's result as text, cut where a person has read enough."""

    text = output if isinstance(output, str) else ""
    if isinstance(output, dict):
        blocks = [row for row in output.get("content") or [] if isinstance(row, dict)]
        text = "\n".join(str(row["text"]) for row in blocks if row.get("text"))
        output = output.get("structuredContent") or output
    if not text and not isinstance(output, str):
        text = json.dumps(output, ensure_ascii=False, indent=2, default=str)
    if len(text) > _SHOWN_OUTPUT:
        text = f"{text[:_SHOWN_OUTPUT]}\n(cut: {len(text)} characters in all)"
    return text


def replay(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """The updates that tell a client the whole conversation, ``messages`` oldest first."""

    updates: list[dict[str, Any]] = []
    results = {
        part.call_id: part
        for message in messages
        for part in message.parts
        if part.type == "tool_result" and part.call_id
    }
    for message in messages:
        if message.role not in ("user", "assistant"):
            continue
        for part in message.parts:
            if part.type == "tool_call" and part.call_id:
                done = results.get(part.call_id)
                output: Any = None
                if done is not None:
                    output = "\n".join(
                        filter(None, (done.text, *(row.text for row in done.content)))
                    )
                    output = output or getattr(done, "structured_content", None)
                call = ToolCall(
                    id=part.call_id,
                    tool=part.tool_name or "tool",
                    title=getattr(part, "tool_title", "") or part.tool_name or "tool",
                    status="failed" if done is None or done.is_error else "completed",
                    input=part.input,
                    output=output,
                )
                updates.append(tool_update(call, new=True))
            elif part.type in ("text", "thinking") and part.text:
                kind = "agent_thought_chunk" if part.type == "thinking" else "agent_message_chunk"
                updates.append(
                    {
                        "sessionUpdate": "user_message_chunk" if message.role == "user" else kind,
                        "messageId": part.id or message.id,
                        "content": {"type": "text", "text": part.text},
                    }
                )
    return updates


@dataclass(frozen=True)
class Prompt:
    """What a client's prompt holds, once it was read."""

    text: str
    #: Files of this machine that it links to.
    files: tuple[str, ...]
    #: Files that came inside it: the name and the bytes of each.
    attached: tuple[tuple[str, bytes], ...]

    def unpack(self, folder: Path) -> list[str]:
        """The files that came inside it, written to ``folder``."""

        out: list[str] = []
        for number, (name, data) in enumerate(self.attached):
            path = folder / str(number) / name
            path.parent.mkdir()
            path.write_bytes(data)
            out.append(str(path))
        return out


def read_prompt(blocks: Any) -> Prompt:
    """Read a prompt's content blocks.

    Raises:
        RpcError: It is empty, or holds what the agent did not say it takes.
    """

    texts: list[str] = []
    files: list[str] = []
    attached: list[tuple[str, bytes]] = []
    for block in blocks if isinstance(blocks, list) else []:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text":
            texts.append(str(block.get("text") or ""))
        elif kind == "resource_link":
            uri = str(block.get("uri") or "")
            if urlsplit(uri).scheme == "file":
                files.append(url2pathname(unquote(urlsplit(uri).path)))
            texts.append(f"{block.get('name') or 'Linked'}: {uri}")
        elif kind == "resource" and isinstance(block.get("resource"), dict):
            resource = block["resource"]
            if isinstance(resource.get("text"), str):
                texts.append(f"{resource.get('uri') or 'Attached'}:\n{resource['text']}")
            else:
                attached.append(_attachment(resource))
                texts.append(f"Attached: {resource.get('uri') or attached[-1][0]}")
        else:
            raise RpcError(INVALID_PARAMS, f"This agent does not take {kind!r} in a prompt")
    text = "\n\n".join(filter(None, texts)).strip()
    if not text:
        raise RpcError(INVALID_PARAMS, "The prompt is empty")
    return Prompt(text, tuple(files), tuple(attached))


def _attachment(resource: Mapping[str, Any]) -> tuple[str, bytes]:
    """The name and the bytes of an embedded resource that is not text."""

    try:
        data = base64.b64decode(str(resource["blob"]), validate=True)
    except (KeyError, binascii.Error, ValueError):
        said = "An embedded resource needs its text, or its bytes as base64 in blob"
        raise RpcError(INVALID_PARAMS, said) from None
    name = PurePosixPath(unquote(urlsplit(str(resource.get("uri") or "")).path)).name
    name = "".join(char if char.isalnum() or char in "._- " else "_" for char in name).strip(". ")
    if not name:
        name = "attached" + (mimetypes.guess_extension(str(resource.get("mimeType"))) or "")
    return name, data


def stop_reason(result: RunResult) -> str:
    """Why the turn ended, in ACP's words.

    Raises:
        RpcError: It failed; the client shows the message.
    """

    error = result.error
    details = error.details if error is not None else {}
    if result.status == Status.cancelled and details.get("reason") != "timeout":
        return "cancelled"
    if error is None:
        return "end_turn"
    if error.error == "run_limit_reached" and details.get("limit") == "max_turns":
        return "max_turn_requests"
    raise RpcError(INTERNAL_ERROR, error.message, {"error": error.error})


__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "KINDS",
    "METHOD_NOT_FOUND",
    "NOT_FOUND",
    "PARSE_ERROR",
    "PROTOCOL_VERSION",
    "Prompt",
    "RpcError",
    "as_asked",
    "form_field",
    "read_prompt",
    "replay",
    "stop_reason",
    "tool_update",
]
