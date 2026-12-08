"""A compaction's progress on the semantic trace: each summary request, its stream, each wait.

``compaction.started`` and ``compaction.completed``/``failed`` bracket a compaction, and
what ran between them wrote nothing to the semantic trace until it ended. The summary was
one blocking model request (or several, when the context is folded in parts), sent
without a stream, and a transient failure waited out the stall ladder before sending it
again: on the rftf take an automatic compaction ran 583 s and 615 s with only the two
``lm.call`` records written when its requests returned. A monitor reading the trace
could not tell a checkpoint being written from a stalled turn.

Within :func:`traced_compaction` (bound by ``_compact_scope`` around the summary, its
record and its fold) every step of the summary is one ``compaction.progress`` event
(status ``running``, trace-only) carrying the compaction's ids and the ``stage``:

* ``request.sent`` -- a summary request leaves: which part of the fold, which attempt,
  its model and its size in characters;
* ``request.streaming`` -- its reply is arriving: the first chunk at once, then at most
  one event every :data:`STREAM_EVERY_S` while chunks keep coming, with the text and
  thinking characters received so far. Only arriving chunks write one: a stalled model
  shows as silence after its last chunk, never as a timer's tick;
* ``request.completed`` / ``request.failed`` -- the request ended: its totals, its
  finish reason and output tokens, or its error;
* ``request.retry`` -- a transient failure, and the wait before the same request is
  sent again (:mod:`clio_agent.gact.compaction_retry`);
* the fold's own stages (:mod:`clio_agent.gact.compaction_stages`: the whole context
  sized out or refused, a part refused, the parts written) and the summary's effort
  (:mod:`clio_agent.gact.compaction_effort`), under their traced names.

The reply streams into this module only: it never reaches the turn's answer lane or the
transcript (the summary is recorded once, as the compaction's record). Outside a bound
compaction a summary request is sent unstreamed, as before.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio_agent.errors import ClioError
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:  # the model stack loads with a turn, not with the app (lazy imports)
    from dspy.lm15 import Request, Response

logger = logging.getLogger(__name__)

__all__ = [
    "COMPACTION_PROGRESS",
    "STREAM_EVERY_S",
    "progress",
    "sending",
    "streamed_reply",
    "traced_compaction",
]

#: The semantic event type of every progress step of a compaction.
COMPACTION_PROGRESS = "compaction.progress"
#: Shortest interval between two ``request.streaming`` events of one request.
STREAM_EVERY_S = 10.0
#: Audited when a progress event could not be written (the compaction carries on).
PROGRESS_UNRECORDED = "compaction.progress_unrecorded"


@dataclass(frozen=True)
class _Compaction:
    app: Any
    session_id: str
    base: dict[str, Any]


_BOUND: ContextVar[_Compaction | None] = ContextVar("compaction_progress", default=None)
#: ``(part, attempt)`` of the summary request being sent (:func:`sending`).
_REQUEST: ContextVar[tuple[str, int]] = ContextVar("compaction_request", default=("", 0))


@contextmanager
def traced_compaction(app: Any, session_id: str, base: dict[str, Any]) -> Iterator[None]:
    """Within this block the compaction ``base`` (its ``compaction_id``, ``scope``,
    ``trigger``, ``turn_id``) traces its progress on the session's semantic trace."""
    token = _BOUND.set(_Compaction(app, session_id, dict(base)))
    try:
        yield
    finally:
        _BOUND.reset(token)


@contextmanager
def sending(part: str, attempt: int) -> Iterator[None]:
    """Within this block the summary request sent is ``part``'s ``attempt``."""
    token = _REQUEST.set((part, attempt))
    try:
        yield
    finally:
        _REQUEST.reset(token)


