"""What happens when a compaction fails: write the summary again in smaller parts, and
when the proactive one still fails, carry on with the conversation whole.

A summary fails on the model's side (``upstream_error``: a refusal, a stall past the
retries of :mod:`clio_agent.gact.compaction_retry`, a part the model would not take) or
comes back empty (``empty_summary``). Those are retried once with every request filling
:data:`PART_SCALE` of its usual share of the window, and always in parts
(:func:`~clio_agent.gact.compaction_stages.smaller_parts`): a smaller request is less
for the model to refuse or stall on. Each attempt reports its own
``compaction.started``/``failed``/``completed``; the retry is traced and audited typed
(:data:`RETRY_SMALLER_PARTS`). Any other failure (no model wired, a record that could
not be written) is not a size problem and is not retried.

Auto compaction runs between steps before the context fills the window, so the request
it was compacting for still fits. A failure there does not end the turn
(:func:`carry_on`): nothing is folded, the next attempt waits until the context fills
the threshold's share of the room above what it holds now
(:func:`~clio_agent.gact.compaction.compaction_limit`), and the agent is told in its own
context what failed (the reminder ``clio.reminder.compaction_failed_agent``). The person
sees the ``compaction_failed`` notice the compaction wrote. If the context then outgrows
the window, the refusal path compacts again (:mod:`clio_agent.gact.compaction_overflow`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from clio_agent.gact.compaction_trigger import report

__all__ = [
    "AUTO_FAILED_CONTINUED",
    "COMPACTION_FAILED_AGENT_SOURCE",
    "PART_SCALE",
    "RETRY_SMALLER_PARTS",
    "SUMMARY_FAILURES",
    "carry_on",
    "compact_with_fallback",
]

#: Traced when a failed summary is written again in smaller parts.
RETRY_SMALLER_PARTS = "compaction.retry_smaller_parts"
#: Traced when a proactive compaction failed and the turn carries on whole.
AUTO_FAILED_CONTINUED = "compaction.auto_failed_continued"
#: The reminder that tells the agent a proactive compaction failed.
COMPACTION_FAILED_AGENT_SOURCE = "compaction_failed_agent"
#: Errors of the summary itself (the ones a smaller request can change).
SUMMARY_FAILURES = frozenset({"upstream_error", "empty_summary"})
#: The share of its usual room each request of the retry fills.
PART_SCALE = 0.5


def compact_with_fallback(
    run: Callable[[], dict[str, Any]], session: str, scope: str
) -> dict[str, Any]:
    """Run a compaction; when its summary failed, run it once more in smaller parts.

    Raises:
        CompactionError: The failure was not the summary's, or the retry failed too.
    """
    from clio_agent.gact.compaction import CompactionError  # noqa: PLC0415
    from clio_agent.gact.compaction_stages import smaller_parts  # noqa: PLC0415

    try:
        return run()
    except CompactionError as exc:
        if exc.error not in SUMMARY_FAILURES:
            raise
        report(
            RETRY_SMALLER_PARTS,
            session,
            scope=scope,
            error=exc.error,
            message=exc.message,
            part_scale=PART_SCALE,
        )
    with smaller_parts(PART_SCALE):
        return run()


def carry_on(
    guard: Any,
    exc: Any,
    app: Any,
    session: str,
    scope: str,
    *,
    last: int,
    window: int,
    threshold: float,
) -> None:
    """Keep the turn going after a proactive compaction failed (``exc``, a
    :class:`~clio_agent.gact.compaction.CompactionError`): back the next attempt off to
    the room above ``last``, trace it, and tell the agent."""
    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.gact.compaction import compaction_limit  # noqa: PLC0415

    guard.floor = max(guard.floor, last)
    next_at = int(compaction_limit(window, threshold, guard.floor))
    report(
        AUTO_FAILED_CONTINUED,
        session,
        scope=scope,
        error=exc.error,
        message=exc.message,
        prompt_tokens=last,
        context_window=window,
        next_at=next_at,
    )
    text = injections.render(
        COMPACTION_FAILED_AGENT_SOURCE,
        {
            "error": exc.message,
            "used": f"{last:,}",
            "window": f"{window:,}",
            "next_at": f"{next_at:,}",
        },
        app=app,
        session_id=session,
    )
    recorder = getattr(getattr(guard, "loop", None), "recorder", None)
    if text and recorder is not None:
        recorder.injections([(COMPACTION_FAILED_AGENT_SOURCE, injections.fired(text))])
