"""Write a checkpoint of a context too large for one request: fold it in stages.

A summary request carries what it summarizes, so it can outgrow the model as the
context did. t3n-12 (``sess_b69037939b41``) shows how: the overflow recovery sent the
whole history in one request (998 KB, 317,225 tokens on a 272,000-token model) and
its retries grew. A session in that state could never recover.

:func:`fold_to_fit` never cuts content to make it fit. It first sends the whole
context in one request when that is the loop's own next request (which was measured as
a prompt), when it is estimated to fit, or when the window is unknown. When the model
refuses it, or it is estimated too large, the context is rendered as a
transcript and sent in parts, oldest first. Each part goes with the checkpoint written
so far and the compaction prompt, and its reply is the checkpoint of everything up to
that part. The last reply is the summary.

A part sized from the window (:data:`STAGE_SHARE` of it at :data:`CHARS_PER_TOKEN`) is
an estimate; the refusal is the measure. A refused part is sent again at half the
size. Text longer than a part is split into consecutive pieces, and attached images
and documents travel whole with the part that names them. Below :data:`MIN_STAGE_CHARS`
the refusal is raised: then the prompt and checkpoint alone do not fit, and the
compaction fails typed.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clio_agent.runtime import trace
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:  # the model stack loads with a turn, not with the app (lazy imports)
    from dspy.lm15 import Message

__all__ = [
    "CHARS_PER_TOKEN",
    "MIN_STAGE_CHARS",
    "STAGED",
    "STAGE_REFUSED",
    "STAGE_SHARE",
    "WHOLE_REFUSED",
    "fold_to_fit",
    "refusals",
]

#: Share of the context window one part of the transcript may fill. The rest holds the
#: compaction prompt, the checkpoint so far, the reply, and the gap between this
#: estimate and the provider's own count.
STAGE_SHARE = 0.4
#: Characters per token for the estimate. Tool output (JSON, numbers, paths) is denser
#: than prose; GitHub Copilot counted 3.1 characters per token on t3n-12's history.
CHARS_PER_TOKEN = 3
#: Estimated transcript characters of one attached image or document.
MEDIA_CHARS = 6_000
#: Smallest part sent; a refusal below it is raised.
MIN_STAGE_CHARS = 2_000
#: Traced when the whole context was refused and it is folded in parts instead.
WHOLE_REFUSED = "compaction_whole_refused"
#: Traced when a part was refused and is sent again at half the size.
STAGE_REFUSED = "compaction_stage_refused"
#: Traced when a checkpoint was written in parts (how many, and the part size).
STAGED = "compaction_staged"

#: Sends one request's messages and returns the reply's text.
Send = Callable[[tuple["Message", ...]], str]

_MEDIA_TYPES = frozenset({"image", "audio", "video", "document", "binary"})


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


def _pieces(messages: Sequence[Any]) -> list[_Piece]:
    """``messages`` as transcript lines, each attachment kept as its own piece."""
    pieces: list[_Piece] = []
    for message in messages:
        role = str(getattr(message, "role", "")).upper()
        for part in getattr(message, "parts", ()):
            kind = str(getattr(part, "type", ""))
            if kind in ("text", "thinking", "refusal"):
                if part.text.strip():
                    label = f"{role} (thinking)" if kind == "thinking" else role
                    pieces.append(_Piece(text=f"{label}: {part.text.strip()}"))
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
        room = budget - used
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
    trace.event("COMPACT", "%s %s", stage, " ".join(f"{k}={v}" for k, v in fields.items()))
    stream_audit(stage, **fields)


def fold_to_fit(
    send: Send,
    messages: Sequence[Message],
    prompt: str,
    *,
    window: int,
    whole: Callable[[], str] | None = None,
) -> str:
    """The checkpoint of ``messages`` written by ``prompt``, every request fitting.

    Args:
        send: Sends one request of plain messages (no tools) and returns its text.
        messages: What the checkpoint covers, whole.
        prompt: The rendered compaction prompt.
        window: The model's context window in tokens (``0``: unknown, measured by
            refusals alone).
        whole: Sends the loop's own request with the prompt appended, always tried
            first (default: ``messages`` then the prompt through ``send``, tried only
            when estimated to fit or the window is unknown).

    Raises:
        ValueError: a part's reply had no text (a checkpoint would lose that part).
        ContextLengthError: a part of :data:`MIN_STAGE_CHARS` was refused.
    """
    pieces = _pieces(messages)
    size = sum(p.size for p in pieces) + len(prompt)
    budget = int(window * STAGE_SHARE * CHARS_PER_TOKEN) if window > 0 else 0
    if whole is not None or not budget or size <= budget:
        from dspy.lm15 import Message, TextPart  # noqa: PLC0415

        prompted = (*messages, Message(role="user", parts=(TextPart(text=prompt),)))
        try:
            return whole() if whole is not None else send(prompted)
        except refusals() as exc:
            _report(WHOLE_REFUSED, chars=size, window=window, error=type(exc).__name__)
            if not budget or size <= budget:  # estimated to fit, and it did not
                budget = size // 2
            budget = max(MIN_STAGE_CHARS, budget)
    queue = deque(pieces)
    checkpoint = ""
    number = 0
    while queue:
        part = _take(queue, budget)
        request = _stage_messages(part, checkpoint, prompt, number + 1, last=not queue)
        try:
            reply = send(request)
        except refusals() as exc:
            queue.extendleft(reversed(part))
            _report(STAGE_REFUSED, part=number + 1, chars=budget, error=type(exc).__name__)
            if budget <= MIN_STAGE_CHARS:
                raise
            budget = max(MIN_STAGE_CHARS, budget // 2)
            continue
        if not reply.strip():
            raise ValueError(f"the summary LM returned no text for part {number + 1}")
        checkpoint = reply
        number += 1
    _report(STAGED, parts=number, part_chars=budget, chars=size, window=window)
    return checkpoint
