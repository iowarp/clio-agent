"""An agent's work as the models of ACP's own SDK, and a client's prompt and answers read.

Only translation: :mod:`clio.serve.acp_server` has the sessions, and
:mod:`clio.serve.acp_connection` the SDK's connection.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from acp import RequestError
from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    BlobResourceContents,
    ContentToolCallContent,
    ElicitationBooleanPropertySchema,
    ElicitationIntegerPropertySchema,
    ElicitationMultiSelectPropertySchema,
    ElicitationNumberPropertySchema,
    ElicitationSchema,
    ElicitationStringPropertySchema,
    EmbeddedResourceContentBlock,
    EnumOption,
    PermissionOption,
    ResourceContentBlock,
    StringMultiSelectItems,
    TextContentBlock,
    TextResourceContents,
    TitledMultiSelectItems,
    ToolCallLocation,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
    UserMessageChunk,
)

from clio.serve.conversation import Text, ToolCall
from clio_agent.client.names import Status

if TYPE_CHECKING:
    from clio_agent.client.attended import AskedInput, AskedPermission, AskedQuestion
    from clio_agent.client.results import RunResult
    from clio_agent.client.types import Message

type Kind = Literal["read", "edit", "execute", "other"]
type Update = (
    AgentMessageChunk | AgentThoughtChunk | UserMessageChunk | ToolCallStart | ToolCallProgress
)
type Field = (
    ElicitationStringPropertySchema
    | ElicitationNumberPropertySchema
    | ElicitationIntegerPropertySchema
    | ElicitationBooleanPropertySchema
    | ElicitationMultiSelectPropertySchema
)

INVALID_REQUEST = RequestError.invalid_request().code
INVALID_PARAMS = RequestError.invalid_params().code
INTERNAL_ERROR = RequestError.internal_error().code

#: What a tool call does, in ACP's words, for the tools CLIO's agents work with most.
_KINDS: dict[str, Kind] = {
    "fs_read_file": "read",
    "fs_write_file": "edit",
    "fs_edit_file": "edit",
    "shell_bash": "execute",
}
#: The one field of the form that a question becomes.
ANSWER = "answer"
#: What a person may choose when the agent asks for permission.
ALLOW, ALLOW_SESSION, DENY = "allow", "allow_session", "deny"
PERMISSION_OPTIONS = [
    PermissionOption(option_id=ALLOW, name="Allow", kind="allow_once"),
    PermissionOption(option_id=ALLOW_SESSION, name="Allow for this session", kind="allow_always"),
    PermissionOption(option_id=DENY, name="Deny", kind="reject_once"),
]
#: The most text of a tool's result that is sent to be read.
_SHOWN_OUTPUT = 20_000


# --------------------------------------------------------------------------- #
# what the agent asks its client's person
# --------------------------------------------------------------------------- #


def permission_call(
    asked: AskedPermission, call: ToolCall | None, *, own_id: str, cwd: Path
) -> ToolCallUpdate:
    """The tool call a permission is asked for: ``call`` when the client knows it, else
    one named ``own_id``."""

    return ToolCallUpdate(
        tool_call_id=call.id if call else own_id,
        title=call.title if call else asked.summary or asked.tool,
        kind=_KINDS.get(asked.tool, "other"),
        status="pending",
        raw_input=asked.input,
        locations=[ToolCallLocation(path=str(cwd / asked.path))] if asked.path else None,
    )


def question_form(asked: AskedQuestion) -> tuple[str, ElicitationSchema]:
    """A question of the agent as a message and a form with one field, :data:`ANSWER`."""

    message, field = asked.prompt, ElicitationStringPropertySchema(title="Answer")
    if asked.options and not asked.allow_text:
        field.one_of = [
            EnumOption(
                const=option.value or option.label or "",
                title=option.label or option.value or "",
                description=option.description or None,
            )
            for option in asked.options
        ]
    elif asked.options:
        message += "".join(f"\n- {option.label or option.value}" for option in asked.options)
    return message, ElicitationSchema(type="object", properties={ANSWER: field}, required=[ANSWER])


def input_form(asked: AskedInput) -> ElicitationSchema:
    """The form of a tool."""

    return ElicitationSchema(
        type="object",
        properties={row["name"]: form_field(row) for row in asked.fields},
        required=[row["name"] for row in asked.fields if row.get("required")],
    )


def form_field(row: Mapping[str, Any]) -> Field:
    """A field of a tool's form.

    ACP offers choices as text only, so choices of another type are sent as their text.
    """

    given = {
        key: row[key]
        for key in ("title", "description", "default")
        if row.get(key) not in (None, "")
    }
    if row.get("enum") and row.get("multi"):
        if isinstance(given.get("default"), list):
            given["default"] = [str(value) for value in given["default"]]
        titled = _titled(row)
        return ElicitationMultiSelectPropertySchema(
            **given,
            items=TitledMultiSelectItems(any_of=titled)
            if titled
            else StringMultiSelectItems(enum=[str(value) for value in row["enum"]]),
            min_items=row.get("min_items"),
            max_items=row.get("max_items"),
        )
    if row.get("enum"):
        if "default" in given:
            given["default"] = str(given["default"])
        if titled := _titled(row):
            return ElicitationStringPropertySchema(**given, one_of=titled)
        return ElicitationStringPropertySchema(**given, enum=[str(value) for value in row["enum"]])
    match row.get("type"):
        case "integer":
            return ElicitationIntegerPropertySchema(**given)
        case "number":
            return ElicitationNumberPropertySchema(**given)
        case "boolean":
            return ElicitationBooleanPropertySchema(**given)
        case _:
            return ElicitationStringPropertySchema(
                **given, min_length=row.get("min_length"), max_length=row.get("max_length")
            )


def _titled(row: Mapping[str, Any]) -> list[EnumOption]:
    """The choices of ``row`` with the names the tool gave them; none when it named none."""

    values, names = row["enum"], row.get("enum_names") or ()
    if len(names) != len(values):
        return []
    said = row.get("enum_descriptions") or [None] * len(values)
    return [
        EnumOption(const=str(value), title=name, description=more or None)
        for value, name, more in zip(values, names, said, strict=True)
    ]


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


# --------------------------------------------------------------------------- #
# what the agent does
# --------------------------------------------------------------------------- #


def said(seen: Text) -> AgentMessageChunk | AgentThoughtChunk:
    """More of the agent's text, or of its thoughts."""

    chunk = AgentThoughtChunk if seen.thought else AgentMessageChunk
    return chunk(message_id=seen.block or None, content=TextContentBlock(text=seen.text))


