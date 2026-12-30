"""Hooks on the server's side: the table of points, and what firing one gives.

What an author imports is in :mod:`clio.hooks`. Here is what drives it: :data:`POINTS` says
where hooks run and what they may do there, :class:`HookDispatcher` fires a point, and
:class:`HookOutcome` is what comes of it.

This package and the modules it loads need the standard library, pydantic and ``clio`` only, so
the process of a plugin reads and writes the same messages with the same code. So do the chain
(:mod:`clio_agent.hooks._chain`) and what it runs on, which ``clio.testing.run_hook`` uses.

The server's side is imported where it is used: :mod:`clio_agent.hooks.engine` finds a
conversation's hooks and fires them, :mod:`clio_agent.hooks._transports` runs each kind, and
``tool_points``, ``user_prompt``, ``stop_loop``, ``answer`` and ``lifecycle`` make the events of
their points and apply what came of them.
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
