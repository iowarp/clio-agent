"""What CLIO adds to a request of the Anthropic Messages API, so that a conversation only grows.

A thinking block of a current Claude model is valid only in the conversation that produced
it: the same system prompt, the same ``tools`` and the same earlier messages. The API checks
that on every request (https://platform.claude.com/docs/en/build-with-claude/preserved-thinking).
What CLIO wants to change after the first request is therefore appended, as the API gives it:

* the system prompt and the ``tools`` are the ones the conversation began with (the *head*,
  :data:`HEAD_KEY`), tools that can be loaded later among them with ``defer_loading``;
* a tool that is offered later, changed or taken away, and an instruction that changed, are a
  ``role: "system"`` message where the change happened (:func:`change_message`), left in place;
* what a behavior says for one request is such a message with ``clear_at``: the model stops
  reading it at the next user message, and it stays in the history.

On top of that every request to a model that runs the check asks the API to leave out a block
that fails it instead of refusing the request, and :func:`note_transformations` records what
was left out as a typed reason, once for each block.

Every tool of CLIO also asks for its arguments as the model writes them (:data:`EAGER_KEY`), so
that the conversation can show them (:mod:`clio_agent.gact.tool_input_stream`). The API then
checks them no longer: the engine reads the finished text strictly, and a call whose text is no
JSON object is refused before the tool runs.

The engine builds the request and reads the reply; :func:`install` puts this module between it
and the wire. Who decides what the head and the changes are is the agent loop
(:mod:`clio_agent.gact.agents.append_only`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator, Mapping, Sequence
from importlib import import_module
from typing import Any

from clio_agent.providers.anthropic_models import (
    appends_changes,
    checks_history,
    effort_levels,
    streams_arguments,
    thinking_off,
)

#: The key of ``Request.config.extensions`` that carries the head. It never reaches the wire.
HEAD_KEY = "clio_request_head"
#: The provider and kind of the continuation state that makes a message a change.
_OWNER, _CHANGE = "clio", "context_change"

#: The field of a tool that has its arguments sent as they are written.
EAGER_KEY = "eager_input_streaming"

BINDING_BETA = "thinking-binding-controls-2026-08-01"
TOOLS_BETA = "inline-tools-2026-09-15"
CLEAR_BETA = "mid-conversation-system-clear-at-2026-08-21"

#: Typed reasons for a thought the API left out, by the reason the API gives.
DROPPED_REASONS = {
    "prefix_binding_mismatch": "thinking_dropped_history_changed",
    "model_binding_mismatch": "thinking_dropped_other_model",
    "organization_binding_mismatch": "thinking_dropped_other_account",
}


# --------------------------------------------------------------------------- #
# a change, as a message of the conversation
# --------------------------------------------------------------------------- #


def change_message(text: str, change: Mapping[str, Any]) -> Any:
    """A harness message that carries ``change``; ``text`` is what a reader of it sees.

    ``change`` has any of ``add`` (rows of ``{"name": ...}`` for a tool of the head, or
    ``{"definition": {...}}``), ``remove`` (names), ``instructions`` (text the model reads
    from here on) and ``once`` (text it reads until the next user message).
    """

    from dspy.lm15 import ContinuationState, Message, TextPart  # noqa: PLC0415

    state = ContinuationState(provider=_OWNER, kind=_CHANGE, data=dict(change))
    return Message(role="developer", parts=(TextPart(text=text),), continuation=(state,))


def change_of(message: Any) -> dict[str, Any] | None:
    """The change a message carries, or ``None`` for any other message."""

    for state in getattr(message, "continuation", None) or ():
        if state.provider == _OWNER and state.kind == _CHANGE:
            return dict(state.data)
    return None


def without_changes(messages: Sequence[Any]) -> list[Any]:
    """``messages`` as every other model is sent them: its prompt and tools are current."""

    if not any(change_of(message) is not None for message in messages):
        return list(messages)
    kept: list[Any] = []
    for message in messages:
        if change_of(message) is not None:
            continue
        if message.role == "developer" and kept and kept[-1].role == "developer":
            kept[-1] = dataclasses.replace(kept[-1], parts=(*kept[-1].parts, *message.parts))
        else:
            kept.append(message)
    return kept


# --------------------------------------------------------------------------- #
# the request
# --------------------------------------------------------------------------- #


def head_of(config: Any) -> dict[str, Any] | None:
    """The head a request config carries."""

    return (getattr(config, "extensions", None) or {}).get(HEAD_KEY)


def with_head(config: Any, head: Mapping[str, Any] | None) -> Any:
    """``config`` with ``head``, or without one."""

    extensions = {k: v for k, v in (config.extensions or {}).items() if k != HEAD_KEY}
    if head is not None:
        extensions[HEAD_KEY] = dict(head)
    return dataclasses.replace(config, extensions=extensions or None)


def betas_for(request: Any) -> list[str]:
    """The beta headers a request needs for what this module puts in it."""

    betas = [BINDING_BETA] if checks_history(request.model) else []
    if appends_changes(request.model):
        changes = [c for c in map(change_of, request.messages) if c is not None]
        if head_of(request.config) or any("once" not in change for change in changes):
            betas.append(TOOLS_BETA)
        if any("once" in change for change in changes):
            betas.append(CLEAR_BETA)
    return betas


def shape(request: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """The engine's ``payload`` of ``request`` in its append-only form."""

    head = payload.pop(HEAD_KEY, None)
    if head is not None:
        _put_head(payload, head)
    payload["messages"] = _messages(request, payload["messages"])
    if streams_arguments(request.model):
        _stream_arguments(payload)
    _put_thinking(request, payload)
    return payload


