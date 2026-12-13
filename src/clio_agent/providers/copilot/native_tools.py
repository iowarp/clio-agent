"""CLIO's gateway tools as Copilot client tools, and the tool rounds they open.

The Copilot runtime calls client ("external") tools natively. CLIO registers the
request's tools on the session without handlers, so the runtime never runs anything:
a call ends one model call with ``external_tool.requested`` per call and the runtime
waits. CLIO's agent loop runs the calls through its own gateway, and the next step
answers each pending call with its result (``session.rpc.tools.handle_pending_tool_call``)
before the runtime makes its next model request in the same turn. Messages CLIO adds
after the results (todos, notes) are steered into that request
(``session.send(..., mode="immediate")``). Past calls therefore stay in the runtime's
own history in its native form while the session lives.

A fresh session cannot be seeded with past calls (the runtime has no history import),
so a full send carries the transcript as a record (:func:`render_transcript`) that
describes past calls and results in prose, never as call syntax a model could copy.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.server_boot import ensure_dspy_preloaded

ensure_dspy_preloaded()

from dspy.lm15 import (  # noqa: E402
    DocumentPart,
    FunctionTool,
    ImagePart,
    Message,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)

from clio_agent.providers.claude_code_multimodal import native_blocks  # noqa: E402

__all__ = [
    "Continuation",
    "NativeContinuationLost",
    "NativeTools",
    "ToolRound",
    "continuation",
    "render_transcript",
    "tool_answer",
]

_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


class NativeContinuationLost(RuntimeError):
    """The live session could not take this step's tools or answers (nothing was relayed).

    The engine starts the conversation over with a full send carrying ``reason``.
    """

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


@dataclass(frozen=True)
class NativeTools:
    """The request's function tools, as registered on one Copilot session."""

    tools: tuple[FunctionTool, ...] = ()

    @classmethod
    def of(cls, tools: Iterable[Any]) -> NativeTools:
        return cls(tuple(t for t in tools if isinstance(t, FunctionTool)))

    @property
    def names(self) -> list[str]:
        return [t.name for t in self.tools]

    @property
    def allowlist(self) -> list[str]:
        """The session's ``available_tools``: exactly these tools, as client tools.

        ``custom:`` entries match only tools the runtime registered as client tools, so a
        runtime built-in or a built-in MCP server's tool (the GitHub MCP server's
        ``web_search``) that shares one of these names cannot ride the allowlist in.
        """
        return [f"custom:{name}" for name in self.names]

    @property
    def fingerprint(self) -> str:
        """Changes whenever a name, description or schema does."""
        rows = [[t.name, t.description or "", t.parameters or _EMPTY_SCHEMA] for t in self.tools]
        return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()

    def sdk_tools(self) -> list[Any]:
        """SDK ``Tool`` definitions without handlers: the runtime asks CLIO for each call.

        CLIO's tools are the agent's tools, so each overrides a runtime built-in of the
        same name (``web_fetch``, ``view``, ...). Without the flag the runtime refuses the
        whole tool set, at create and on a live replacement. The flag is harmless on a
        name no built-in has, so no list of built-in names is needed.
        """
        from copilot.tools import Tool  # noqa: PLC0415

        return [
            Tool(
                name=t.name,
                description=t.description or "",
                handler=None,
                parameters=dict(t.parameters or _EMPTY_SCHEMA),
                overrides_built_in_tool=True,
                skip_permission=True,
            )
            for t in self.tools
        ]


