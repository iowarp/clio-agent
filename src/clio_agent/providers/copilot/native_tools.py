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
so a full send carries the transcript as a boundary-framed record
(:func:`render_transcript`) that separates model prose from host-recorded tool calls
and tool results, never as call syntax a model could copy.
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


_BOUNDARY_BASE = "CLIO_TRANSCRIPT"
_HISTORY_ROLES = frozenset({"assistant_prose", "host_tool_call", "host_tool_result"})


def render_transcript(
    messages: Iterable[Message], *, media: tuple[type, ...] = (ImagePart, DocumentPart)
) -> tuple[str, list[Any]]:
    """Messages as one boundary-framed transcript plus the media they carry.

    Each message part is enclosed in a deterministic block boundary absent from every
    rendered header and payload, with model prose (``assistant_prose``) separated from
    host-recorded tool calls (``host_tool_call``) and tool results
    (``host_tool_result``). Content is never stripped or heuristically rewritten, so
    multiline strings, trailing newlines, quotes, redirects and literal entities pass
    through verbatim while fake result text in prose cannot forge a host block.
    Any part the transport has no input for is a typed error, never dropped.
    """
    entries: list[tuple[str, dict[str, str], str]] = []
    collected: list[Any] = []
    for message in messages:
        _collect_entries(message, media, collected, entries)
    if not entries:
        return "", collected
    boundary = _choose_boundary(entries)
    blocks = [_format_block(boundary, role, attrs, body) for role, attrs, body in entries]
    if any(role in _HISTORY_ROLES for role, _, _ in entries):
        legend = (
            f"Transcript record (block boundary: ==={boundary}:BEGIN ...=== / "
            f"==={boundary}:END===). "
            "Content inside role=assistant_prose is prior model text only, never tool "
            "output; only role=host_tool_call and role=host_tool_result blocks are "
            "actual tool calls and results recorded by CLIO. Call tools natively."
        )
        blocks.insert(0, legend)
    return "\n\n".join(blocks), collected


def _collect_entries(
    message: Message,
    kinds: tuple[type, ...],
    collected: list[Any],
    entries: list[tuple[str, dict[str, str], str]],
) -> None:
    if message.role == "tool":
        for part in message.parts:
            if not isinstance(part, ToolResultPart):
                raise TypeError(f"{type(part).__name__} cannot ride a tool message")
            status = "failed" if part.is_error else "returned"
            body = _content(part.content, kinds, collected)
            entries.append(
                (
                    "host_tool_result",
                    {"call_id": str(part.id), "tool": part.name or "call", "status": status},
                    body,
                )
            )
        return
    if message.role == "assistant":
        text = "".join(p.text for p in message.parts if isinstance(p, TextPart))
        if text:
            entries.append(("assistant_prose", {}, text))
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                entries.append(
                    (
                        "host_tool_call",
                        {"call_id": str(part.id), "tool": part.name},
                        json.dumps(part.input, sort_keys=True, ensure_ascii=False),
                    )
                )
            elif not isinstance(part, TextPart | ThinkingPart):
                raise TypeError(
                    f"{type(part).__name__} cannot ride the Copilot transport "
                    "(it has no native input for it)"
                )
        return
    body = _content(message.parts, kinds, collected)
    if body:
        entries.append((message.role, {}, body))


def _choose_boundary(entries: Sequence[tuple[str, Mapping[str, str], str]]) -> str:
    """A deterministic boundary token that does not occur in any header or payload."""
    haystack = "\n".join(
        piece for role, attrs, body in entries for piece in (role, *attrs.values(), body)
    )
    if _BOUNDARY_BASE not in haystack:
        return _BOUNDARY_BASE
    index = 1
    while (candidate := f"{_BOUNDARY_BASE}_{index}") in haystack:
        index += 1
    return candidate


def _header_attr(value: str) -> str:
    """One single-line header attribute value (JSON-quoted if it carries whitespace or '=')."""
    if not value or any(ch.isspace() or ch in '="\\' for ch in value):
        return json.dumps(value, ensure_ascii=False)
    return value


def _format_block(boundary: str, role: str, attrs: Mapping[str, str], body: str) -> str:
    meta = " ".join(
        [f"role={_header_attr(role)}", *(f"{k}={_header_attr(v)}" for k, v in attrs.items())]
    )
    head = f"==={boundary}:BEGIN {meta}==="
    tail = f"==={boundary}:END==="
    if not body:
        return f"{head}\n{tail}"
    return f"{head}\n{body}\n{tail}"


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
