"""The place of a tool call among the calls the agent made in one step.

The calls of a step run at the same time, so what they write lands in any order. Whoever keeps
something for the person to read, such as a plugin's records, puts it in the order of the calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: The step, and the place in it, of the call that runs in this context; ``("", 0)`` in none.
STEP_PLACE: ContextVar[tuple[str, int]] = ContextVar("clio_step_place", default=("", 0))


@contextmanager
def at_place(step: str, place: int) -> Iterator[None]:
    """Run the call that is number ``place`` of ``step``."""

    token = STEP_PLACE.set((step, place))
    try:
        yield
    finally:
        STEP_PLACE.reset(token)


__all__ = ["STEP_PLACE", "at_place"]
