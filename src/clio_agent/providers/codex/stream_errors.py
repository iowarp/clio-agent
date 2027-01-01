"""Codex direct: classify an in-stream failure the way the Codex CLI does, and record retries.

The Codex backend fails a turn inside the stream -- an ``error`` frame (optionally carrying
the HTTP ``status`` it stands for) or ``response.failed`` (with ``response.error``) -- and
only some of those failures are final. The Codex CLI retries every such failure with
backoff UNLESS its code names a known non-retryable condition (context window, quota,
usage not included, invalid prompt, sign-in); an overload (``server_is_overloaded``,
``slow_down``) and any code it does not know are retried.

lm15 maps only the codes it knows (``server_error`` -> ``ServerError``,
``context_length_exceeded`` -> ``ContextLengthError``, ...); every other code becomes
its generic ``ProviderError``, which DSPy never retries, and it parses no
``response.failed`` frame at all.

:func:`terminal_error` keeps lm15's classification wherever lm15 classifies the code,
and types a frame lm15 leaves unclassified as :class:`CodexTransientStreamError` (an
lm15 ``ServerError``, which DSPy's own retry policy retries with its own count and
backoff) unless the Codex CLI treats it as final. The classification keys off the
provider's code and status, never off the message prose.

A reply whose stream closes before the response completed is a
:class:`CodexStreamDroppedError` (the Codex CLI re-sends a dropped stream too).

DSPy retries a call only until its caller saw part of the reply. After that the agent
loop takes over (:mod:`clio_agent.gact.agents.clio_react_recovery`): it asks again while no
answer text was shown, and otherwise ends the turn with the reason.

:class:`RetryLog` makes each retry loud: a warning, an ``lm.stream.retry`` audit row and one
notice in the conversation that counts the tries and says it when a later one answered.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from dspy.lm15 import RateLimitError, ServerError, StreamErrorEvent, TransportError
from dspy.lm15 import TimeoutError as ProviderTimeoutError

from clio_agent.providers.codex.constants import USAGE_LIMIT_CODES

__all__ = [
    "CODEX_FINAL_ERROR_CODES",
    "CallOutcome",
    "CodexStreamDroppedError",
    "CodexTransientStreamError",
    "RetryLog",
    "terminal_error",
]

logger = logging.getLogger(__name__)

#: Codes treated as final that lm15 does not classify itself (lm15 already types
#: ``context_length_exceeded``, ``insufficient_quota``, ``invalid_prompt`` and the
#: sign-in codes as non-retryable errors).
CODEX_FINAL_ERROR_CODES = USAGE_LIMIT_CODES | {"usage_not_included"}

#: The codes that say Codex has too much to do right now.
_OVERLOAD_CODES = frozenset({"server_is_overloaded", "slow_down"})

#: HTTP statuses (carried by an ``error`` frame) that stay retryable among the
#: 4xx: a request timeout and a rate limit. Every other 4xx is the request's own fault.
_RETRYABLE_4XX = frozenset({408, 429})

#: The notice row of these retries (``gact.model_notices``), shared with the agent loop's.
_NOTICE_SOURCE = "model_connection_retry"


class CodexTransientStreamError(ServerError):
    """A transient in-stream Codex failure (overload, unknown code): DSPy retries it.

    lm15's own fields carry the backend's facts: ``provider_code`` is its error code
    (``error.code``, else ``error.type``; ``None`` when the frame had none) and
    ``status`` the HTTP status the frame carried, if any.
    """

    reason = "codex_transient_stream_error"


class CodexStreamDroppedError(TransportError):
    """Codex closed the stream before the response completed: DSPy retries it."""

    reason = "codex_stream_dropped"


@dataclass(frozen=True)
class _WireEvent:
    """An ``error`` frame in the SSE-like shape lm15's Responses parser reads."""

    event: str
    data: str


def _error_body(payload: dict[str, Any]) -> dict[str, Any]:
    """The frame's error object: ``error`` on an ``error`` frame, else ``response.error``."""
    error = payload.get("error")
    if not isinstance(error, dict):
        response = payload.get("response")
        error = response.get("error") if isinstance(response, dict) else None
    return error if isinstance(error, dict) else {}


