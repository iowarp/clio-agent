"""Hooks on the server's side: the table of points, and what firing one gives.

What an author imports is in :mod:`clio.hooks`. Here is what drives it: :data:`POINTS` says
where hooks run and what they may do there, :class:`HookDispatcher` fires a point, and
:class:`HookOutcome` is what comes of it.

This package and the modules it loads need the standard library, pydantic and ``clio`` only, so
the process of a plugin reads and writes the same messages with the same code.
"""

from clio.hooks.words import HookMode
from clio_agent.hooks._outcome import (
    HookDispatcher,
    HookFailure,
    HookOutcome,
    HookRecord,
    Taken,
)
from clio_agent.hooks._points import POINTS, HookPoint, accepts, point_of

__all__ = [
    "POINTS",
    "HookDispatcher",
    "HookFailure",
    "HookMode",
    "HookOutcome",
    "HookPoint",
    "HookRecord",
    "Taken",
    "accepts",
    "point_of",
]