def _stream_arguments(payload: dict[str, Any]) -> None:
    """Have the arguments of every tool sent as they are written.

    It is said of every tool in every request, the ones that are not streamed too: the tools of
    a conversation may not change. A tool the API runs itself has a ``type`` and no such field.
    """

    if tools := payload.get("tools"):
        payload["tools"] = [_eager(tool) for tool in tools]
    for message in payload["messages"]:
        if message["role"] != "system" or not isinstance(message["content"], list):
            continue
        for block in message["content"]:
            tool = block.get("tool") or {}
            if block["type"] == "tool_addition" and "definition" in tool:
                block["tool"] = {**tool, "definition": _eager(tool["definition"])}


def _eager(tool: Mapping[str, Any]) -> dict[str, Any]:
    ours = tool.get("type", "custom") == "custom"
    return {**tool, EAGER_KEY: True} if ours else dict(tool)


def _put_thinking(request: Any, payload: dict[str, Any]) -> None:
    """The ``thinking`` object as the model takes it; effort says how much it thinks."""

    model, reasoning = request.model, request.config.reasoning
    given = dict(payload.get("thinking") or {})
    if given.get("type") == "enabled":
        if effort_levels(model):  # the engine does not know this model yet: 400 on every one
            given = {"type": "adaptive"}
            payload["output_config"] = {
                **payload.get("output_config", {}),
                "effort": reasoning.effort,
            }
            payload["max_tokens"] -= payload["thinking"]["budget_tokens"]
        elif (request.config.max_tokens or 0) > given["budget_tokens"]:
            # The engine adds the budget to the cap, which is the model's limit already.
            payload["max_tokens"] = request.config.max_tokens
    if reasoning is not None and reasoning.is_off and (off := thinking_off(model)):
        given = {"type": off}
    if checks_history(model):
        if given.get("type", "adaptive") == "adaptive":
            # Asked for by name, or the API would refuse the whole request.
            binding = {"prefix_mismatch_behavior": "drop_block"}
            given = {"type": "adaptive", **given, "block_binding": binding}
        else:  # the setting goes with thinking only: with it off, no earlier thought is sent
            _leave_out_thoughts(payload["messages"])
    if given.get("type") == "adaptive" and "xhigh" in effort_levels(model):
        # What CLIO shows of the thinking. These models send it empty unless asked.
        given.setdefault("display", "summarized")
    if given:
        payload["thinking"] = given


def _leave_out_thoughts(messages: Sequence[dict[str, Any]]) -> None:
    for message in messages:
        if message["role"] == "assistant":
            said = [b for b in message["content"] if "thinking" not in str(b.get("type"))]
            message["content"] = said or [{"type": "text", "text": "(no answer)"}]


def _put_head(payload: dict[str, Any], head: Mapping[str, Any]) -> None:
    system = head.get("system") or ""
    if isinstance(payload.get("system"), list) and system:
        payload["system"] = [*payload["system"][:-1], {**payload["system"][-1], "text": system}]
    elif system:
        payload["system"] = system
    else:
        payload.pop("system", None)
    if tools := head.get("tools"):
        payload["tools"] = [dict(tool) for tool in tools]


