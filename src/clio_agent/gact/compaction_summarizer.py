"""The compaction summarizer: the agent's own context, plus the checkpoint request.

The checkpoint is written by the model over exactly what the agent sees: its system
text, its tools and its messages (the request, every message the person typed, the
plan, the todos, an earlier checkpoint at the head), followed by one user message, the
rendered compaction prompt (``clio_agent.compaction_prompt``).

Inside a loop (the automatic trigger) that request is the agent's next request with the
compaction prompt appended, sent on the loop's own model: a provider that keeps the
conversation (``claude_code``, Codex) is sent only the new messages, and any prefix
cache (Anthropic, OpenAI, vLLM, LM Studio) serves the rest. The tools stay declared and
the config unchanged, because changing either invalidates a provider's cached prefix;
the prompt says the reply is text and runs no tools. A model that answers with a tool
call and no text is asked once more with tool use turned off (``tool_choice`` none, the
tools still declared), traced :data:`TOOL_CALL_REASON`; an empty reply after that fails
the compaction typed (``empty_summary``). Before this, the summary ran
through the host's legacy chat module with the history pasted into one question: no
cache (0 and 789 cached tokens on the H5 compactions, against 33k to 158k on the agent
steps around them) and no sight of the request it was summarizing
(``docs/design/compaction-review-2026-11.md``).

Outside a loop (the manual trigger between turns, and the recovery from a refused
request in :mod:`clio_agent.gact.compaction_overflow`) no conversation is kept to
continue, so the segments the compaction replaces are read once and sent with the
prompt on the session's model.

Whatever the trigger, the summary request fits: it is sized before it is sent, in the
provider's own count against the limit the provider enforces, and a context that does
not fit one request is folded in parts that each fit, each with the checkpoint so far
(:mod:`clio_agent.gact.compaction_stages`). Nothing is cut from what the checkpoint is
written from.

The summary runs at its own reasoning effort, ``compaction.summary_thinking_level``
(:mod:`clio_agent.gact.compaction_effort`), never above the loop's: at the loop's plan
effort (``max``) one compaction blocked a turn for 7.5 min. When that lowers the
effort the model is a separate lease, and the whole request goes one-shot, outside the
loop's provider conversation; the loop's cached prefix is given up for a reply that
comes minutes sooner. Every summary request states the generation settings of the
model it goes to (its effort included).

Every summary request streams its reply and traces its progress on the semantic trace
(:mod:`clio_agent.gact.compaction_progress`): sent, arriving, ended.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:  # the model stack loads with a turn, not with the app (lazy imports)
    from dspy.lm15 import Message, Request, Response

__all__ = [
    "TOOL_CALL_REASON",
    "Summarize",
    "loop_summarizer",
    "raise_if_stopped",
    "reply_text",
    "scope_summarizer",
    "summarizing",
]

#: Writes the checkpoint for one rendered compaction prompt.
Summarize = Callable[[str], str]
#: Traced when the summarizer's reply is a tool call with no text, and it is asked again.
TOOL_CALL_REASON = "compaction_summary_tool_call"


def reply_text(response: Response) -> str:
    """The visible text of the summarizer's reply (thinking and tool calls left out)."""
    from clio_agent.gact.agents.clio_react_stream import reply_thinking_and_text  # noqa: PLC0415

    _thinking, text, _origin = reply_thinking_and_text(response)
    return text


def _ask(lm: Any, request: Request) -> str:
    """The reply's text; a reply that is only a tool call is asked once more with tool
    use off (the tools stay declared: a provider rejects tool history without them)."""
    from dataclasses import replace  # noqa: PLC0415

    from dspy.lm15 import ToolChoice  # noqa: PLC0415

    from clio_agent.gact.compaction_progress import streamed_reply  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415

    response = streamed_reply(lm, request)  # its progress on the semantic trace
    text = reply_text(response)
    if text.strip() or not response.tool_calls:
        return text
    trace.event(
        "COMPACT",
        "%s tools=%s; asked again with tool_choice none",
        TOOL_CALL_REASON,
        ",".join(str(getattr(c, "name", "")) for c in response.tool_calls),
    )
    stream_audit(TOOL_CALL_REASON, model=str(getattr(lm, "model", "")))
    retry = replace(request, config=replace(request.config, tool_choice=ToolChoice(mode="none")))
    return reply_text(streamed_reply(lm, retry))


def raise_if_stopped(exc: BaseException) -> None:
    """Re-raises ``exc`` when it is the turn's own stop (the person stopped the turn while
    the summary was written, or waited to be sent again): a stop, not a failed summary."""
    from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415

    if isinstance(exc, _TurnCancelled):
        raise exc


def _with_prompt(messages: Any, prompt: str) -> tuple[Message, ...]:
    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    return (*messages, Message(role="user", parts=(TextPart(text=prompt),)))


