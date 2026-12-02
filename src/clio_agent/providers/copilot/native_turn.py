"""One Copilot model call folded into lm15 stream events, with native tool calls.

Text and reasoning deltas stream as they arrive. The calls are the runtime's own
``external_tool.requested`` events (its tool-call ids, names and arguments), emitted
as typed ``ToolCallDelta`` events: the reply's text is never read for calls.
"""

from __future__ import annotations

import json
from typing import Any

from dspy.lm15 import (
    ServerError,
    StreamDeltaEvent,
    StreamEndEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallDelta,
    Usage,
)

from clio_agent.providers.copilot.sessions import event_type

__all__ = ["NativeTurn", "QUIET_EVENTS"]

PROVIDER_LABEL = "copilot_sdk"

#: Events that carry nothing a call returns (bookkeeping the runtime always emits).
QUIET_EVENTS = frozenset(
    {
        "assistant.turn_start",
        "assistant.turn_end",
        "assistant.intent",
        "assistant.streaming_delta",
        "assistant.message_start",
        "assistant.idle",
        "assistant.tool_call_delta",
        "model.call_start",
        "model.call_finished",
        "model.call_final_result",
        "tool.execution_start",
        "tool.execution_complete",
        "external_tool.completed",
        "user.message",
        "pending_messages.modified",
        "session.usage_info",
        "session.usage_checkpoint",
        "session.quota_observation",
        "session.info",
        "session.model_change",
        "session.tools_updated",
    }
)
_COMPACTION_EVENTS = frozenset({"session.compaction_complete", "session.truncation"})


class NativeTurn:
    """Folds one model call's session events into lm15 deltas, usage and its calls."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.reply = ""
        self.fallback = ""
        self.usage: dict[str, Any] = {}
        self.stop_reason = ""
        # The runtime compacted its own history: it no longer matches CLIO's transcript.
        self.provider_compacted = False
        self.calls: list[tuple[str, str, Any]] = []  # (tool_call_id, name, arguments)

    def handle(self, message: Any) -> list[Any]:
        kind = event_type(message)
        data = getattr(message, "data", None)
        top = getattr(data, "parent_tool_call_id", None) is None
        out: list[Any] = []
        if kind == "assistant.reasoning_delta":
            if text := getattr(data, "delta_content", ""):
                out.append(StreamDeltaEvent(delta=ThinkingDelta(text=text, part_index=0)))
        elif kind == "assistant.message_delta":
            if top and (text := getattr(data, "delta_content", "")):
                self.reply += text
                out.append(StreamDeltaEvent(delta=TextDelta(text=text, part_index=1)))
        elif kind == "assistant.message":
            if top:
                self.fallback = str(getattr(data, "content", "") or "") or self.fallback
        elif kind == "external_tool.requested" and data is not None:
            self.calls.append((str(data.tool_call_id), str(data.tool_name), data.arguments))
        elif kind == "assistant.usage":
            self._note_usage(data)
        elif kind in _COMPACTION_EVENTS:
            self.provider_compacted = True
            _audit_event("provider.compacted", self.model, kind)
        elif kind not in QUIET_EVENTS:
            _audit_event("provider.message_unhandled", self.model, kind)
        return out

    def _note_usage(self, data: Any) -> None:
        usage = {
            "input_tokens": getattr(data, "input_tokens", None),
            "output_tokens": getattr(data, "output_tokens", None),
            "cache_read_input_tokens": getattr(data, "cache_read_tokens", None),
            "cache_creation_input_tokens": getattr(data, "cache_write_tokens", None),
            "reasoning_tokens": getattr(data, "reasoning_tokens", None),
            # Premium requests this call consumed (the model's multiplier), not dollars.
            "premium_requests": getattr(data, "cost", None),
        }
        self.usage = {key: value for key, value in usage.items() if value is not None}
        if getattr(data, "finish_reason", None) == "length":
            self.stop_reason = "max_tokens"

    def _end_usage(self) -> Usage:
        # OpenAI-style usage: the runtime's ``input_tokens`` counts the whole prompt,
        # cache writes included (live: 15059 input with 15049 written).
        return Usage(
            input_tokens=self.usage.get("input_tokens"),
            output_tokens=self.usage.get("output_tokens"),
            cache_read_tokens=self.usage.get("cache_read_input_tokens"),
            cache_write_tokens=self.usage.get("cache_creation_input_tokens"),
        )

    def finish(self) -> list[Any]:
        """The held-back text (when nothing streamed), the calls, then the end event."""
        if not (self.reply or self.fallback).strip() and not self.calls:
            raise ServerError(f"github copilot sdk returned empty content (model={self.model})")
        out: list[Any] = []
        if not self.reply and self.fallback:
            self.reply = self.fallback
            out.append(StreamDeltaEvent(delta=TextDelta(text=self.fallback, part_index=1)))
        for index, (call_id, name, arguments) in enumerate(self.calls):
            out.append(
                StreamDeltaEvent(
                    delta=ToolCallDelta(
                        input=_arguments_json(arguments),
                        part_index=2 + index,
                        id=call_id,
                        name=name,
                    )
                )
            )
        finish = "length" if self.stop_reason == "max_tokens" else None
        out.append(
            StreamEndEvent(
                finish_reason=finish or ("tool_call" if self.calls else "stop"),
                usage=self._end_usage(),
            )
        )
        return out


def _arguments_json(arguments: Any) -> str:
    """The runtime's parsed arguments as JSON text (a JSON string passes through).

    Raises:
        ServerError: The runtime sent a string that is not JSON (never repaired).
    """
    if arguments is None:
        return "{}"
    if not isinstance(arguments, str):
        return json.dumps(arguments)
    try:
        json.loads(arguments)
    except ValueError as exc:
        raise ServerError(
            f"github copilot sdk sent tool arguments that are not JSON: {exc}"
        ) from exc
    return arguments


def _audit_event(stage: str, model: str, kind: str) -> None:
    """Record a session event the engine does not turn into output (never a silent drop)."""
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    stream_audit(stage, provider=PROVIDER_LABEL, model=model, message_type=kind, subtype="")