def progress(stage: str, /, **fields: Any) -> None:
    """One ``compaction.progress`` event for ``stage``; nothing outside a compaction.

    A progress event that cannot be written is audited and logged with its reason; the
    compaction it describes carries on.
    """
    bound = _BOUND.get()
    if bound is None:
        return
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    part, attempt = _REQUEST.get()
    payload = {**bound.base, "stage": stage, **fields}
    if part:
        payload.setdefault("part", part)
        payload.setdefault("attempt", attempt)
    try:
        _emit_semantic_event(
            bound.app,
            bound.session_id,
            COMPACTION_PROGRESS,
            turn_id=bound.base.get("turn_id") or "",
            status="running",
            summary=f"Context compaction: {stage}.",
            actor={"role": "runtime", "component": "compaction"},
            subject={
                "compaction_id": bound.base.get("compaction_id"),
                "scope": bound.base.get("scope"),
            },
            payload=payload,
        )
    except (ClioError, OSError, RuntimeError, ValueError) as exc:  # audited; compaction goes on
        stream_audit(PROGRESS_UNRECORDED, stage=stage, error=f"{type(exc).__name__}: {exc}")
        logger.warning(
            "compaction progress unrecorded reason=%s stage=%s error=%r",
            PROGRESS_UNRECORDED,
            stage,
            exc,
        )


@dataclass
class _Received:
    """What one streamed reply has delivered so far."""

    started: float = field(default_factory=time.monotonic)
    chunks: int = 0
    text_chars: int = 0
    thinking_chars: int = 0
    first_chunk_s: float | None = None
    last_event: float = 0.0

    def add(self, pieces: list[Any]) -> None:
        from clio_agent.gact.reasoning_extract import THINKING  # noqa: PLC0415

        for piece in pieces:
            if piece.kind == THINKING:
                self.thinking_chars += len(piece.text)
            else:
                self.text_chars += len(piece.text)

    def due(self) -> bool:
        """A chunk arrived: write an event when it is the first or the interval passed."""
        now = time.monotonic()
        self.chunks += 1
        if self.first_chunk_s is None:
            self.first_chunk_s = round(now - self.started, 3)
        elif now - self.last_event < STREAM_EVERY_S:
            return False
        self.last_event = now
        return True

    def fields(self) -> dict[str, Any]:
        return {
            "chunks": self.chunks,
            "text_chars": self.text_chars,
            "thinking_chars": self.thinking_chars,
            "first_chunk_s": self.first_chunk_s,
            "elapsed_s": round(time.monotonic() - self.started, 3),
        }


def streamed_reply(lm: Any, request: Request) -> Response:
    """``lm``'s reply to ``request``, streamed when a compaction is bound so its progress
    is traced as it arrives (``request.sent``, ``request.streaming``, then
    ``request.completed`` or ``request.failed``).

    Raises:
        Exception: the request's own error, unchanged (after ``request.failed``).
    """
    from clio_agent.lm.engines.lm_loop import run_on_lm_loop  # noqa: PLC0415

    if _BOUND.get() is None:
        return run_on_lm_loop(lambda: lm.acall(request))
    from clio_agent.lm.provider_measure import request_chars  # noqa: PLC0415

    received = _Received()
    progress(
        "request.sent",
        model=str(getattr(lm, "model", "") or ""),
        request_chars=request_chars(request),
        messages=len(request.messages),
    )
    try:
        response = run_on_lm_loop(lambda: _stream(lm, request, received))
    except BaseException as exc:
        progress("request.failed", error=f"{type(exc).__name__}: {exc}", **received.fields())
        raise
    usage = getattr(response, "usage", None)
    progress(
        "request.completed",
        finish_reason=str(getattr(response, "finish_reason", "") or ""),
        output_tokens=getattr(usage, "output_tokens", None),
        **received.fields(),
    )
    return response


async def _stream(lm: Any, request: Request, received: _Received) -> Response:
    """Sends ``request`` with its reply streamed to a consumer that traces progress."""
    import anyio  # noqa: PLC0415
    import dspy  # noqa: PLC0415

    from clio_agent.gact.reasoning_extract import StreamRouter  # noqa: PLC0415

    send, receive = anyio.create_memory_object_stream[Any](math.inf)
    router = StreamRouter()
    response: Response | None = None
    failure: Exception | None = None

    async def consume() -> None:
        async with receive:
            async for chunk in receive:
                received.add(router.feed(chunk))
                if received.due():
                    # The trace write is a blocking store RPC: off the LM loop.
                    await anyio.to_thread.run_sync(
                        lambda: progress("request.streaming", **received.fields())
                    )
        received.add(router.finish())

    async with anyio.create_task_group() as group:
        group.start_soon(consume)
        try:
            with dspy.context(send_stream=send):
                response = await lm.acall(request)
        except Exception as exc:  # noqa: BLE001 - forwards: re-raised below, after the consumer
            failure = exc
        finally:
            await send.aclose()
    if failure is not None:
        raise failure
    assert response is not None
    return response
