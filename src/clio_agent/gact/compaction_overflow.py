"""Recover from a request that outgrew the model's context window: hold the delta,
compact what fit, then send both.

Auto compaction runs between steps when the provider's own count of the prompt crosses
the session's threshold of the context window
(:func:`clio_agent.gact.compaction.maybe_autocompact`). That cannot help when one step
jumps past the window at once, when the window is unknown or wrong, or when the
provider cuts its history itself (GitHub Copilot's ``session.truncation``, raised as a
refusal by :mod:`clio_agent.providers.copilot.native_turn`; the Claude Code CLI's
``compact_boundary``, raised by :mod:`clio_agent.providers.claude_code_engine`). The
model then refuses the request (``ContextWindowExceededError``/``ContextLengthError``).

The rule: the last request x fit and the next one y does not. Between two model calls
the loop adds one step (the reply and its tool results), so that step is the delta
y - x. The turn does not end on the refusal:

- the delta is held whole and everything before it (x) is summarized
  (:func:`~clio_agent.gact.compaction_policy.overflow_keep_policy`). The person's
  messages and the working state stay verbatim as in every compaction;
- the summary is written outside any provider conversation, on the loop's model, from
  the replaced segments whole. Every summary request is sized before it is sent, in the
  provider's count against the limit it enforces; a context too large for one request
  is folded in parts that each fit (:mod:`clio_agent.gact.compaction_stages`). Nothing
  is cut;
- the loop then sends the step again: the summary of x, then the delta;
- if that is refused too, the delta alone does not fit beside the summary. The turn
  stops with ``context_window_exceeded`` and its error names the delta: each tool
  result's size and the window (:func:`carry_refusal`). The provider's refusal text
  rides along unchanged;
- a compaction that cannot run or fails is reported typed (the trace and the stream
  audit), and the loop stops with ``context_window_exceeded`` and the refusal text.

The loop retries once per step.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any

from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

#: Traced when a refused request was compacted and the step is sent again.
OVERFLOW_COMPACTED = "context_overflow_compacted"
#: Traced when a refused request could not be compacted (reason in the record).
OVERFLOW_NOT_COMPACTED = "context_overflow_not_compacted"

_MEDIA_TYPES = frozenset({"image", "audio", "video", "document", "binary"})
#: What the step being sent again holds, set by the compaction that kept it whole.
_HELD_DELTA: ContextVar[str] = ContextVar("context_overflow_held_delta", default="")


def _report(stage: str, session: str, /, **fields: Any) -> None:
    trace.event(
        "COMPACT",
        "%s session=%s %s",
        stage,
        session,
        " ".join(f"{k}={v}" for k, v in fields.items()),
    )
    stream_audit(stage, session_id=session, **fields)


def carry_refusal(prediction: Any, refusal: BaseException) -> Any:
    """Put the provider's refusal, verbatim, on the prediction of a loop it stopped,
    and, when the refusal came after the step's history was compacted, what the held
    delta is (``overflow_delta``).

    The turn's ``context_window_exceeded`` error shows both
    (:func:`clio_agent.gact.turn_unfinished.unfinished_turn_error`).
    """
    prediction.provider_error = str(refusal)
    prediction.overflow_delta = _HELD_DELTA.get()
    return prediction


def compact_after_overflow(guard: Any, lm: Any) -> bool:
    """Compact the running scope after the model refused a too-long request, holding
    the newest step (the delta) whole.

    Args:
        guard: The loop's :class:`~clio_agent.gact.compaction.AutoCompactionGuard`; its
            compaction id is updated so the loop re-offers working state.
        lm: The loop's model, which writes the summary outside its conversation.

    Returns:
        Whether the context was compacted (the step can be sent again).
    """
    from clio_agent.arc import history_mode  # noqa: PLC0415
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react_record import arc_scope  # noqa: PLC0415
    from clio_agent.gact.compaction import CompactionError, compact_session_context  # noqa: PLC0415
    from clio_agent.gact.compaction_policy import overflow_keep_policy  # noqa: PLC0415
    from clio_agent.gact.compaction_summarizer import scope_summarizer  # noqa: PLC0415
    from clio_agent.providers.stateful_common import outside_stateful_scope  # noqa: PLC0415

    _HELD_DELTA.set("")
    arc, session, scope = arc_scope()
    app = _ctx.active_app()
    if arc is None or app is None:
        _report(OVERFLOW_NOT_COMPACTED, session, reason="no_context_store")
        return False
    if history_mode.active():
        _report(OVERFLOW_NOT_COMPACTED, session, reason="history_mode")
        return False
    ask = scope_summarizer(app, session, scope, lm)

    def summarize(prompt: str) -> str:
        with outside_stateful_scope():  # not a step of the agent's conversation
            return ask(prompt)

    try:
        with overflow_keep_policy():
            result = compact_session_context(
                app, session, trigger="auto", scope=scope, summarize=summarize
            )
    except CompactionError as exc:
        _report(OVERFLOW_NOT_COMPACTED, session, reason=exc.error, message=exc.message)
        return False
    if not result.get("compacted"):
        _report(OVERFLOW_NOT_COMPACTED, session, reason="nothing_to_compact")
        return False
    guard.compaction_id = str(result["compactions"][-1]["compaction_id"])
    guard.awaiting_measurement = True
    _HELD_DELTA.set(_held_delta(app, session, scope, lm))
    _report(OVERFLOW_COMPACTED, session, scope=scope, compaction_id=guard.compaction_id)
    return True


def _held_delta(app: Any, session: str, scope: str, lm: Any) -> str:
    """The app's sentence naming the held step and its sizes (``""``: no step held)."""
    parts = _delta_parts(app, session, scope)
    if parts is None:
        return ""
    from clio_agent.gact.context import active_react_context_window  # noqa: PLC0415
    from clio_agent.lm.provider_measure import enforced_window  # noqa: PLC0415

    window = enforced_window(active_react_context_window(), str(getattr(lm, "model", "") or ""))
    results, own = parts
    held = "; ".join(results) if results else "no tool results"
    fit = f"the model's {window:,}-token context window" if window else "the model's window"
    return (
        f"Everything before the agent's newest step was summarized, and that step was "
        f"sent again whole beside the summary. It still does not fit {fit}. "
        f"The step holds: {held}; the agent's own text and tool calls, "
        f"{own:,} characters."
    )


