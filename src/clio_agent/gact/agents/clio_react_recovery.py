"""Bounded recovery of stateless generation before answer text or tool execution.

DSPy owns retries before it forwards a chunk. Once a stream has started, only
the agent loop knows that proposed function calls have not executed. Recovery
here never repeats a step or replays completed tools. Partial reasoning stays
in the transcript, separated from the new attempt by a service notice.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dspy.lm15 import FunctionTool, Request, Response, ToolCallPart
from dspy.utils.exceptions import LMStreamAssemblyError, LMTimeoutError, LMTransportError

from clio_agent.gact.reasoning_extract import ANSWER, Piece, _get, chunk_delta

logger = logging.getLogger(__name__)


def transport_failure(exc: BaseException) -> LMTransportError | LMTimeoutError | None:
    """Find a typed model transport error without guessing from arbitrary text."""
    seen: set[int] = set()
    pending = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (LMTransportError, LMTimeoutError)):
            return current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
    return None


@dataclass
class StreamProgress:
    """Whether this attempt forwarded a chunk or any public answer text."""

    emitted: bool = False
    answer: bool = False
    #: The attempt had begun a tool call: its text so far is narration before an
    #: action, not the final answer (nothing runs until the reply completes).
    tool_call: bool = False

    def observe(self, pieces: list[Piece]) -> list[Piece]:
        """Track routed answer text without retaining another copy of the stream."""
        self.answer |= any(p.kind == ANSWER and bool(p.text) for p in pieces)
        return pieces

    def saw(self, chunk: Any) -> None:
        """Note whether a streamed chunk carries a tool-call delta."""
        self.tool_call |= bool(_get(chunk_delta(chunk), "tool_calls"))


class InterruptedModelStream(Exception):
    """A failed generation that has no accepted answer or executed tool calls."""

    def __init__(self, original: Exception) -> None:
        super().__init__(str(original))
        self.original = original


def interrupted_stream(
    lm: Any, request: Request, progress: StreamProgress, exc: Exception
) -> InterruptedModelStream | None:
    """Recognize only opted-in, typed transport failures before public prose.

    Custom/stateful engines and provider-native tools own their own recovery. A
    stream that never forwarded a chunk has already used DSPy's retry policy.

    A stream that closed cleanly but never completed (DSPy's typed
    ``LMStreamAssemblyError``) counts too: a gateway that cuts a long generation
    ends the HTTP response without a finish reason, so the transport reports no
    error. Before public prose nothing was accepted or executed, so it is the
    same interrupted generation, retried under the same bound.

    Prose that precedes a tool call the attempt had begun is narration ("Now I'll
    write the script."), not the answer: a model that narrates every step
    (muse-spark on ALCF) would otherwise lose the whole turn to one cut stream
    while writing a long file. The retry may repeat that sentence live; the
    recorded step comes from the completed reply only.
    """
    from clio_agent.lm.hooked_lm import effective_lm_for_call  # noqa: PLC0415

    target = effective_lm_for_call(lm, lm)
    engine = getattr(target, "_engine_spec", None)
    if (
        getattr(target, "_clio_stream_recovery", False) is True
        and isinstance(engine, str)
        and engine in {"auto", "lm15"}
        and progress.emitted
        and (not progress.answer or progress.tool_call)
        and isinstance(exc, (LMTransportError, LMTimeoutError, LMStreamAssemblyError))
        and all(isinstance(tool, FunctionTool) for tool in request.tools)
    ):
        return InterruptedModelStream(exc)
    return None


def _notice(attempt: int, maximum: int, delay: float) -> None:
    from clio_agent.gact.model_notices import post_model_notice  # noqa: PLC0415

    post_model_notice(
        "model_connection_retry",
        f"The model connection was interrupted before an answer arrived. "
        f"Retrying in {delay:g}s ({attempt}/{maximum}). Completed tools will not be replayed.",
        retry_attempt=attempt,
        retry_limit=maximum,
    )


def recover_stream(
    lm: Any,
    request: Callable[[], Request],
    call: Callable[[Any, Request], Response],
    check_cancel: Callable[[], None],
) -> Response:
    """Retry only the interrupted generation, honoring cancellation and new input."""
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    maximum = lm_retries()
    for attempt in range(maximum + 1):
        check_cancel()
        try:
            return call(lm, request())
        except InterruptedModelStream as exc:
            check_cancel()
            if attempt == maximum:
                raise exc.original from exc.original.__cause__
            delay = min(2.0**attempt, 8.0)
            stream_audit(
                "lm.stream.retry",
                reason="model_stream_interrupted",
                attempt=attempt + 1,
                retry_limit=maximum,
                delay_seconds=delay,
                original_error=type(exc.original).__name__,
            )
            _notice(attempt + 1, maximum, delay)
            deadline = time.monotonic() + delay
            while (remaining := deadline - time.monotonic()) > 0:
                check_cancel()
                time.sleep(min(0.25, remaining))
    raise AssertionError("retry loop must return or raise")


def reasoning_only_truncation(response: Response) -> bool:
    """The reply ran out of output budget before any visible text or tool call."""
    from clio_agent.gact.agents.clio_react_stream import reply_thinking_and_text  # noqa: PLC0415

    if response.finish_reason != "length":
        return False
    if any(isinstance(p, ToolCallPart) for p in response.message.parts):
        return False
    _thinking, text, _origin = reply_thinking_and_text(response)
    return not text.strip()


def resample_truncated_reasoning(
    response: Response,
    resend: Callable[[], Response],
    check_cancel: Callable[[], None],
) -> Response:
    """Send the step again while its reply spent the whole output budget reasoning.

    Such a reply carries no answer text and no call, so nothing ran and nothing is
    lost: a reasoning model samples another path on the next try. Bounded by
    ``lm_retries()``. Any other truncated reply, or one still truncated after the
    retries, is returned unchanged for the caller to fail the turn.
    """
    from clio_agent.lm.policy import lm_retries  # noqa: PLC0415
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    maximum = lm_retries()
    attempt = 0
    while attempt < maximum and reasoning_only_truncation(response):
        check_cancel()
        attempt += 1
        stream_audit(
            "lm.truncation.retry",
            reason="reasoning_only_truncation",
            attempt=attempt,
            retry_limit=maximum,
        )
        _truncation_notice(attempt, maximum)
        response = resend()
    return response


def _truncation_notice(attempt: int, maximum: int) -> None:
    from clio_agent.gact.model_notices import post_model_notice  # noqa: PLC0415

    try:
        post_model_notice(
            "model_truncation_retry",
            f"The model used its whole output limit on reasoning, with no answer or tool "
            f"call. Asking again ({attempt}/{maximum}).",
            retry_attempt=attempt,
            retry_limit=maximum,
        )
    except (RuntimeError, TimeoutError):
        # after_live_chunks: the emitter loop is gone, or still busy with the
        # discarded reply's reasoning deltas past its wait. The notice is for the
        # person only; losing it must not fail the turn the retry is saving.
        logger.warning("reason=model_truncation_retry_notice_failed", exc_info=True)
