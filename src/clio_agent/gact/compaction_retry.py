"""Resend one summary request after a transient provider failure: never lose the fold.

On ``sess_0c5abb1fa9c2`` (GitHub Copilot, gpt-6.2-sol) part 1 of a two-part staged
fold was written in 365 s; part 2 then timed out three times and the compaction failed
``upstream_error``. The part-1 checkpoint was thrown away with it, and the turn ended
``context_window_exceeded``: one failed request ended a conversation that was being
carried back inside its window.

:func:`until_sent` sends a request again when the provider failed it transiently
(:func:`transient_errors`: a timeout, a dropped or cut connection, a server error or
rate limit), keeping every checkpoint already written. Between attempts it waits the
stall ladder (:func:`clio_agent.providers.stream_stall.stall_waits`), shows each retry
to the person (``compaction_retry``) and traces it (:data:`STAGE_RETRY`, and
``request.retry`` on the semantic trace, :mod:`clio_agent.gact.compaction_progress`,
with each attempt's part and number on its other progress events). There is no
attempt cap: the wait ends when the person stops the turn (the turn's own
cancellation). Every other error (a refusal, bad credentials, an invalid request)
propagates at once, typed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

from clio_agent.providers.stream_stall import duration, stall_first_wait_s, stall_waits
from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

__all__ = ["STAGE_RETRY", "transient_errors", "until_sent"]

#: Traced for each resend of a summary request after a transient failure.
STAGE_RETRY = "compaction_stage_retry"

_SLICE_S = 0.25

T = TypeVar("T")


def transient_errors() -> tuple[type[BaseException], ...]:
    """The provider failures a resend of the same request can get past."""
    from dspy.lm15 import (  # noqa: PLC0415
        RateLimitError,
        ServerError,
        StreamAssemblyError,
        TransportError,
    )
    from dspy.lm15 import TimeoutError as LM15Timeout  # noqa: PLC0415
    from dspy.utils.exceptions import (  # noqa: PLC0415
        LMRateLimitError,
        LMServerError,
        LMStreamAssemblyError,
        LMTimeoutError,
        LMTransportError,
    )

    return (
        LMTimeoutError,
        LMTransportError,
        LMStreamAssemblyError,
        LMServerError,
        LMRateLimitError,
        LM15Timeout,
        TransportError,
        StreamAssemblyError,
        ServerError,
        RateLimitError,
        TimeoutError,
        ConnectionError,
    )


def _stop_if_cancelled() -> None:
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    if cancellation_requested():
        from clio_agent.gact.context import active_session_id  # noqa: PLC0415
        from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
            _cancelled_error_info,
            _TurnCancelled,
        )

        raise _TurnCancelled(
            _cancelled_error_info(active_session_id(), execution_cancellation="cooperative")
        )


def _wait(seconds: float) -> None:
    """Sleeps ``seconds`` unless the turn is stopped first."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        _stop_if_cancelled()
        time.sleep(min(_SLICE_S, left))
    _stop_if_cancelled()


def _notice(part: str, attempt: int, wait_s: float, exc: BaseException) -> None:
    from clio_agent.gact.model_notices import post_model_notice  # noqa: PLC0415

    post_model_notice(
        "compaction_retry",
        f"Writing the conversation's checkpoint ({part}) failed: {type(exc).__name__}: "
        f"{exc}. Checkpoints already written are kept; sending it again in "
        f"{duration(wait_s)} (attempt {attempt + 1}). Stop the turn to cancel.",
    )


def until_sent(send: Callable[[], T], *, part: str) -> T:
    """``send()``, sent again after each transient failure until it answers.

    Args:
        send: Sends one summary request.
        part: Which request, for the person and the trace (``"part 2"``, ``"whole"``).
    """
    from clio_agent.gact.compaction_progress import progress, sending  # noqa: PLC0415

    waits = stall_waits(stall_first_wait_s())
    attempt = 1
    while True:
        try:
            with sending(part, attempt):
                return send()
        except transient_errors() as exc:
            wait_s = next(waits)
            fields = {"part": part, "attempt": attempt, "wait_s": wait_s}
            fields["error"] = f"{type(exc).__name__}: {exc}"
            trace.event(
                "COMPACT", "%s %s", STAGE_RETRY, " ".join(f"{k}={v}" for k, v in fields.items())
            )
            stream_audit(STAGE_RETRY, **fields)
            progress("request.retry", **fields)
            _notice(part, attempt, wait_s, exc)
            _wait(wait_s)
            attempt += 1
