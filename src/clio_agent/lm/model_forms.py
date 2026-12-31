"""The two forms of a request and its reply, read for hooks and changed as they said.

The agent loop sends a typed ``Request`` and gets a ``Response``. A module of the engine sends
messages and gets a list of outputs, text or a mapping with ``text``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from clio.hooks.events import AfterModelEvent
from clio.hooks.view import ModelView, ToolCallPart, ViewRole
from clio_agent.hooks import HookOutcome
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.hooks._requests import rebuilt


def config_params(config: Any) -> dict[str, Any]:
    found = {}
    for item in dataclasses.fields(config):
        value = getattr(config, item.name)
        if item.name != "extensions" and value not in (None, (), {}):
            found[item.name] = value if isinstance(value, str | int | float | bool) else str(value)
    return found


def with_view(
    request: Any, before: ModelView, after: ModelView, added: list[Any] | None = None
) -> Any:
    """``request`` as hooks changed its view. ``added`` gets the messages they put at its end."""

    if after == before:
        return request
    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    def add(role: str, text: str) -> Any:
        made = Message(role=role, parts=(TextPart(text=text),))  # type: ignore[arg-type]
        if added is not None:
            added.append(made)
        return made

    messages = rebuilt(request.messages, before, after, add)
    _trace_first_change(request.messages, messages)
    return dataclasses.replace(request, messages=tuple(messages))


def with_params(request: Any, params: dict[str, Any]) -> Any:
    if not params:
        return request
    known = {item.name for item in dataclasses.fields(request.config)}
    if unknown := sorted(set(params) - known):
        record_hook_reason("hook_patch_params_unmapped", params=unknown)
    config = dataclasses.replace(request.config, **{k: v for k, v in params.items() if k in known})
    return dataclasses.replace(request, config=config)


def _trace_first_change(given: Any, made: list[Any]) -> None:
    """From where on a provider cannot reuse what it read before."""

    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    same = 0
    for one, other in zip(given, made, strict=False):
        if one is not other:
            break
        same += 1
    stream_audit("hook.view_changed", first_changed_message=same, messages=len(made))


def changes_last_reply(before: ModelView, after: ModelView) -> bool:
    """Whether the model's own last reply is not in ``after`` as the model gave it."""

    replies = [message for message in before.messages if message.role == ViewRole.assistant]
    return bool(replies) and replies[-1] not in after.messages


def restart_kept_conversation() -> None:
    """Have a provider that keeps the conversation on its side be sent all of it next time.

    It holds its own reply as it wrote it, and is otherwise sent only what came after it.
    """

    from clio_agent.providers.stateful_common import (  # noqa: PLC0415
        note_prefix_reset_for_active_scope,
    )

    note_prefix_reset_for_active_scope("prefix_mismatch")


def read_response(response: Any) -> tuple[str, str, tuple[ToolCallPart, ...]]:
    """A typed reply's thinking, text and calls, as the turn shows them."""

    from clio_agent.gact.agents.clio_react_stream import reply_thinking_and_text  # noqa: PLC0415

    thinking, text, _origin = reply_thinking_and_text(response)
    calls = tuple(
        ToolCallPart(part.id, part.id, part.name, dict(part.input))
        for part in response.message.parts
        if getattr(part, "type", "") == "tool_call"
    )
    return "".join(part.text for part in thinking), text, calls


def read_outputs(outputs: Any) -> tuple[str, str, tuple[ToolCallPart, ...]]:
    """The thinking and the text of a module's reply."""

    first = outputs[0] if isinstance(outputs, list | tuple) and outputs else outputs
    if isinstance(first, Mapping):
        text = first.get("text") or first.get("content") or ""
        return str(first.get("reasoning_content") or ""), str(text), ()
    return "", "" if first is None else str(first), ()


def with_reply(
    response: Any, before: AfterModelEvent, after: AfterModelEvent, *, drop_thoughts: bool
) -> Any:
    """``response`` as the hooks left it, without what the model thought when ``drop_thoughts``."""

    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    from clio_agent.gact.agents.clio_react_stream import reply_thinking_and_text  # noqa: PLC0415

    kept = {call.call_id for call in after.calls}
    others = [
        part
        for part in response.message.parts
        if getattr(part, "type", "") not in ("text", "thinking")
        and (getattr(part, "type", "") != "tool_call" or part.id in kept)
    ]
    thinking = [] if drop_thoughts else reply_thinking_and_text(response)[0]
    text = [TextPart(text=after.text)] if after.text or not (thinking or others) else []
    changed: dict[str, Any] = {
        "message": Message(role="assistant", parts=(*thinking, *text, *others))
    }
    if before.calls and not after.calls:
        changed["finish_reason"] = "stop"
    return dataclasses.replace(response, **changed)


def withheld(outcome: HookOutcome) -> bool:
    """Whether a check that failed closed took the reply away."""

    assert isinstance(outcome.event, AfterModelEvent)
    failed = any(r.failure is not None and "change" in r.applied for r in outcome.records)
    return failed and not outcome.event.calls


def stand_in(value: Any, request: Any) -> Any:
    """A hook's answer as the reply of the form the caller reads."""

    if request is None:
        return list(value) if isinstance(value, list | tuple) else [value]
    from dspy.lm15 import Message, Response, TextPart, Usage  # noqa: PLC0415

    return Response(
        id=None,
        model=request.model,
        message=Message.assistant([TextPart(text=value if isinstance(value, str) else str(value))]),
        finish_reason="stop",
        usage=Usage(),
    )


__all__ = [
    "changes_last_reply",
    "config_params",
    "read_outputs",
    "read_response",
    "restart_kept_conversation",
    "stand_in",
    "with_params",
    "with_reply",
    "with_view",
    "withheld",
]
