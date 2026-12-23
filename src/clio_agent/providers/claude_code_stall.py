"""A Claude Code call's stall handling: growing waits, recorded quietly, and one notice
that follows the resends (updated in place while it is the turn's latest row, and put in
the past tense once a resent try answers).

The waits come from :func:`.claude_code_expiry.stall_waits`; nothing here fails the turn.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from dspy.lm15 import TextDelta, ToolCallDelta

from clio_agent.providers.claude_code_expiry import ClaudeCodeIdleTimeout
from clio_agent.providers.stream_stall import (
    StreamSilence,
    ended_text,
    ordinal,
    settle_stall_notices,
    stall_notice,
    stall_waiting,
    stall_waits,
)
from clio_agent.providers.stream_stall import duration as _duration

logger = logging.getLogger(__name__)


def _cancel_requested() -> bool:
    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    return cancellation_requested()


class _StallLadder:
    """One call's stall handling: growing waits, no deadline.

    Before any of the reply is on screen a stall resends the query, and the person is
    told; once text is shown a resend would repeat it, so the same stream is waited on,
    longer each time, and each wait is recorded without a notice: the model is still
    working. Nothing here fails the turn.
    """

    def __init__(self, first_wait_s: float) -> None:
        self._waits = stall_waits(first_wait_s)
        self._lock = threading.Lock()
        self.wait_s = next(self._waits)
        self.attempt = 1
        self.shown = False  # read on the client's owner-loop thread

    def observe(self, event: Any) -> None:
        delta = getattr(event, "delta", None)
        if isinstance(delta, ToolCallDelta) or (isinstance(delta, TextDelta) and delta.text):
            self.shown = True

    def _advance(self) -> float:
        with self._lock:
            self.wait_s = next(self._waits)
            return self.wait_s

    def on_silence(self, silent_s: float) -> float | None:
        """The relay's stall decision (owner-loop thread): wait longer, or resend."""
        del silent_s
        return self._advance() if self.shown else None

    def still_waiting(self, silence: StreamSilence) -> None:
        stall_waiting(
            "claude_code",
            silent_s=silence.silent_s,
            next_wait_s=silence.next_wait_s,
            action="wait",
        )

    def resend(self, exc: ClaudeCodeIdleTimeout) -> None:
        self.attempt += 1
        wait = self._advance()
        attempt, silent = self.attempt, _duration(exc.idle_s)

        def settled(_tries: int, outcome: str) -> str:
            ended = f"Claude Code sent nothing for {silent}"
            if outcome == "answered":
                return f"{ended}; the {ordinal(attempt)} try answered."
            return ended_text(ended, attempt - 1)

        _stall_notice(
            f"Claude Code has sent nothing for {silent}. Trying again (try {attempt})…",
            repeat_key=_RESEND_KEY,
            settled_text=settled,
            stall="resend",
            provider_label="Claude Code",
            silent_s=exc.idle_s,
            next_wait_s=wait,
            retry_attempt=attempt,
            action="resend",
        )

    def answered(self) -> None:
        """The call finished: a resend notice now says which try answered."""
        if self.attempt > 1:
            settle_stall_notices("claude_code", lambda key: key == _RESEND_KEY)


_RESEND_KEY = "claude_code:resend"


def _stall_notice(text: str, *, repeat_key: str = "", **metadata: Any) -> None:
    stall_notice("claude_code", text, repeat_key=repeat_key, **metadata)