def _delta_parts(app: Any, session: str, scope: str) -> tuple[list[str], int] | None:
    from clio_agent.gact.agents.clio_react_record import fold_steps  # noqa: PLC0415
    from clio_agent.gact.agents.context_reader import model_context_segments  # noqa: PLC0415
    from clio_agent.gact.compaction import _open_turn_id  # noqa: PLC0415
    from clio_agent.gact.compaction_policy import newest_step  # noqa: PLC0415

    live = list(app.state.arc.render_working_set(session, scope))
    ids = set(newest_step(live, open_turn_id=_open_turn_id(app, session)))
    if not ids:
        return None
    history = getattr(app.state, "task_history", None)
    held = [s for s in live if s.id in ids]
    results: list[str] = []
    own = 0
    for message in fold_steps(model_context_segments(held, history, session, scope)):
        part: Any
        for part in message.parts:
            kind = str(getattr(part, "type", ""))
            if kind == "tool_result":
                chars = sum(len(getattr(p, "text", "") or "") for p in part.content)
                media = sum(1 for p in part.content if getattr(p, "type", "") in _MEDIA_TYPES)
                extra = f" and {media} attachment(s)" if media else ""
                results.append(f"{part.name} result, {chars:,} characters{extra}")
            elif kind == "tool_call":
                own += len(json.dumps(dict(part.input), ensure_ascii=False, default=str))
            elif kind in ("text", "thinking"):
                own += len(part.text)
            elif kind in _MEDIA_TYPES:
                results.append(f"an attached {kind}")
    return results, own
