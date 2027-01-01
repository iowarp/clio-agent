"""One question to a person for everybody who waits for the same answer.

Two conversations of one workspace may need the same yes at the same time. The first puts the
question; the others join it and go on with its answer. Nobody holds a lock while a person thinks:
what is asked about something else is not affected, and a turn that is stopped leaves at once.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable

from clio_agent.runtime.commitment_activity import track

__all__ = ["ask_once"]


class _Question:
    """One that is open: whether it is over, and its answer (``None``: nobody gave one)."""

    def __init__(self) -> None:
        self.over = threading.Event()
        self.answer: bool | None = None


_LOCK = threading.Lock()  # held to look at the table alone
_OPEN: dict[Hashable, _Question] = {}
_LOOK_S = 0.1


def ask_once(
    about: Hashable, ask: Callable[[], bool | None], session_id: str, cancelled: threading.Event
) -> bool | None:
    """The answer of ``ask``, or of the question about the same that is open already.

    Args:
        about: What is asked about.
        ask: Puts the question and waits; ``None`` when it ended without an answer. Then one of
            those who joined asks in its place.
        session_id: The conversation that waits.
        cancelled: The end of its turn.

    Returns:
        The answer; ``None`` when this turn ended first.
    """
    while True:
        with _LOCK:
            found = _OPEN.get(about)
            if found is None:
                mine = _OPEN[about] = _Question()
        if found is None:
            try:
                mine.answer = ask()
                return mine.answer
            finally:
                with _LOCK:
                    del _OPEN[about]
                mine.over.set()
        with track(True, session_id=session_id):  # as for who asked: waiting is no standstill
            while not found.over.wait(_LOOK_S):
                if cancelled.is_set():
                    return None
        if found.answer is not None:
            return found.answer
        if cancelled.is_set():
            return None