class ToolRound:
    """One model call's client-tool requests, in the order the runtime made them.

    :meth:`note` reports when every call the model's message asked for is pending on
    CLIO (a call the runtime settled itself, such as an unknown name, is not waited for).
    """

    def __init__(self) -> None:
        self.expected: list[str] = []
        self.pending: dict[str, str] = {}  # tool_call_id -> request_id
        self.settled: set[str] = set()

    def note(self, kind: str, data: Any) -> bool:
        if kind == "assistant.message" and getattr(data, "parent_tool_call_id", None) is None:
            for request in getattr(data, "tool_requests", None) or ():
                call_id = str(getattr(request, "tool_call_id", "") or "")
                if call_id and call_id not in self.expected:
                    self.expected.append(call_id)
        elif kind == "external_tool.requested":
            self.pending[str(data.tool_call_id)] = str(data.request_id)
        elif kind == "tool.execution_complete":
            call_id = str(getattr(data, "tool_call_id", "") or "")
            if call_id and call_id not in self.pending:
                self.settled.add(call_id)
        waiting = [c for c in self.expected if c not in self.settled]
        return bool(self.pending) and bool(waiting) and all(c in self.pending for c in waiting)


@dataclass(frozen=True)
class Continuation:
    """A delta that continues a turn the runtime holds open on CLIO's tool calls."""

    answers: tuple[tuple[str, Any], ...]  # (request_id, ExternalToolTextResultForLlm)
    steer: tuple[Message, ...]  # the messages after the results, steered into the turn


def continuation(pending: Mapping[str, str], messages: Sequence[Message]) -> Continuation | None:
    """The answers to ``pending`` in a delta's leading tool results, else ``None``.

    ``None`` when the results do not answer exactly the pending calls, or a tool
    message carries anything but results: the turn cannot be continued as it is.
    """
    results: dict[str, ToolResultPart] = {}
    index = 0
    while index < len(messages) and messages[index].role == "tool":
        for part in messages[index].parts:
            if not isinstance(part, ToolResultPart):
                return None
            results[part.id] = part
        index += 1
    rest = tuple(messages[index:])
    if set(results) != set(pending) or any(m.role == "tool" for m in rest):
        return None
    return Continuation(
        tuple((pending[call_id], tool_answer(results[call_id])) for call_id in pending), rest
    )


def tool_answer(part: ToolResultPart) -> Any:
    """One tool result as the runtime's external-tool result (images and PDFs as binary)."""
    from copilot.generated.rpc import (  # noqa: PLC0415
        ExternalToolTextResultForLlm,
        ExternalToolTextResultForLlmBinaryResultsForLlm,
        ExternalToolTextResultForLlmBinaryResultsForLlmType,
    )

    texts: list[str] = []
    media: list[ImagePart | DocumentPart] = []
    for item in part.content:
        if isinstance(item, TextPart):
            texts.append(item.text)
        elif isinstance(item, ImagePart | DocumentPart):
            media.append(item)
        elif not isinstance(item, ThinkingPart):
            raise TypeError(f"{type(item).__name__} cannot ride a Copilot tool result")
    binary = [
        ExternalToolTextResultForLlmBinaryResultsForLlm(
            data=_inline_data(block),
            mime_type=block["source"]["media_type"],
            type=ExternalToolTextResultForLlmBinaryResultsForLlmType.IMAGE
            if block["type"] == "image"
            else ExternalToolTextResultForLlmBinaryResultsForLlmType.RESOURCE,
        )
        for block in native_blocks(media)
    ]
    return ExternalToolTextResultForLlm(
        text_result_for_llm="\n".join(t for t in texts if t),
        result_type="failure" if part.is_error else "success",
        binary_results_for_llm=binary or None,
    )


def _inline_data(block: Mapping[str, Any]) -> str:
    source = block["source"]
    if source.get("type") != "base64":
        raise ValueError(
            f"GitHub Copilot takes inline tool-result media only; a remote {block['type']} "
            "URL cannot be sent"
        )
    return str(source["data"])


def _rpc_refusals() -> tuple[type[BaseException], ...]:
    """The runtime answered a request with an error (its process is alive)."""
    from copilot._jsonrpc import JsonRpcError  # noqa: PLC0415

    return (JsonRpcError,)