def _status(payload: dict[str, Any]) -> int | None:
    status = payload.get("status")
    if status is None:
        status = payload.get("status_code")
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _codex_treats_as_final(code: str, status: int | None) -> bool:
    """Whether the Codex CLI would give up on this frame rather than retry it."""
    if code in CODEX_FINAL_ERROR_CODES:
        return True
    return status is not None and 400 <= status < 500 and status not in _RETRYABLE_4XX


def terminal_error(wire: Any, request: Any, payload: dict[str, Any]) -> Any:
    """Type one terminal error frame (``error`` / ``response.failed``).

    Returns:
        lm15's own stream error event for a code lm15 classifies or the Codex CLI
        treats as final. It is forwarded: the reader raises lm15's typed error.

    Raises:
        CodexTransientStreamError: The Codex CLI would retry it and lm15 has no class for it.
    """
    body = _error_body(payload)
    frame = json.dumps({"type": "error", "error": body})
    [event] = list(wire.parse_stream_events(request, _WireEvent(event="error", data=frame)))
    code = str(body.get("code") or body.get("type") or "")
    status = _status(payload)
    if event.error.code != "provider" or _codex_treats_as_final(code, status):
        return event
    message = event.error.message or "Codex failed the response"
    raise CodexTransientStreamError(message, provider_code=code or None, status=status)


@dataclass(frozen=True)
class _Failure:
    """One failed try that DSPy may repeat."""

    reason: str
    code: str
    message: str

    @classmethod
    def of(cls, item: Any) -> _Failure | None:
        """The failure ``item`` is, when it is one DSPy repeats; ``None`` for all else."""
        if isinstance(item, BaseException):
            if not isinstance(
                item, ServerError | RateLimitError | ProviderTimeoutError | TransportError
            ):
                return None
            code = str(getattr(item, "provider_code", None) or getattr(item, "status", None) or "")
            reason = getattr(item, "reason", None) or f"codex_{item.code}"
            return cls(reason, code, item.message)
        if not isinstance(item, StreamErrorEvent):
            return None
        error = item.error
        if error.code not in {
            ServerError.default_code,
            RateLimitError.default_code,
            ProviderTimeoutError.default_code,
        }:
            return None
        return cls(f"codex_{error.code}", str(error.provider_code or ""), error.message)

    def said(self, model: str) -> tuple[str, str]:
        """What happened to ``model`` for a person: while it is tried again, and afterwards."""
        if self.code in _OVERLOAD_CODES:
            return f"{model} is overloaded", f"{model} was overloaded"
        if self.reason == CodexStreamDroppedError.reason:
            closed = "Codex closed the connection before the reply was complete"
            return closed, closed
        failed = f"{model} could not answer ({self.code or self.reason})"
        return failed, failed


class RetryLog:
    """Counts each call's failed tries so every retry is recorded with its number.

    DSPy re-issues a retried call with the SAME request object, so the request's
    identity names the call. An entry holds its request (its id cannot be reused
    while held) and is dropped when the call succeeds, fails for good, or uses its
    last attempt; at most ``capacity`` calls are tracked (a call that never returns
    to the engine cannot grow the table).
    """

    def __init__(self, capacity: int = 256) -> None:
        """An empty log tracking at most ``capacity`` calls."""
        self._lock = threading.Lock()
        self._capacity = capacity
        self._failed: OrderedDict[int, tuple[Any, int, str]] = OrderedDict()

    def failed(
        self, request: Any, failure: _Failure, model: str, attempts: int, *, replayable: bool
    ) -> None:
        """Record one failed try of ``request`` (DSPy allows ``attempts`` in all).

        ``replayable`` is ``False`` when the caller already saw part of this try's reply:
        DSPy never repeats such a call, and the agent loop decides and says what follows.
        """
        with self._lock:
            held = self._failed.pop(id(request), None)
            attempt = held[1] + 1 if held is not None and held[0] is request else 1
            if replayable and attempt < attempts:
                self._failed[id(request)] = (request, attempt, failure.reason)
                while len(self._failed) > self._capacity:
                    self._failed.popitem(last=False)
        if not replayable:
            action = "left_to_the_agent_loop"
        else:
            action = "retry" if attempt < attempts else "retries_exhausted"
        logger.warning(
            "codex direct transient failure reason=%s code=%s attempt=%d/%d action=%s message=%r",
            failure.reason,
            failure.code or "-",
            attempt,
            attempts,
            action,
            failure.message,
        )
        from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

        stream_audit(
            "lm.stream.retry",
            reason=failure.reason,
            provider="codex",
            code=failure.code,
            attempt=attempt,
            retry_limit=attempts - 1,
            action=action,
        )
        if replayable:
            _show_failed_try(failure, model, attempts)

    def settled(self, request: Any, model: str, *, ok: bool) -> None:
        """Forget ``request``; when it had failed transiently and ``ok``, say it recovered."""
        with self._lock:
            held = self._failed.pop(id(request), None)
        if not ok or held is None or held[0] is not request:
            return
        logger.info("codex direct recovered reason=%s_recovered attempt=%d", held[2], held[1] + 1)
        from clio_agent.gact.model_notices import settle_model_notices  # noqa: PLC0415

        try:
            settle_model_notices(_NOTICE_SOURCE, lambda key: key == _notice_key(model))
        except (RuntimeError, TimeoutError):
            logger.warning("reason=model_retry_notice_failed", exc_info=True)


