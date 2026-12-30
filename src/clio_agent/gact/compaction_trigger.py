"""Size auto compaction by what the next request will hold, and hold its delta whole.

Auto compaction runs between ReAct steps (:func:`clio_agent.gact.compaction.maybe_autocompact`).
Its count is the provider's own count of the last request (x). Since that request the
loop recorded one step: the model's reply and its tool results. The next request is x
plus that step, the delta. Comparing x alone with the limit let a large step reach the
provider past the threshold, and pushed tools to cap their results to the room left
below it (``room_floor``, :mod:`clio_agent.tools.result_room`), which cut agent data.

:func:`crosses` adds the delta, sized in the provider's characters per token
(:mod:`clio_agent.lm.provider_measure`). When x is under the limit and x plus the delta
is not, the step is held whole and only x is summarized
(:func:`~clio_agent.gact.compaction_policy.overflow_keep_policy`), as after a refusal
(:mod:`clio_agent.gact.compaction_overflow`) but before anything is sent. The crossing is
traced and audited typed (:data:`PROJECTED`). The summary reads only the segments it
replaces (:func:`held_summarizer`), so the held step is not summarized as well.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from typing import Any

from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

__all__ = [
    "PROJECTED",
    "compact_auto",
    "crosses",
    "delta_description",
    "held_summarizer",
    "newest_step_messages",
    "report",
]

#: Traced when the last request fit under the limit but adding the newest step does not.
PROJECTED = "compaction_projected"


def report(stage: str, session: str, /, **fields: Any) -> None:
    """Trace and audit one typed compaction stage."""
    trace.event(
        "COMPACT",
        "%s session=%s %s",
        stage,
        session,
        " ".join(f"{k}={v}" for k, v in fields.items()),
    )
    stream_audit(stage, session_id=session, **fields)


def newest_step_messages(app: Any, session: str, scope: str) -> list[Any]:
    """The newest step of the open turn as the model reads it (``[]``: no step yet)."""
    from clio_agent.gact.agents.clio_react_record import fold_steps  # noqa: PLC0415
    from clio_agent.gact.agents.context_reader import model_context_segments  # noqa: PLC0415
    from clio_agent.gact.compaction import _open_turn_id  # noqa: PLC0415
    from clio_agent.gact.compaction_policy import newest_step  # noqa: PLC0415

    live = list(app.state.arc.render_working_set(session, scope))
    ids = set(newest_step(live, open_turn_id=_open_turn_id(app, session)))
    if not ids:
        return []
    history = getattr(app.state, "task_history", None)
    held = [s for s in live if s.id in ids]
    return list(fold_steps(model_context_segments(held, history, session, scope)))


def crosses(guard: Any, app: Any, session: str, scope: str, last: int, limit: float) -> bool:
    """Whether the next request (``last`` plus the newest step) reaches ``limit``.

    The step's records are flushed first (the request barrier does the same right
    after), so the step read is the one the next request sends.
    """
    from clio_agent.gact.compaction_stages import CHARS_PER_TOKEN  # noqa: PLC0415
    from clio_agent.gact.highway_writer import flush_session  # noqa: PLC0415
    from clio_agent.lm.provider_measure import chars_per_token, part_chars  # noqa: PLC0415

    flush_session(app, session, report=False)  # ordering only; the request barrier reports
    messages = newest_step_messages(app, session, scope)
    chars = sum(part_chars(p) for m in messages for p in m.parts)
    if not chars:
        return False
    model = _model(guard)
    delta = int(chars / chars_per_token(CHARS_PER_TOKEN, model))
    if last + delta < limit:
        return False
    report(
        PROJECTED,
        session,
        scope=scope,
        prompt_tokens=last,
        delta_tokens=delta,
        delta_chars=chars,
        limit=int(limit),
        model=model,
    )
    return True


def _model(guard: Any) -> str:
    lm = getattr(getattr(guard, "loop", None), "lm", None)
    if lm is None:
        from clio_agent.gact.runtime.ambient_lm import resolve_active_lm  # noqa: PLC0415

        lm = resolve_active_lm(site="compaction_trigger.crosses")
    return str(getattr(lm, "model", "") or "")


def held_summarizer(app: Any, session: str, scope: str, lm: Any) -> Callable[[str], str]:
    """Summarizes only the segments a compaction replaces, on ``lm``, outside any
    provider conversation: what a compaction that holds the newest step whole sends."""
    from clio_agent.gact.compaction_summarizer import scope_summarizer  # noqa: PLC0415
    from clio_agent.providers.stateful_common import outside_stateful_scope  # noqa: PLC0415

    ask = scope_summarizer(app, session, scope, lm)

    def summarize(prompt: str) -> str:
        with outside_stateful_scope():  # not a step of the agent's conversation
            return ask(prompt)

    return summarize


def compact_auto(guard: Any, app: Any, session: str, scope: str, *, held: bool) -> dict[str, Any]:
    """Run one auto compaction, holding the newest step whole when ``held``, with the
    retry in smaller parts (:func:`~clio_agent.gact.compaction_fallback.compact_with_fallback`).

    Raises:
        CompactionError: The compaction failed, after its retry when that applies.
    """
    from clio_agent.gact.compaction import compact_session_context  # noqa: PLC0415
    from clio_agent.gact.compaction_fallback import compact_with_fallback  # noqa: PLC0415
    from clio_agent.gact.compaction_policy import overflow_keep_policy  # noqa: PLC0415

    lm = getattr(getattr(guard, "loop", None), "lm", None) if held else None
    summarize = held_summarizer(app, session, scope, lm) if lm is not None else guard.summarize
    run = partial(
        compact_session_context, app, session, trigger="auto", scope=scope, summarize=summarize
    )
    with overflow_keep_policy() if held else nullcontext():
        return compact_with_fallback(run, session, scope)


def compact_as_asked(guard: Any, app: Any, session: str, scope: str) -> bool:
    """Run the compaction a plugin asked for (``host.context.compact``), if one did.

    One that fails is audited and the turn goes on: the context is whole and not too full.
    """
    from clio.hooks.words import CompactReason  # noqa: PLC0415
    from clio_agent.gact.compaction import (  # noqa: PLC0415
        AUDIT_AUTO_FAILED,
        AUDIT_AUTO_SKIPPED,
        CompactionError,
        compact_session_context,
    )
    from clio_agent.gact.compaction_audit import stream_audit  # noqa: PLC0415
    from clio_agent.gact.compaction_fallback import compact_with_fallback  # noqa: PLC0415
    from clio_agent.plugin_host.context import take_asked_compaction  # noqa: PLC0415

    focus = take_asked_compaction(app, session)
    if focus is None:
        return False
    run = partial(
        compact_session_context,
        app,
        session,
        trigger="auto",
        focus=focus,
        scope=scope,
        # The loop's own request has no place for a focus.
        summarize=None if focus else guard.summarize,
        reason=CompactReason.asked,
    )
    try:
        result = compact_with_fallback(run, session, scope)
    except CompactionError as exc:
        stream_audit(AUDIT_AUTO_FAILED, session_id=session, error=exc.error, message=exc.message)
        return True
    if result["compacted"]:
        guard.compaction_id = str(result["compactions"][-1]["compaction_id"])
        guard.awaiting_measurement = True
    else:
        stream_audit(AUDIT_AUTO_SKIPPED, reason=result["reason"], session_id=session)
    return True


def delta_description(app: Any, session: str, scope: str) -> tuple[list[str], int] | None:
    """The held step's tool results (name and size) and the characters of the agent's
    own text and calls (``None``: no step held)."""
    from clio_agent.lm.provider_measure import MEDIA_TYPES  # noqa: PLC0415

    messages = newest_step_messages(app, session, scope)
    if not messages:
        return None
    results: list[str] = []
    own = 0
    for message in messages:
        part: Any
        for part in message.parts:
            kind = str(getattr(part, "type", ""))
            if kind == "tool_result":
                chars = sum(len(getattr(p, "text", "") or "") for p in part.content)
                media = sum(1 for p in part.content if getattr(p, "type", "") in MEDIA_TYPES)
                extra = f" and {media} attachment(s)" if media else ""
                results.append(f"{part.name} result, {chars:,} characters{extra}")
            elif kind == "tool_call":
                own += len(json.dumps(dict(part.input), ensure_ascii=False, default=str))
            elif kind in ("text", "thinking"):
                own += len(part.text)
            elif kind in MEDIA_TYPES:
                results.append(f"an attached {kind}")
    return results, own
