"""Bounded recovery of stateless generation before answer text or tool execution.

DSPy owns retries before it forwards a chunk. Once a stream has started, only
the agent loop knows that proposed function calls have not executed. Recovery
here never repeats a step or replays completed tools. Partial reasoning stays
in the transcript, separated from the new attempt by a service notice.

When a request has failed for good, the hooks on ``model_failed`` are asked, which may have it
sent again or send it to another model (:mod:`clio_agent.lm.model_points`).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dspy.lm15 import FunctionTool, Request, Response
from dspy.utils.exceptions import (
    LMServerError,
    LMStreamAssemblyError,
    LMTimeoutError,
    LMTransportError,
)

from clio_agent.gact.reasoning_extract import ANSWER, Piece, _get, chunk_delta


def model_failure(
    exc: BaseException,
) -> LMTransportError | LMTimeoutError | LMServerError | None:
    """Find a typed failure of the model's server without guessing from arbitrary text."""
    seen: set[int] = set()
    pending = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (LMTransportError, LMTimeoutError, LMServerError)):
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
    """Recognize only opted-in, typed transient failures of ``lm`` before public prose.

    Custom/stateful engines and provider-native tools own their own recovery. A
    stream that never forwarded a chunk has already used DSPy's retry policy.

    A stream that closed cleanly but never completed (DSPy's typed
    ``LMStreamAssemblyError``) counts too: a gateway that cuts a long generation
    ends the HTTP response without a finish reason, so the transport reports no
    error. Before public prose nothing was accepted or executed, so it is the
    same interrupted generation, retried under the same bound.

    So does a provider that fails while it writes (an overload): DSPy repeats that error
    itself until the first chunk, and here it is the same error one chunk later.

    Prose that precedes a tool call the attempt had begun is narration ("Now I'll
    write the script."), not the answer: a model that narrates every step
    (muse-spark on ALCF) would otherwise lose the whole turn to one cut stream
    while writing a long file. The retry may repeat that sentence live; the
    recorded step comes from the completed reply only.
    """
    engine = getattr(lm, "_engine_spec", None)
    if (
        getattr(lm, "_clio_stream_recovery", False) is True
        and (
            (isinstance(engine, str) and engine in {"auto", "lm15"})
            or getattr(engine, "resends_whole_requests", False) is True
        )
        and progress.emitted
        and (not progress.answer or progress.tool_call)
        and isinstance(
            exc, (LMTransportError, LMTimeoutError, LMServerError, LMStreamAssemblyError)
        )
        and all(isinstance(tool, FunctionTool) for tool in request.tools)
    ):
        return InterruptedModelStream(exc)
    return None


def _notice(failure: Exception, attempt: int, maximum: int, delay: float) -> None:
    from clio_agent.gact.model_notices import post_model_notice  # noqa: PLC0415

    broken = not isinstance(failure, LMServerError)
    what = "The model connection was interrupted" if broken else "The model failed"
    post_model_notice(
        "model_connection_retry",
        f"{what} before an answer arrived. "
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
    """The model's reply, over what interrupts it and what hooks make of it.

    A reply a hook refuses is asked for again, and so is a request that failed when a hook on
    ``model_failed`` says so.
    """
    from clio_agent.lm.model_points import AskAgain, after_failure, streaming  # noqa: PLC0415

    with streaming(lm) as asking:
        while True:
            try:
                return _retry_interrupted(
                    lm, lambda: asking.with_reasons(request()), call, check_cancel
                )
            except AskAgain:
                check_cancel()
            except Exception as failed:
                check_cancel()
                if not after_failure(asking, failed):
                    raise


def _retry_interrupted(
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
            _notice(exc.original, attempt + 1, maximum, delay)
            deadline = time.monotonic() + delay
            while (remaining := deadline - time.monotonic()) > 0:
                check_cancel()
                time.sleep(min(0.25, remaining))
    raise AssertionError("retry loop must return or raise")