def _messages(request: Any, wire: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The wire messages with each change as a system message.

    A system message comes after a user message and before the model's next turn, so the
    changes of a round go after everything else in it.
    """

    made: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []

    def settle() -> None:
        if waiting and made and made[-1]["role"] == "user":
            made.extend(_system_messages(waiting))
            waiting.clear()

    for message, row in zip(request.messages, wire, strict=True):
        change = change_of(message)
        if change is not None:
            waiting.append(change)
            marker: dict[str, Any] = next(
                (b["cache_control"] for b in row["content"] if "cache_control" in b), {}
            )
            if marker and made and made[-1]["content"]:
                made[-1]["content"][-1].setdefault("cache_control", marker)
            continue
        if row["role"] == "assistant":
            settle()
        spoken = [b for b in row["content"] if b.get("type") != "text" or b["text"].strip()]
        made.append({**row, "content": spoken or row["content"]})
    settle()
    return made


def _system_messages(changes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for change in changes:
        if text := change.get("instructions"):
            blocks.append({"type": "text", "text": text})
        for row in change.get("add") or ():
            tool = (
                {"type": "tool_definition", "definition": row["definition"]}
                if "definition" in row
                else {"type": "tool_reference", "name": row["name"]}
            )
            blocks.append({"type": "tool_addition", "tool": tool})
        for name in change.get("remove") or ():
            gone = {"type": "tool_reference", "name": name}
            blocks.append({"type": "tool_removal", "tool": gone})
    made: list[dict[str, Any]] = [{"role": "system", "content": blocks}] if blocks else []
    for change in changes:
        if text := change.get("once"):
            made.append({"role": "system", "clear_at": "next_user_message", "content": text})
    return made


# --------------------------------------------------------------------------- #
# the reply
# --------------------------------------------------------------------------- #

_NOTED: OrderedDict[str, None] = OrderedDict()
_NOTED_MAX = 4096
_NOTED_LOCK = threading.Lock()


def _first_time(key: str) -> bool:
    with _NOTED_LOCK:
        if key in _NOTED:
            _NOTED.move_to_end(key)
            return False
        _NOTED[key] = None
        while len(_NOTED) > _NOTED_MAX:
            _NOTED.popitem(last=False)
        return True


def note_transformations(entries: Any, sent: Sequence[Mapping[str, Any]], model: str) -> None:
    """Record the thoughts the API says it left out of the request ``sent``.

    A block that failed once fails again on every later request, so each is told once: on the
    message of the turn (its ``stream_degradations``), in the trace and in the audit.
    """

    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.stream_fallbacks import record_stream_fallback_note  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    new: dict[str, list[str]] = {}
    for entry in entries or ():
        if not isinstance(entry, Mapping) or entry.get("type") != "thinking_dropped":
            continue
        reason = DROPPED_REASONS.get(str(entry.get("reason") or ""))
        path = str(entry.get("path") or "")
        block = _at(sent, path)
        proof = str(block.get("signature") or block.get("data") or path)
        if reason and _first_time(hashlib.sha256(f"{reason}:{proof}".encode()).hexdigest()):
            new.setdefault(reason, []).append(path)
    app, session = context.active_app(), context.active_session_id() or ""
    for reason, paths in new.items():
        count = f"{len(paths)} earlier thought{'s' if len(paths) != 1 else ''}"
        message = f"{model} answered without {count} (from {paths[0]})."
        trace.event("LM", "%s model=%s blocks=%s", reason, model, ",".join(paths))
        stream_audit("lm.thinking_dropped", reason=reason, model=model, blocks=paths)
        if app is not None:
            record_stream_fallback_note(app, session, reason, message)


def _at(sent: Sequence[Mapping[str, Any]], path: str) -> Mapping[str, Any]:
    found = re.fullmatch(r"messages\.(\d+)\.content\.(\d+)", path)
    try:
        return sent[int(found[1])]["content"][int(found[2])] if found else {}
    except (IndexError, KeyError, TypeError):
        return {}


# --------------------------------------------------------------------------- #
# the engine
# --------------------------------------------------------------------------- #

_INSTALLED = False


def install() -> None:
    """Have the engine's Messages client send and read requests through this module (once)."""

    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True
    AnthropicLM = import_module("dspy._vendor.lm15.providers.anthropic").AnthropicLM  # noqa: N806
    types = import_module("dspy._vendor.lm15.types")

    plain_payload, plain_headers = AnthropicLM._payload, AnthropicLM._headers
    plain_response, plain_events = AnthropicLM.parse_response, AnthropicLM.parse_stream_events

    def payload(self: Any, request: Any, stream: bool) -> dict[str, Any]:
        return shape(request, plain_payload(self, request, stream))

    def headers(self: Any, request: Any = None) -> dict[str, str]:
        made = plain_headers(self, request)
        if request is not None and (betas := betas_for(request)):
            given = [b for b in made.get("anthropic-beta", "").split(",") if b]
            made["anthropic-beta"] = ",".join(dict.fromkeys([*given, *betas]))
        return made

    def told(self: Any, request: Any, message: Any) -> None:
        if isinstance(message, Mapping) and message.get("input_transformations"):
            request = self._wire_request(request)
            sent = payload(self, request, True)["messages"]
            note_transformations(message["input_transformations"], sent, request.model)

    def response(self: Any, request: Any, reply: Any) -> Any:
        told(self, request, reply.json())
        return plain_response(self, request, reply)

    def events(self: Any, request: Any, raw: Any) -> Iterator[Any]:
        if raw.data and raw.event in ("message_start", "message_delta", "content_block_start"):
            data = json.loads(raw.data)
            told(self, request, data.get("message") or data)
            if (data.get("content_block") or {}).get("type") == "thinking":
                # A block whose text is left out is its signature alone. Without a thinking
                # delta the engine would make an empty text of it, and the thought is lost.
                index = int(data.get("index") or 0)
                yield types.StreamDeltaEvent(delta=types.ThinkingDelta(text="", part_index=index))
        yield from plain_events(self, request, raw)

    AnthropicLM._payload, AnthropicLM._headers = payload, headers
    AnthropicLM.parse_response, AnthropicLM.parse_stream_events = response, events


__all__ = [
    "BINDING_BETA",
    "CLEAR_BETA",
    "DROPPED_REASONS",
    "EAGER_KEY",
    "HEAD_KEY",
    "TOOLS_BETA",
    "betas_for",
    "change_message",
    "change_of",
    "head_of",
    "install",
    "note_transformations",
    "shape",
    "with_head",
    "without_changes",
]
