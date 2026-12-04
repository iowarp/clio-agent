"""A model stream's silence is a stall to show, never a deadline that fails the call.

Every provider whose model can think in silence uses this: Claude Code
(:mod:`.claude_code_expiry`) and GitHub Copilot (:mod:`.copilot.sessions`). A reply
may legitimately send nothing for minutes. Live on ``sess_0c5abb1fa9c2``, gpt-6.2-sol
at reasoning effort ``max`` sent no event for 178 s on a 30k-token summary request
while its runtime answered every ``ping``, then streamed the summary. A fixed 120 s
idle deadline burned that call three times and failed the compaction.

So silence is waited on in growing steps (:func:`stall_waits`: ``limits.lm_stall_wait_s``,
doubling to :data:`STALL_MAX_WAIT_S`), each step shown to the person
(:func:`stall_notice`) so they can stop the turn, and each provider decides at each
step from its own liveness signal whether to keep waiting or give up on a dead
transport. Nothing here fails a call because it is slow.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The first silence that counts as a stall (``limits.lm_stall_wait_s``).
STALL_FIRST_WAIT_S = 30.0
#: Each later wait is this much longer than the one before it.
STALL_GROWTH = 2.0
#: The longest single wait. Waits never stop; this keeps a visible notice coming
#: well inside the turn's no-progress window (``limits.turn_timeout_s``, 900 s).
STALL_MAX_WAIT_S = 300.0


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


def stall_notice(provider: str, text: str, **metadata: Any) -> None:
    """Show a stall to the person (and on the record), never to the model."""
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    logger.warning(
        "%s stream stall %s", provider, " ".join(f"{k}={v}" for k, v in metadata.items())
    )
    stream_audit("lm.stream.stall", reason="model_stream_stalled", provider=provider, **metadata)
    try:
        from clio_agent.gact.model_notices import post_model_notice  # noqa: PLC0415

        post_model_notice("model_stream_stall", text, provider=provider, **metadata)
    except (RuntimeError, TimeoutError):
        # after_live_chunks: the emitter loop is gone, or busy past its wait.
        logger.warning("reason=model_stream_stall_notice_failed", exc_info=True)


__all__ = [
    "STALL_FIRST_WAIT_S",
    "STALL_GROWTH",
    "STALL_MAX_WAIT_S",
    "StreamSilence",
    "duration",
    "stall_first_wait_s",
    "stall_notice",
    "stall_waits",
]
