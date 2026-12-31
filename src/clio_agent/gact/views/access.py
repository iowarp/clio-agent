"""The question above a view about what its plugin may reach on this computer.

Two things are asked about in a conversation with a permission request, and here for a view
opened outside one:

* the next start of a plugin that was trusted where a sandbox held it, and that nothing can
  confine any more (:mod:`clio_agent.plugins.own_access`);
* a file outside the workspace that the open one names
  (:mod:`clio_agent.plugin_host.linked`).

The app hears ``view.access.requested``, asks, and posts ``{allow, file}`` to
``.../views/openings/{opening}/access``.

One question for a plugin in a workspace is open at a time, and what tries the same meanwhile
has the same answer. A no holds while the server runs. A view that is closed or ends takes its
question away.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.views.contract import (
    VIEW_ACCESS_REQUESTED,
    VIEW_ACCESS_SETTLED,
    ViewAccessRequested,
    ViewAccessSettled,
)
from clio_agent.gact.views.openings import OpenView, view_openings

__all__ = ["AccessQuestions", "access_questions"]

type _Key = tuple[str, str, str]


class AccessQuestions:
    """The questions about plugins' access that wait above a view, and what was refused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: One at a time for a plugin in a workspace.
        self._asking: dict[_Key, threading.Lock] = {}
        #: By opening: the file it is about, set once it is answered, and the answer.
        self._waiting: dict[str, tuple[str, threading.Event, list[bool]]] = {}
        self._refused: set[tuple[_Key, str]] = set()

    def ask(
        self, app: Any, view: OpenView, *, allowed: Callable[[], bool], file: str = ""
    ) -> bool | None:
        """Ask above ``view`` whether its plugin may run with the person's own access, or read
        ``file``.

        Args:
            app: The app.
            view: The opening.
            allowed: Whether that was allowed by now, for what waited on another's question.
            file: The path of a file outside the workspace; empty for the plugin's own access.

        Returns:
            The person's answer, for the caller to keep; ``None``: the view was closed first.
        """
        opening = view.opening
        key = (*view.source.plugin, opening.workspace_id)
        with self._lock:
            one = self._asking.setdefault(key, threading.Lock())
        with one:
            if allowed():
                return True
            if (key, file) in self._refused:
                return False
            over, answer = threading.Event(), list[bool]()
            with self._lock:
                self._waiting[opening.id] = (file, over, answer)
            row = ViewAccessRequested(
                opening=opening.id,
                plugin=view.source.plugin[1],
                plugin_title=opening.plugin_title,
                title=opening.title,
                file=file,
            )
            try:
                _publish(app, VIEW_ACCESS_REQUESTED, row.encode())
                while not over.wait(0.2):
                    if view_openings(app).get(app, opening.id) is None:
                        break
            finally:
                with self._lock:
                    self._waiting.pop(opening.id, None)
                _publish(app, VIEW_ACCESS_SETTLED, ViewAccessSettled(opening=opening.id).encode())
            if answer == [False]:
                self._refused.add((key, file))
            return answer[0] if answer else None

    def answer(self, opening: str, *, allow: bool, file: str = "") -> bool:
        """The person's answer. ``False``: that was not asked above the view."""
        with self._lock:
            asked, over, answer = self._waiting.get(opening, ("", None, []))
            if over is None or asked != file:
                return False
            del self._waiting[opening]
            answer.append(allow)
            over.set()
        return True


def _publish(app: Any, kind: str, payload: dict[str, Any]) -> None:
    app.state.bus.publish(Event(type=kind, session_id=GLOBAL_EVENT_STREAM, payload=payload))


def access_questions(app: Any) -> AccessQuestions:
    """The app's questions, made on first use."""
    questions = getattr(app.state, "view_access_questions", None)
    if questions is None:
        questions = app.state.view_access_questions = AccessQuestions()
    return questions
