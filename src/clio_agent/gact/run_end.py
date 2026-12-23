"""When a run ends: no turn of its session tree is running any more.

What a run was given for its length (folders, :mod:`clio_agent.gact.run_folders`; trust in
plugins, :mod:`clio_agent.gact.run_trust`) is taken back here. A turn that starts later, for
the script's next message or a result that came in, is given it again.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


def _running(app: Any, run: str) -> str:
    """A session of ``run``'s tree with a turn running now, or ``""``."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415

    for session_id in app.state.turn_runner.active_sessions():
        root = run_root(app, session_id)
        if root is not None and root.id == run:
            return str(session_id)
    return ""


def is_running(app: Any, run: str) -> bool:
    """Whether a turn of the run whose root session is ``run`` is running."""

    return bool(_running(app, run))


def when_ended(app: Any, run: str, name: str, end: Callable[[Any, str], None]) -> None:
    """Call ``end(app, run)`` once ``run`` has ended, on a thread of its own.

    Args:
        app: The running application.
        run: The run's root session.
        name: The thread's name.
        end: What to do. It may wait: it is off the application's loop.
    """

    def released() -> None:
        # A turn ended: the run has too, or the next of its turns to end is waited for.
        if session_id := _running(app, run):
            app.state.turn_runner.run_when_released(session_id, released)
            return
        threading.Thread(target=end, args=(app, run), name=name, daemon=True).start()

    app.state.turn_runner.run_when_released(run, released)


__all__ = ["is_running", "when_ended"]
