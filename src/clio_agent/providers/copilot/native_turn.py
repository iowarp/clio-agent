"""One Copilot model call folded into lm15 stream events, with native tool calls.

Text and reasoning deltas stream as they arrive. The calls are the runtime's own
``external_tool.requested`` events (its tool-call ids, names and arguments), emitted
as typed ``ToolCallDelta`` events: the reply's text is never read for calls.

The runtime measures its prompt with its own count, which runs well above the tokens
it bills (about 1.4x on long tool histories), and cuts its history when that count
passes its limit. Its ``session.usage_info`` reading (``current_tokens`` of
``token_limit``) rides on the end event's ``provider_data`` so CLIO compacts on the
size the runtime enforces. A ``session.truncation`` or ``session.compaction_complete``
means the runtime dropped history CLIO sent: the call is refused as a context limit
with the runtime's numbers (:class:`.errors.CopilotHistoryTruncatedError`), never
answered over a history CLIO did not choose.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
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

from clio_agent.lm.provider_measure import CONTEXT_LIMIT_KEY, CONTEXT_TOKENS_KEY
from clio_agent.providers.copilot.errors import CopilotHistoryTruncatedError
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
        "session.usage_checkpoint",
        "session.quota_observation",
        "session.info",
        "session.model_change",
        "session.tools_updated",
    }
)
#: The runtime's history-dropping events and the fields of each that say how much went.
_DROPPED_HISTORY_FIELDS: dict[str, tuple[str, ...]] = {
    "session.truncation": (
        "performed_by",
        "token_limit",
        "pre_truncation_tokens_in_messages",
        "post_truncation_tokens_in_messages",
        "tokens_removed_during_truncation",
        "pre_truncation_messages_length",
        "post_truncation_messages_length",
        "messages_removed_during_truncation",
    ),
    "session.compaction_complete": (
        "trigger",
        "token_limit",
        "pre_compaction_tokens",
        "post_compaction_tokens",
        "tokens_removed",
        "pre_compaction_messages_length",
        "messages_removed",
    ),
}


class NativeTurn:
    """Folds one model call's session events into lm15 deltas, usage and its calls."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.reply = ""
        self.fallback = ""
        self.usage: dict[str, Any] = {}
        self.stop_reason = ""
        # The runtime's latest own count of its prompt, and the limit it enforces.
        self.context: dict[str, int] = {}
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
        elif kind == "session.usage_info":
            self._note_context(data)
        elif kind in _DROPPED_HISTORY_FIELDS:
            raise self._dropped_history(kind, data)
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

    def _note_context(self, data: Any) -> None:
        tokens = getattr(data, "current_tokens", None)
        limit = getattr(data, "token_limit", None)
        if isinstance(tokens, int) and isinstance(limit, int) and tokens > 0 and limit > 0:
            self.context = {CONTEXT_TOKENS_KEY: tokens, CONTEXT_LIMIT_KEY: limit}

    def _dropped_history(self, kind: str, data: Any) -> CopilotHistoryTruncatedError:
        """The typed refusal for a history the runtime cut, with every number it gave."""
        numbers = {
            field: _plain(getattr(data, field, None))
            for field in _DROPPED_HISTORY_FIELDS[kind]
            if getattr(data, field, None) is not None
        }
        _audit_event("provider.history_dropped", self.model, kind, numbers)
        said = ", ".join(f"{field}={value}" for field, value in numbers.items())
        refused = CopilotHistoryTruncatedError(
            "GitHub Copilot cut its conversation history to fit the model's prompt budget",
            detail=f"{kind}: {said}" if said else kind,
            error_code=kind,
        )
        before = numbers.get("pre_truncation_tokens_in_messages") or numbers.get(
            "pre_compaction_tokens"
        )
        limit = numbers.get("token_limit")
        if isinstance(before, int) and isinstance(limit, int):
            refused.reading = (before, limit)
        return refused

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
                provider_data=dict(self.context) or None,
            )
        )
        return out


def _arguments_json(arguments: Any) -> str:
    """The runtime's parsed arguments as a JSON object string (a JSON string passes through).

    Raises:
        ServerError: The runtime sent arguments that are not a JSON object (never repaired).
    """
    if arguments is None:
        return "{}"
    if isinstance(arguments, Mapping):
        return json.dumps(dict(arguments))
    if not isinstance(arguments, str):
        raise ServerError(
            f"github copilot sdk sent non-object tool arguments: {type(arguments).__name__}"
        )
    try:
        parsed = json.loads(arguments)
    except ValueError as exc:
        raise ServerError(
            f"github copilot sdk sent tool arguments that are not JSON: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ServerError(
            f"github copilot sdk sent non-object tool arguments: {type(parsed).__name__}"
        )
    return arguments


def _plain(value: Any) -> Any:
    """A field value as plain JSON (an SDK enum as its value)."""
    return (
        value
        if isinstance(value, int | str | float | bool)
        else str(getattr(value, "value", value))
    )


def _audit_event(stage: str, model: str, kind: str, numbers: dict[str, Any] | None = None) -> None:
    """Record a session event the engine does not turn into output (never a silent drop)."""
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    stream_audit(
        stage,
        provider=PROVIDER_LABEL,
        model=model,
        message_type=kind,
        subtype="",
        **(numbers or {}),
    )