def loop_summarizer(lm: Callable[[], Any], next_request: Callable[[], Request]) -> Summarize:
    """The summarizer of a running loop: its next request, plus the compaction prompt.

    A request too large for the model is folded in parts outside the loop's provider
    conversation (:func:`~clio_agent.gact.compaction_stages.fold_to_fit`), so the
    checkpoint is written whatever the size.

    Args:
        lm: The loop's current model (its provider conversation is continued).
        next_request: Builds the request the loop would send now, without committing
            input or recording anything.
    """

    def summarize(prompt: str) -> str:
        from dspy.lm15 import Request  # noqa: PLC0415

        from clio_agent.gact.compaction_effort import summary_model  # noqa: PLC0415
        from clio_agent.gact.compaction_stages import fold_to_fit  # noqa: PLC0415
        from clio_agent.lm.append_only_wire import head_of, with_head  # noqa: PLC0415
        from clio_agent.lm.provider_measure import request_chars  # noqa: PLC0415

        base = next_request()
        with summary_model(lm()) as (leased, switched):
            model = _for_summary(leased)
            # At its own effort the summary is not a step of the loop's conversation
            # (a provider keeps one per model and effort): it goes one-shot.
            request = Request(
                model=base.model,
                system=base.system,
                messages=_with_prompt(base.messages, prompt),
                tools=base.tools,
                config=with_head(_generation(model), head_of(base.config))
                if switched
                else base.config,
            )
            window, rate = _sizing(model)
            return fold_to_fit(
                _one_shot(model),
                base.messages,
                prompt,
                window=window,
                rate=rate,
                whole=(lambda: _ask_outside(model, request))
                if switched
                else (lambda: _ask(model, request)),
                whole_chars=request_chars(request),
            )

    return summarize


def _for_summary(lm: Any) -> Any:
    """``lm`` as the model of a compaction: hooks on its requests are told what they are for."""
    from clio.hooks.words import Purpose  # noqa: PLC0415
    from clio_agent.lm.model_points import with_points  # noqa: PLC0415

    return with_points(lm, Purpose.compaction)


def _generation(lm: Any) -> Any:
    """The request ``Config`` of ``lm``'s own generation settings (its effort included).

    An explicit request does not inherit the LM's kwargs
    (:mod:`clio_agent.lm.request_config`), so a summary request states them as the
    loop's requests do.
    """
    from clio_agent.lm.request_builder import sendable_lm_kwargs  # noqa: PLC0415
    from clio_agent.lm.request_config import config_from_lm_kwargs  # noqa: PLC0415

    return config_from_lm_kwargs(sendable_lm_kwargs(lm))


def _ask_outside(lm: Any, request: Request) -> str:
    from clio_agent.providers.stateful_common import outside_stateful_scope  # noqa: PLC0415

    with outside_stateful_scope():
        return _ask(lm, request)


def _sizing(lm: Any) -> tuple[int, float]:
    """``(window, chars per token)`` a summary request on ``lm`` is sized by: the
    session's window bounded by the limit the provider enforced, and the provider's
    measured characters per token (:mod:`clio_agent.lm.provider_measure`)."""
    from clio_agent.gact.compaction_stages import CHARS_PER_TOKEN  # noqa: PLC0415
    from clio_agent.gact.context import active_react_context_window  # noqa: PLC0415
    from clio_agent.lm.provider_measure import chars_per_token, enforced_window  # noqa: PLC0415

    model = str(getattr(lm, "model", "") or "")
    return (
        enforced_window(active_react_context_window(), model),
        chars_per_token(CHARS_PER_TOKEN, model),
    )


def _one_shot(lm: Any) -> Callable[[tuple[Message, ...]], str]:
    """Sends plain messages on ``lm`` at its own settings, outside any provider
    conversation. What the model thought in the conversation stays there: its thoughts are
    valid only in the conversation that produced them."""

    def send(messages: tuple[Message, ...]) -> str:
        from dspy.lm15 import Request  # noqa: PLC0415

        from clio_agent.lm.append_only_wire import without_changes  # noqa: PLC0415
        from clio_agent.lm.model_routes import without_thoughts  # noqa: PLC0415

        spoken = tuple(
            without_thoughts(message)
            for message in without_changes(messages)
            if any(part.type != "thinking" for part in message.parts)
        )
        request = Request(model=lm.model, messages=spoken, config=_generation(lm))
        return _ask_outside(lm, request)

    return send


#: The live ids the running compaction summarizes (``()``: the whole scope).
_SUMMARIZED: ContextVar[tuple[str, ...]] = ContextVar("compaction_summarized", default=())


@contextmanager
def summarizing(ids: tuple[str, ...]) -> Iterator[None]:
    """Within this block a :func:`scope_summarizer` reads only the segments ``ids``."""
    token = _SUMMARIZED.set(tuple(ids))
    try:
        yield
    finally:
        _SUMMARIZED.reset(token)


def scope_summarizer(app: Any, sid: str, scope: str, lm: Any) -> Summarize:
    """The summarizer outside a loop: on ``lm``, the segments the compaction replaces
    (:func:`summarizing`; else the scope's whole context), read once and folded in
    parts when one request cannot hold them
    (:func:`~clio_agent.gact.compaction_stages.fold_to_fit`). Nothing is cut."""
    from clio_agent.gact.agents.clio_react_record import fold_steps  # noqa: PLC0415
    from clio_agent.gact.agents.context_reader import model_context_segments  # noqa: PLC0415
    from clio_agent.gact.compaction_effort import summary_model  # noqa: PLC0415
    from clio_agent.gact.compaction_stages import fold_to_fit  # noqa: PLC0415

    def summarize(prompt: str) -> str:
        # The loop's own read, with the app's content resolver for confirmed input.
        segments = app.state.arc.context_view(sid, scope).segments
        if wanted := set(_SUMMARIZED.get()):
            segments = tuple(s for s in segments if s.id in wanted)
        history = getattr(app.state, "task_history", None)
        messages = fold_steps(model_context_segments(segments, history, sid, scope))
        with summary_model(lm, sid) as (leased, _switched):
            model = _for_summary(leased)
            window, rate = _sizing(model)
            return fold_to_fit(_one_shot(model), messages, prompt, window=window, rate=rate)

    return summarize