async def replace_tools(session: Any, tools: NativeTools) -> None:
    """Register ``tools`` on a live session from its next model request.

    Raises:
        NativeContinuationLost: The runtime refused the replacement (``tools_not_replaced``).
    """
    from copilot.generated.rpc import SessionUpdateOptionsParams  # noqa: PLC0415

    try:
        await session.set_tools(tools.sdk_tools())
        # A client tool the session's allowlist does not name is hidden from the model.
        await session.rpc.options.update(
            SessionUpdateOptionsParams(available_tools=tools.allowlist)
        )
    except _rpc_refusals() as exc:
        raise NativeContinuationLost("tools_not_replaced", f"{type(exc).__name__}: {exc}") from exc


async def answer_pending(session: Any, answers: Sequence[tuple[str, Any]]) -> None:
    """Hand the runtime each pending call's result; it then makes its next model request.

    Raises:
        NativeContinuationLost: A call is no longer pending (``tool_calls_lost``).
    """
    from copilot.generated.rpc import HandlePendingToolCallRequest  # noqa: PLC0415

    for request_id, result in answers:
        try:
            handled = await session.rpc.tools.handle_pending_tool_call(
                HandlePendingToolCallRequest(request_id=request_id, result=result)
            )
        except _rpc_refusals() as exc:
            raise NativeContinuationLost(
                "tool_calls_lost", f"request={request_id} {type(exc).__name__}: {exc}"
            ) from exc
        if not getattr(handled, "success", False):
            raise NativeContinuationLost("tool_calls_lost", f"request={request_id} not handled")


def render_transcript(
    messages: Iterable[Message], *, media: tuple[type, ...] = (ImagePart, DocumentPart)
) -> tuple[str, list[Any]]:
    """Messages as one transcript text plus the media they carry, for a plain send.

    Past tool calls and results are written as a record in prose: the tools themselves
    are registered on the session, so the model calls them natively, never by text.
    Any part the transport has no input for is a typed error, never dropped.
    """
    blocks: list[str] = []
    collected: list[Any] = []
    for message in messages:
        if text := _render(message, media, collected):
            blocks.append(text)
    return "\n\n".join(blocks), collected


def _render(message: Message, kinds: tuple[type, ...], collected: list[Any]) -> str:
    if message.role == "tool":
        lines: list[str] = []
        for part in message.parts:
            if not isinstance(part, ToolResultPart):
                raise TypeError(f"{type(part).__name__} cannot ride a tool message")
            status = "failed" if part.is_error else "returned"
            body = _content(part.content, kinds, collected)
            lines.append(f"[tool {part.name or 'call'} {status} (call {part.id})]\n{body}".rstrip())
        return "\n\n".join(lines)
    if message.role == "assistant":
        text = "".join(p.text for p in message.parts if isinstance(p, TextPart)).strip()
        notes = [
            f"(I ran the tool {p.name} with arguments {json.dumps(p.input, sort_keys=True)}; "
            f"call {p.id}.)"
            for p in message.parts
            if isinstance(p, ToolCallPart)
        ]
        return "\n".join(["[assistant]", *([text] if text else []), *notes]).rstrip()
    body = _content(message.parts, kinds, collected)
    return f"[{message.role}]\n{body}" if body else ""


def _content(parts: Iterable[Any], kinds: tuple[type, ...], collected: list[Any]) -> str:
    out: list[str] = []
    for part in parts:
        if isinstance(part, TextPart):
            out.append(part.text)
        elif isinstance(part, kinds):
            collected.append(part)
            kind = "image" if isinstance(part, ImagePart) else "document"
            out.append(f"({kind} {len(collected)} attached)")
        elif not isinstance(part, ThinkingPart):  # the runtime keeps its own reasoning
            raise TypeError(
                f"{type(part).__name__} cannot ride the Copilot transport "
                "(it has no native input for it)"
            )
    return "\n".join(t for t in out if t)
