"""Write a checkpoint of a context too large for one request: fold it in stages.

A summary request carries what it summarizes, so it can outgrow the model as the
context did. t3n-12 (``sess_b69037939b41``) shows how: the overflow recovery sent the
whole history in one request (998 KB, 317,225 tokens on a 272,000-token model) and
its retries grew. A session in that state could never recover. Once it folded, the
first request was still the whole transcript (1.22 MB, refused at 408,060 tokens): it
was sized against the 1,050,000 tokens GitHub Copilot lists for the model, not the
272,000 it enforces.

:func:`fold_to_fit` never cuts content to make it fit, and sizes every request before
sending it, in the provider's own count: the window is the limit the provider enforced
(:func:`clio_agent.lm.provider_measure.enforced_window`) and the characters per token
are the ones it measured (:func:`clio_agent.lm.provider_measure.chars_per_token`, at
most :data:`CHARS_PER_TOKEN`). A request may fill :data:`FILL_SHARE` of the window;
the rest holds the reply and the estimate's error.

The whole context goes in one request when it fits that room, or when the window is
unknown. Otherwise the context is rendered as a transcript and sent in parts, oldest
first. Each part goes with the checkpoint written so far and the compaction prompt, and
is sized so the three together fit; its reply is the checkpoint of everything up to
that part. The last reply is the summary. Text longer than a part is split into
consecutive pieces, and attached images and documents travel whole with the part that
names them.

A refusal is a backstop, traced: the room is re-measured from the provider's count
and limit when the refusal carries them, else halved. When the compaction prompt and
the checkpoint leave less than :data:`MIN_STAGE_CHARS` of room the compaction fails
typed (``ContextLengthError``) and names the sizes. A transient provider failure (a
timeout, a cut connection, a server error) resends the same request
(:func:`clio_agent.gact.compaction_retry.until_sent`) and keeps every checkpoint
already written: on ``sess_0c5abb1fa9c2`` one timed-out part threw away the 365 s
part before it and ended the turn.

Within :func:`smaller_parts` every request fills a smaller share of the window and the
context always goes in parts: the retry of a summary that failed whole or in its usual
parts (:mod:`clio_agent.gact.compaction_fallback`).
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from clio_agent.gact.compaction_retry import until_sent
from clio_agent.lm.provider_measure import MEDIA_CHARS, provider_prompt_reading
from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:  # the model stack loads with a turn, not with the app (lazy imports)
    from dspy.lm15 import Message

__all__ = [
    "CHARS_PER_TOKEN",
    "FILL_SHARE",
    "MIN_STAGE_CHARS",
    "STAGED",
    "STAGE_REFUSED",
    "WHOLE_REFUSED",
    "WHOLE_SIZED_OUT",
    "fold_to_fit",
    "refusals",
    "smaller_parts",
]

#: Share of the context window one request of the fold may fill, in the provider's
#: count. The rest holds the reply and the gap between the estimate and that count.
FILL_SHARE = 0.7
#: Characters per token for the estimate when the provider measured none denser. Tool
#: output (JSON, numbers, paths) is denser than prose; GitHub Copilot counted 3.0
#: characters per token on t3n-12's whole transcript and 2.8 on one part of it.
CHARS_PER_TOKEN = 3
#: Characters the part's own framing (which part, the checkpoint's heading) takes.
FRAME_CHARS = 600
#: Smallest part sent; with less room the compaction fails typed.
MIN_STAGE_CHARS = 2_000
#: Traced when the whole context does not fit one request and is folded in parts.
WHOLE_SIZED_OUT = "compaction_whole_sized_out"
#: Traced when the whole context was refused and it is folded in parts instead.
WHOLE_REFUSED = "compaction_whole_refused"
#: Traced when a part was refused and is sent again in a re-measured room.
STAGE_REFUSED = "compaction_stage_refused"
#: Traced when a checkpoint was written in parts (how many, and the part size).
STAGED = "compaction_staged"

#: Sends one request's messages and returns the reply's text.
Send = Callable[[tuple["Message", ...]], str]

_MEDIA_TYPES = frozenset({"image", "audio", "video", "document", "binary"})
#: The share of :data:`FILL_SHARE` one request fills (below 1 inside :func:`smaller_parts`).
_SCALE: ContextVar[float] = ContextVar("compaction_part_scale", default=1.0)


@contextmanager
def smaller_parts(scale: float) -> Iterator[None]:
    """Within this block each request of a fold fills ``scale`` of its usual room, and a
    context of known window is always sent in parts, never as one request."""
    token = _SCALE.set(scale)
    try:
        yield
    finally:
        _SCALE.reset(token)


def refusals() -> tuple[type[BaseException], ...]:
    """The errors a model raises for a request longer than its context window."""
    from dspy.lm15 import ContextLengthError  # noqa: PLC0415
    from dspy.utils.exceptions import ContextWindowExceededError  # noqa: PLC0415

    return (ContextLengthError, ContextWindowExceededError)


@dataclass(frozen=True)
class _Piece:
    """One transcript line, or one attachment (sent as itself)."""

    text: str = ""
    media: Any = None

    @property
    def size(self) -> int:
        return MEDIA_CHARS if self.media is not None else len(self.text) + 1


def _media(role: str, part: Any) -> list[_Piece]:
    kind = str(getattr(part, "type", "attachment"))
    return [_Piece(text=f"{role}: [attached {kind}, below]"), _Piece(media=part)]


_SYNTHETIC_CONTINUATIONS = frozenset({"please continue.", "continue."})


def _pieces(messages: Sequence[Any]) -> list[_Piece]:
    """``messages`` as transcript lines, each attachment kept as its own piece."""
    pieces: list[_Piece] = []
    seen_user_texts: set[str] = set()
    for message in messages:
        role = str(getattr(message, "role", "")).upper()
        for part in getattr(message, "parts", ()):
            kind = str(getattr(part, "type", ""))
            if kind in ("text", "thinking", "refusal"):
                stripped = part.text.strip()
                if stripped:
                    if role == "USER" and kind == "text":
                        norm = stripped.lower()
                        if norm in _SYNTHETIC_CONTINUATIONS or stripped in seen_user_texts:
                            continue
                        seen_user_texts.add(stripped)
                    label = f"{role} (thinking)" if kind == "thinking" else role
                    pieces.append(_Piece(text=f"{label}: {stripped}"))
            elif kind == "tool_call":
                args = json.dumps(dict(part.input), ensure_ascii=False, default=str)
                pieces.append(_Piece(text=f"{role}: tool call {part.name} {args}"))
            elif kind == "tool_result":
                status = "error" if part.is_error else "ok"
                text = "".join(getattr(p, "text", "") or "" for p in part.content)
                pieces.append(_Piece(text=f"TOOL: result of {part.name} ({status}): {text}"))
                for inner in part.content:
                    if str(getattr(inner, "type", "")) in _MEDIA_TYPES:
                        pieces.extend(_media("TOOL", inner))
            elif kind in _MEDIA_TYPES:
                pieces.extend(_media(role, part))
    return pieces


def _take(queue: deque[_Piece], budget: int) -> list[_Piece]:
    """The next part: whole pieces up to ``budget``; a longer text is split, the rest
    left at the head of ``queue``. Always at least one piece, so the fold advances."""
    part: list[_Piece] = []
    used = 0
    while queue:
        piece = queue[0]
        if used + piece.size <= budget:
            part.append(queue.popleft())
            used += piece.size
            continue
        room = budget - used - 1  # the piece's own line break
        if piece.media is None and room >= MIN_STAGE_CHARS // 2:
            queue[0] = _Piece(text=f"(continued) {piece.text[room:]}")
            part.append(_Piece(text=piece.text[:room]))
        elif not part:
            part.append(queue.popleft())  # an attachment larger than the part goes alone
        break
    return part


def _stage_messages(
    part: list[_Piece], checkpoint: str, prompt: str, number: int, last: bool
) -> tuple[Message, ...]:
    from dspy.lm15 import Message, TextPart  # noqa: PLC0415

    where = "This is the last part." if last else "More parts follow."
    head = (
        f"The conversation to checkpoint is too long to read in one request, so it is "
        f"sent in parts, oldest first. Below is part {number}. {where}"
    )
    if checkpoint:
        head += (
            f"\n\nThe checkpoint written from parts 1 to {number - 1}:\n\n{checkpoint}"
            f"\n\nWrite the checkpoint again so it covers that checkpoint and this part."
        )
    parts: list[Any] = [TextPart(text=f"{head}\n\nTranscript, part {number}:")]
    lines: list[str] = []
    for piece in part:
        if piece.media is None:
            lines.append(piece.text)
            continue
        if lines:
            parts.append(TextPart(text="\n".join(lines)))
            lines = []
        parts.append(piece.media)
    if lines:
        parts.append(TextPart(text="\n".join(lines)))
    parts.append(TextPart(text=prompt))
    return (Message(role="user", parts=tuple(parts)),)


def _report(stage: str, /, **fields: Any) -> None:
    from clio_agent.gact.compaction_progress import progress  # noqa: PLC0415

    trace.event("COMPACT", "%s %s", stage, " ".join(f"{k}={v}" for k, v in fields.items()))
    stream_audit(stage, **fields)
    progress(stage, **fields)


def _room(window: int, rate: float) -> int:
    """Characters one request may hold in ``window`` tokens at ``rate`` chars/token."""
    return int(window * FILL_SHARE * _SCALE.get() * rate) if window > 0 else 0


def _room_after(exc: BaseException, sent: int, room: int, rate: float) -> tuple[int, int, int]:
    """``(room, tokens, limit)`` after a request of ``sent`` characters was refused: from
    the provider's count and limit when the refusal carries them, else half of it."""
    reading = provider_prompt_reading(exc)
    if reading is None:
        return max(1, min(room, sent) // 2 if room else sent // 2), 0, 0
    tokens, limit = reading
    measured = min(rate, sent / tokens) if tokens else rate
    return min(_room(limit, measured), sent - 1), tokens, limit


def _no_room(room: int, prompt: str, checkpoint: str, window: int) -> BaseException:
    from dspy.lm15 import ContextLengthError  # noqa: PLC0415

    fit = f"the model's {window:,}-token context window" if window else "the model's window"
    return ContextLengthError(
        f"The compaction prompt ({len(prompt):,} characters) and the checkpoint written "
        f"so far ({len(checkpoint):,} characters) leave less than {MIN_STAGE_CHARS:,} "
        f"characters of the {room:,} one summary request may hold in {fit}."
    )


def fold_to_fit(
    send: Send,
    messages: Sequence[Message],
    prompt: str,
    *,
    window: int,
    rate: float = CHARS_PER_TOKEN,
    whole: Callable[[], str] | None = None,
    whole_chars: int = 0,
) -> str:
    """The checkpoint of ``messages`` written by ``prompt``, every request sized to fit.

    Args:
        send: Sends one request of plain messages (no tools) and returns its text.
        messages: What the checkpoint covers, whole.
        prompt: The rendered compaction prompt.
        window: The prompt limit the provider enforces, in tokens (``0``: unknown,
            measured by refusals alone).
        rate: Characters per token of the provider's count.
        whole: Sends the loop's own request with the prompt appended, in place of
            ``messages`` then the prompt through ``send``, when it fits.
        whole_chars: Characters of the request ``whole`` sends (system and tool
            schemas included); default the transcript's size.

    Raises:
        ValueError: a part's reply had no text (a checkpoint would lose that part).
        ContextLengthError: the prompt and checkpoint leave no room for a part.
    """
    pieces = _pieces(messages)
    size = sum(p.size for p in pieces) + len(prompt)
    whole_size = whole_chars or size
    room = _room(window, rate)
    if not room or (whole_size <= room and _SCALE.get() >= 1):
        from dspy.lm15 import Message, TextPart  # noqa: PLC0415

        prompted = (*messages, Message(role="user", parts=(TextPart(text=prompt),)))
        try:
            return until_sent(
                whole if whole is not None else lambda: send(prompted), part="whole context"
            )
        except refusals() as exc:
            room, tokens, limit = _room_after(exc, whole_size, room, rate)
            window = limit or window
            _report(
                WHOLE_REFUSED,
                chars=whole_size,
                tokens=tokens,
                limit=limit,
                room=room,
                error=type(exc).__name__,
            )
    else:
        _report(WHOLE_SIZED_OUT, chars=whole_size, room=room, window=window, rate=round(rate, 2))
    queue = deque(pieces)
    checkpoint = ""
    number = 0
    largest = 0
    while queue:
        budget = room - len(prompt) - len(checkpoint) - FRAME_CHARS
        if budget < MIN_STAGE_CHARS:
            raise _no_room(room, prompt, checkpoint, window)
        part = _take(queue, budget)
        request = _stage_messages(part, checkpoint, prompt, number + 1, last=not queue)
        sent = sum(p.size for p in part) + len(prompt) + len(checkpoint) + FRAME_CHARS
        try:
            reply = until_sent(partial(send, request), part=f"part {number + 1}")
        except refusals() as exc:
            queue.extendleft(reversed(part))
            room, tokens, limit = _room_after(exc, sent, room, rate)
            window = limit or window
            _report(
                STAGE_REFUSED,
                part=number + 1,
                chars=sent,
                tokens=tokens,
                limit=limit,
                room=room,
                error=type(exc).__name__,
            )
            continue
        if not reply.strip():
            raise ValueError(f"the summary LM returned no text for part {number + 1}")
        checkpoint = reply
        number += 1
        largest = max(largest, sent)
    _report(STAGED, parts=number, largest_chars=largest, chars=size, room=room, window=window)
    return checkpoint
