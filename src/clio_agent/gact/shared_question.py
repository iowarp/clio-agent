"""One question to a person for everybody who waits for the same answer.

Two conversations of one workspace may need the same yes at the same time. Each shows the card, so
that whoever looks at either knows what it waits for, and the first answer in one of them is the
answer in all: the other cards close with it, and it is kept once. Nobody holds a lock while a
person thinks. What is asked about something else is not affected, and a turn that is stopped
takes its own card back and leaves the others theirs.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Hashable, Mapping
from typing import Any

__all__ = ["FIELD", "Asking", "ask_once", "others"]

#: In the context and the permission row of a card: which question it is one of the cards of.
FIELD = "shared_question"


class _Question:
    """One that is open in some conversations."""

    def __init__(self) -> None:
        self.mark = f"question_{uuid.uuid4().hex[:12]}"
        self.waiting = 0
        self.answer: bool | None = None
        #: Set once the answer is kept: who else waits for it reads it where it is kept.
        self.kept = threading.Event()


class Asking(threading.Event):
    """What one conversation puts its card with: set when that card has to go, since its turn
    ended or the question was answered elsewhere."""

    def __init__(self, question: _Question, cancelled: threading.Event | None) -> None:
        super().__init__()
        self._question, self._cancelled = question, cancelled

    @property
    def stopped(self) -> bool:
        """Whether the turn itself ended."""
        return self._cancelled is not None and self._cancelled.is_set()

    def is_set(self) -> bool:
        return self.stopped or self._question.answer is not None

    def card(self, context: Mapping[str, Any]) -> dict[str, Any]:
        """``context`` of a card that is one of this question's."""
        return {**context, FIELD: self._question.mark}


_LOCK = threading.Lock()  # held to look at the table alone
_OPEN: dict[Hashable, _Question] = {}


def ask_once(
    app: Any,
    about: Hashable,
    cancelled: threading.Event | None,
    *,
    settled: Callable[[], bool | None],
    put: Callable[[Asking], bool | None],
    keep: Callable[[bool], None],
) -> bool | None:
    """The person's answer, given in this conversation or in another that asks the same.

    Args:
        app: The app.
        about: What is asked about.
        cancelled: The end of this conversation's turn.
        settled: An answer that is kept already; ``None``: there is none.
        put: Shows the card here and waits; ``None`` when it ended without an answer.
        keep: Keeps the answer. Called once, by the conversation it was given in.

    Returns:
        The answer; ``None`` when this turn ended first.
    """
    with _LOCK:
        question = _OPEN.setdefault(about, _Question())
        question.waiting += 1
    try:
        asking = Asking(question, cancelled)
        # After joining: one that was answered and kept just before has left the table.
        if question.answer is None and (known := settled()) is not None:
            return known
        answer = put(asking) if question.answer is None else None
        with _LOCK:
            first = answer is not None and question.answer is None
            if first:
                question.answer = answer
        if first and answer is not None:
            try:
                keep(answer)
                return answer
            finally:
                question.kept.set()
                _close_others(app, question.mark, answer)
        while question.answer is not None and not question.kept.wait(0.1):
            if asking.stopped:
                return None
        return question.answer
    finally:
        with _LOCK:
            question.waiting -= 1
            if not question.waiting and _OPEN.get(about) is question:
                del _OPEN[about]


def others(app: Any, row: Mapping[str, Any]) -> int:
    """How many other conversations show the question of the permission ``row``, still open."""
    mark = row.get(FIELD)
    if not mark or row.get("status") != "pending":
        return 0
    rows = list(app.state.permissions.values())
    return sum(
        one is not row and one.get(FIELD) == mark and one.get("status") == "pending" for one in rows
    )


def _close_others(app: Any, mark: str, answer: bool) -> None:
    """Answer the other conversations' cards as this one was. One that is just being shown goes
    by itself (:meth:`Asking.is_set`)."""
    from clio_agent.gact.permission_gate import resolve_permission  # noqa: PLC0415 - import cycle

    for row in list(app.state.permissions.values()):
        if row.get(FIELD) == mark and row.get("status") == "pending":
            resolve_permission(app, row["id"], "allow" if answer else "deny")