def _notice_key(model: str) -> str:
    return f"codex:{model}"


def _show_failed_try(failure: _Failure, model: str, limit: int) -> None:
    """Tell the person a try failed, on the one row that counts this call's tries."""
    from clio_agent.gact.model_notices import post_repeated_model_notice  # noqa: PLC0415
    from clio_agent.providers.stream_stall import (  # noqa: PLC0415
        model_name,
        retry_notice_text,
        retry_settled_text,
    )

    now, then = failure.said(model_name(model))
    try:
        post_repeated_model_notice(
            _NOTICE_SOURCE,
            _notice_key(model),
            lambda tried: retry_notice_text(now, then, tried, limit),
            settled_text=lambda tried, how: retry_settled_text(then, tried, limit, how),
            provider="codex",
            reason=failure.reason,
            code=failure.code,
            max_tries=limit,
        )
    except (RuntimeError, TimeoutError):
        # after_live_chunks: the emitter loop is gone, or busy past its wait.
        logger.warning("reason=model_retry_notice_failed", exc_info=True)


class CallOutcome:
    """One engine call's outcome, as its events reach the caller, fed to a :class:`RetryLog`.

    ``saw`` each item (event or exception), ``ended`` at the end of the stream, and
    ``close`` always (a ``finally``): a failure DSPy repeats is recorded with its number;
    any other outcome settles the call (a recovery is said).

    ``listened``: the events go to a streaming listener (DSPy's ``stream`` path). Once a
    delta the listener shows has gone out, DSPy never replays the call.
    """

    def __init__(self, log: RetryLog, request: Any, model: str, *, listened: bool = False) -> None:
        """Watch the call to ``model`` that ``request`` names."""
        self._log = log
        self._request = request
        self._model = model
        self._listened = listened
        self._shown = False
        self._state = "open"

    def saw(self, item: Any) -> None:
        """Note one item the call produced."""
        failure = _Failure.of(item)
        if failure is not None:
            from clio_agent.lm.policy import lm_retries  # noqa: PLC0415

            replayable = not self._shown
            self._state = "transient" if replayable else "failed"
            self._log.failed(
                self._request, failure, self._model, lm_retries() + 1, replayable=replayable
            )
        elif isinstance(item, BaseException) or getattr(item, "type", None) == "error":
            self._state = "failed"
        elif self._listened and _shown_delta(item):
            self._shown = True

    def ended(self) -> None:
        """The stream reached its end: a call with no error succeeded."""
        if self._state == "open":
            self._state = "ok"

    def close(self) -> None:
        """Settle the call unless it failed transiently (DSPy's retry continues it)."""
        if self._state != "transient":
            self._log.settled(self._request, self._model, ok=self._state == "ok")


def _shown_delta(event: Any) -> bool:
    """Whether DSPy's listener bridge makes ``event`` a chunk the caller sees: every
    delta but opaque continuation state (``dspy.clients.engines.streaming.ListenerBridge``).
    """
    if getattr(event, "type", None) != "delta":
        return False
    return getattr(getattr(event, "delta", None), "type", None) != "continuation"
