"""A model stream's silence is waited on quietly, and only a call that is ended is shown.

Every provider whose model can think in silence uses this: Claude Code
(:mod:`.claude_code_expiry`) and GitHub Copilot (:mod:`.copilot.sessions`). A reply
may legitimately send nothing for minutes. Live on ``sess_0c5abb1fa9c2``, gpt-6.2-sol
at reasoning effort ``max`` sent no event for 178 s on a 30k-token summary request
while its runtime answered every ``ping``, then streamed the summary. A fixed 120 s
idle deadline burned that call three times and failed the compaction.

So silence is waited on in growing steps (:func:`stall_waits`: ``limits.lm_stall_wait_s``,
doubling to :data:`STALL_MAX_WAIT_S`), and each provider decides at each step from its
own liveness signal whether to keep waiting or give up on a dead transport. A step the
call keeps waiting through is recorded only (:func:`stall_waiting`: log, stream audit,
turn progress). A model thinking in silence is working, not stalled, so the person sees
no row for it: a warning after almost every tool group of a max-effort turn told them
nothing was wrong. The person is told (:func:`stall_notice`) only when the call is
ended, resent, or its runtime stops answering. That row says "trying again" only while
another try is under way: once a later try answers (:func:`settle_stall_notices`) or
the turn ends, it is put in the past tense, live, on reload and in an export.

A runtime that answers its pings does not prove its model request is alive. Live on
OpenSEMBA take ``sess_aeed13e8c50b`` a Copilot call sent nothing for 15 min while
its runtime answered, until the turn's 900 s no-progress guard ended the whole
subagent. A provider that can tell model output from its runtime's bookkeeping
therefore fails a call whose model has sent no output for
:func:`stream_silence_limit_s` as a retryable timeout. That limit is on silence
only: a call that keeps streaming output is never cut off.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The first silence that counts as a stall (``limits.lm_stall_wait_s``).
STALL_FIRST_WAIT_S = 30.0
#: Each later wait is this much longer than the one before it.
STALL_GROWTH = 2.0
#: The longest single wait. Waits never stop; each one marks the turn as progressing
#: (:func:`stall_waiting`), so this keeps that mark well inside the turn's no-progress
#: window (``limits.turn_timeout_s``, 900 s).
STALL_MAX_WAIT_S = 300.0
#: The longest a model may send no output before its call fails as a retryable timeout
#: (``limits.lm_stream_silence_s``), for providers that tell output from bookkeeping.
STREAM_SILENCE_LIMIT_S = 300.0


def stall_first_wait_s() -> float:
    """``limits.lm_stall_wait_s`` / ``CLIO_LM_STALL_WAIT_S``: silence before the first stall."""
    from clio_agent import conf  # noqa: PLC0415

    try:
        value = conf.resolve(
            "limits.lm_stall_wait_s",
            env="CLIO_LM_STALL_WAIT_S",
            default=STALL_FIRST_WAIT_S,
            cast=conf.as_float,
        )
    except (ValueError, TypeError):
        return STALL_FIRST_WAIT_S
    return value if value > 0 else STALL_FIRST_WAIT_S


def stream_silence_limit_s() -> float:
    """``limits.lm_stream_silence_s`` / ``CLIO_LM_STREAM_SILENCE_S``: the longest model silence.

    Above the longest legitimate silence seen (178 s at effort ``max``) and well
    inside the turn's no-progress window, so a silent call fails as a retryable
    provider timeout before the guard ends the whole turn.
    """
    from clio_agent import conf  # noqa: PLC0415

    try:
        value = conf.resolve(
            "limits.lm_stream_silence_s",
            env="CLIO_LM_STREAM_SILENCE_S",
            default=STREAM_SILENCE_LIMIT_S,
            cast=conf.as_float,
        )
    except (ValueError, TypeError):
        return STREAM_SILENCE_LIMIT_S
    return value if value > 0 else STREAM_SILENCE_LIMIT_S


def stall_waits(first_s: float) -> Iterator[float]:
    """The growing waits of one call's stall ladder: ``first``, x2, x2 ... capped, endless."""
    wait = first_s
    cap = max(first_s, STALL_MAX_WAIT_S)
    while True:
        yield wait
        wait = min(wait * STALL_GROWTH, cap)


@dataclass(frozen=True)
class StreamSilence:
    """Relayed in place of a message: the stream has been silent for ``silent_s`` and the
    relay keeps waiting ``next_wait_s`` longer. Never part of the reply."""

    silent_s: float
    next_wait_s: float


def duration(seconds: float) -> str:
    """``seconds`` for a person: ``45 s``, ``3 min``, ``3 min 20 s``."""
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s"
    minutes, rest = divmod(whole, 60)
    return f"{minutes} min" if not rest else f"{minutes} min {rest} s"


def _record(provider: str, level: int, metadata: dict[str, Any]) -> None:
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    logger.log(
        level, "%s stream stall %s", provider, " ".join(f"{k}={v}" for k, v in metadata.items())
    )
    stream_audit("lm.stream.stall", reason="model_stream_stalled", provider=provider, **metadata)