def tool_update(call: ToolCall, *, new: bool) -> ToolCallStart | ToolCallProgress:
    """A tool call as it is now; ``new`` when the client has not heard of it."""

    shown = None if call.output is None else _readable(call.output)
    content: list[Any] | None = (
        [ContentToolCallContent(content=TextContentBlock(text=shown))] if shown else None
    )
    if not new:
        return ToolCallProgress(
            tool_call_id=call.id, status=_status(call), raw_output=call.output, content=content
        )
    return ToolCallStart(
        tool_call_id=call.id,
        name=call.tool,
        title=call.title,
        kind=_KINDS.get(call.tool, "other"),
        status=_status(call),
        raw_input=call.input,
        raw_output=call.output,
        content=content,
    )


def _status(call: ToolCall) -> Any:
    return call.status  # a ToolCall's are ACP's words, which the model checks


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


def replay(messages: Sequence[Message]) -> list[Update]:
    """The updates that tell a client the whole conversation, ``messages`` oldest first."""

    updates: list[Update] = []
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
                block = part.id or message.id
                if message.role == "user":
                    content = TextContentBlock(text=part.text)
                    updates.append(UserMessageChunk(message_id=block, content=content))
                else:
                    updates.append(said(Text(block, part.text, thought=part.type == "thinking")))
    return updates


def stop_reason(
    result: RunResult,
) -> Literal["end_turn", "max_turn_requests", "cancelled"]:
    """Why the turn ended, in ACP's words.

    Raises:
        RequestError: It failed; the client shows the message.
    """

    error = result.error
    details = error.details if error is not None else {}
    if result.status == Status.cancelled and details.get("reason") != "timeout":
        return "cancelled"
    if error is None:
        return "end_turn"
    if error.error == "run_limit_reached" and details.get("limit") == "max_turns":
        return "max_turn_requests"
    raise RequestError(INTERNAL_ERROR, error.message, {"error": error.error})


# --------------------------------------------------------------------------- #
# what the client sends
# --------------------------------------------------------------------------- #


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


def read_prompt(blocks: Sequence[Any]) -> Prompt:
    """Read a prompt's content blocks.

    Raises:
        RequestError: It is empty, or holds what the agent did not say it takes.
    """

    texts: list[str] = []
    files: list[str] = []
    attached: list[tuple[str, bytes]] = []
    for block in blocks:
        match block:
            case TextContentBlock():
                texts.append(block.text)
            case ResourceContentBlock():
                if urlsplit(block.uri).scheme == "file":
                    files.append(url2pathname(unquote(urlsplit(block.uri).path)))
                texts.append(f"{block.name or 'Linked'}: {block.uri}")
            case EmbeddedResourceContentBlock(resource=TextResourceContents() as resource):
                texts.append(f"{resource.uri or 'Attached'}:\n{resource.text}")
            case EmbeddedResourceContentBlock(resource=BlobResourceContents() as resource):
                attached.append(_attachment(resource))
                texts.append(f"Attached: {resource.uri or attached[-1][0]}")
            case _:
                refused = f"This agent does not take {block.type!r} in a prompt"
                raise RequestError(INVALID_PARAMS, refused)
    text = "\n\n".join(filter(None, texts)).strip()
    if not text:
        raise RequestError(INVALID_PARAMS, "The prompt is empty")
    return Prompt(text, tuple(files), tuple(attached))


def _attachment(resource: BlobResourceContents) -> tuple[str, bytes]:
    """The name and the bytes of an embedded resource that is not text."""

    try:
        data = base64.b64decode(resource.blob, validate=True)
    except (binascii.Error, ValueError):
        refused = "The blob of an embedded resource is its bytes as base64"
        raise RequestError(INVALID_PARAMS, refused) from None
    name = PurePosixPath(unquote(urlsplit(resource.uri).path)).name
    name = "".join(char if char.isalnum() or char in "._- " else "_" for char in name).strip(". ")
    if not name:
        name = "attached" + (mimetypes.guess_extension(resource.mime_type or "") or "")
    return name, data


__all__ = [
    "ALLOW",
    "ALLOW_SESSION",
    "ANSWER",
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "PERMISSION_OPTIONS",
    "Prompt",
    "Update",
    "as_asked",
    "form_field",
    "input_form",
    "permission_call",
    "question_form",
    "read_prompt",
    "replay",
    "said",
    "stop_reason",
    "tool_update",
]
