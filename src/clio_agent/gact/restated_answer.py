"""A stop-hook re-drive's finish that restates the previous answer adds nothing.

A stop hook (``science-log.study-recorded``, the plan reminder) re-drives a settled
turn with ``stop_loop_redrive`` input. The model often finishes that turn by giving
the same answer again, and both copies used to show in the transcript and the
export ("3.126 3.126"). The re-drive turn's transcript therefore holds each text
part while it is still a prefix of the previous answer: once the text diverges it
is announced and streams as usual; if it closes equal to the previous answer it is
dropped, with a typed ``restated_answer_dropped`` reason in the stream audit and on
the assistant message. ``state.answer_text`` is untouched, so the turn still
settles with its answer and is never reported as an empty response.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from clio_agent.gact.types import Message, Part
from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)

#: The assistant-message metadata key (and audit reason) for a dropped restatement.
RESTATED_ANSWER_DROPPED = "restated_answer_dropped"


def normalized(text: str) -> str:
    """The answer with whitespace runs collapsed, for the equality check."""

    return " ".join(str(text or "").split())


def previous_answer(messages: Iterable[Message]) -> str:
    """The answer the person last saw before this re-drive, normalized.

    Walks back to the latest assistant answer part. A re-drive turn whose own
    restatement was dropped has none, so the walk carries on to the turn before
    it. A message from the person ends the walk: a new request is not a re-drive.
    """

    for message in reversed(list(messages)):
        role = getattr(message, "role", "")
        if role == "user":
            return ""
        if role != "assistant":
            continue
        answers = [
            part.text
            for part in getattr(message, "parts", ()) or ()
            if part.type == "text"
            and part.metadata.get("signature_field_name") == "answer"
            and (part.text or "").strip()
        ]
        if answers:
            return normalized(answers[-1])
    return ""


def arm_restatement_hold(app: Any, sid: str, transcript: Any, user_msg: Message) -> None:
    """Arm the turn's transcript to hold a restatement when a stop hook re-drove it."""

    if not (user_msg.metadata or {}).get("stop_loop_redrive"):
        return
    messages: Any = getattr(getattr(app, "state", None), "messages", None)
    if not hasattr(messages, "get"):
        return
    previous = previous_answer(messages.get(sid, []) or [])
    if previous:
        transcript.hold_restatement(previous)


def still_restating(held: str, previous: str) -> bool:
    """Whether the held text so far could still turn out to equal ``previous``."""

    return bool(previous) and previous.startswith(normalized(held))


def report_restated_answer_dropped(
    *, session_id: str, turn_id: str, part: Part | None, chars: int, path: str
) -> None:
    """Log and audit one dropped restatement of the previous answer."""

    logger.info(
        "turn_transcript %s session=%s turn=%s part=%s path=%s",
        RESTATED_ANSWER_DROPPED,
        session_id,
        turn_id,
        part.id if part is not None else "",
        path,
    )
    stream_audit(
        f"transcript.{RESTATED_ANSWER_DROPPED}",
        session_id=session_id,
        turn_id=turn_id,
        part_id=part.id if part is not None else "",
        chars=chars,
        path=path,
        reason=RESTATED_ANSWER_DROPPED,
    )


__all__ = [
    "RESTATED_ANSWER_DROPPED",
    "arm_restatement_hold",
    "normalized",
    "previous_answer",
    "report_restated_answer_dropped",
    "still_restating",
]