def stall_waiting(provider: str, **metadata: Any) -> None:
    """Record a silence the call keeps waiting through; never shown to the person.

    It still counts as the turn's progress, as the notice row it replaced did, so the
    turn's no-progress guard ends no call the ladder is still waiting on.
    """
    _record(provider, logging.INFO, metadata)
    from clio_agent.gact.context import active_session_id  # noqa: PLC0415
    from clio_agent.runtime.commitment_activity import note_progress  # noqa: PLC0415

    note_progress(active_session_id() or "")


def stall_notice(
    provider: str,
    text: str | Callable[[int], str],
    *,
    repeat_key: str = "",
    settled_text: Callable[[int, str], str | None] | None = None,
    **metadata: Any,
) -> None:
    """Show a call that was ended or resent to the person (and on the record), never to
    the model. A silence the call keeps waiting through is :func:`stall_waiting`.

    With a ``repeat_key``, the same failure on the call's next try updates the row
    instead of adding one: ``text(n)`` is the row after ``n`` tries in a row. With
    ``settled_text``, the row is put in the past tense once the call succeeds
    (:func:`settle_stall_notices`) or the turn ends: ``settled_text(n, outcome)``.
    """
    _record(provider, logging.WARNING, metadata)
    text_for = text if callable(text) else (lambda _tries: text)
    try:
        from clio_agent.gact.model_notices import post_repeated_model_notice  # noqa: PLC0415

        post_repeated_model_notice(
            "model_stream_stall",
            repeat_key,
            text_for,
            settled_text=settled_text,
            provider=provider,
            **metadata,
        )
    except (RuntimeError, TimeoutError):
        # after_live_chunks: the emitter loop is gone, or busy past its wait.
        logger.warning("reason=model_stream_stall_notice_failed", exc_info=True)


def settle_stall_notices(provider: str, match: Callable[[str], bool]) -> None:
    """A call succeeded: its stall rows whose ``repeat_key`` ``match``es now say it answered.

    Cheap when the call had no stall notice, so a provider calls it after every call.
    """
    try:
        from clio_agent.gact.model_notices import settle_model_notices  # noqa: PLC0415

        if settle_model_notices("model_stream_stall", match):
            logger.info("%s stream stall settled outcome=answered", provider)
    except (RuntimeError, TimeoutError):
        logger.warning("reason=model_stream_stall_settle_failed", exc_info=True)


def call_tries() -> int:
    """How many times one model call is tried: the first try plus DSPy's retries."""
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415

    return lm_retries() + 1


_GPT_FAMILY = re.compile(r"^gpt-(\d+(?:\.\d+)*)-([a-z]+)$")
_CLAUDE_FAMILY = re.compile(r"^claude-([a-z]+)-(\d+)(?:[-.](\d{1,2}))?(?:-\d{8})?$")


def model_name(model: str) -> str:
    """A model id as people read it: ``gpt-6.2-sol`` is ``GPT-6.2 Sol``.

    Only spelling: an id outside the known families is shown as it is.
    """
    concise = model.rsplit("/", 1)[-1]
    lowered = concise.lower()
    if gpt := _GPT_FAMILY.match(lowered):
        return f"GPT-{gpt[1]} {gpt[2].capitalize()}"
    if claude := _CLAUDE_FAMILY.match(lowered):
        version = f"{claude[2]}.{claude[3]}" if claude[3] else claude[2]
        return f"Claude {claude[1].capitalize()} {version}"
    return concise or model


def retry_notice_text(waiting: str, ended: str, tried: int, limit: int) -> str:
    """One stall notice for a call that is tried up to ``limit`` times, after ``tried`` tries.

    ``waiting`` says what happened while another try follows ("GPT-6.2 Sol has sent
    nothing for 12 s"); ``ended`` says it once the tries are spent ("GPT-6.2 Sol sent
    nothing for 12 s"). The reply's own failure row says that the reply stopped and
    offers Retry, so the last notice only counts the tries.
    """
    if tried < limit:
        return f"{waiting}. Trying again ({tried + 1} of {limit})…"
    return ended_text(ended, tried)


def ended_text(ended: str, tried: int) -> str:
    """``ended`` counting the tries it happened on: "… for 12 s on 3 tries."."""
    return f"{ended} on {tried} tries." if tried > 1 else f"{ended}."


def ordinal(number: int) -> str:
    """``2`` as ``2nd``."""
    if 10 <= number % 100 <= 20:
        return f"{number}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def retry_settled_text(ended: str, tried: int, limit: int, outcome: str) -> str | None:
    """A retrying stall notice in the past tense, once its call is over.

    ``"answered"``: the next try succeeded ("GPT-6.2 Sol sent nothing for 12 s; the
    2nd try answered."). Anything else (the turn was stopped, or ended another way)
    only counts the tries that went silent. ``None`` once the tries were spent: that
    row is already final.
    """
    if limit and tried >= limit:
        return None
    if outcome == "answered":
        return f"{ended}; the {ordinal(tried + 1)} try answered."
    return ended_text(ended, tried)


__all__ = [
    "STALL_FIRST_WAIT_S",
    "STALL_GROWTH",
    "STALL_MAX_WAIT_S",
    "STREAM_SILENCE_LIMIT_S",
    "StreamSilence",
    "call_tries",
    "duration",
    "ended_text",
    "model_name",
    "ordinal",
    "retry_notice_text",
    "retry_settled_text",
    "settle_stall_notices",
    "stall_first_wait_s",
    "stall_notice",
    "stall_waiting",
    "stall_waits",
    "stream_silence_limit_s",
]
