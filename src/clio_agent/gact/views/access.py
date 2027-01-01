"""The question above a view about what its plugin may reach on this computer, or lacks.

Three things are asked about in a conversation with a permission request, and here for a view
opened outside one:

* the next start of a plugin that was trusted where a sandbox held it, and that nothing can
  confine any more (:mod:`clio_agent.plugins.own_access`);
* a file outside the workspace that the open one names
  (:mod:`clio_agent.plugin_host.linked`);
* what its page wants that the plugin's class does not list, such as the microphone
  (:mod:`clio_agent.gact.views.capabilities`).

A fourth is asked here in a conversation too: a sign-in the plugin needs and the person has not
given (:mod:`clio_agent.plugin_host.key_question`).

The app hears ``view.access.requested``, asks, and posts ``{allow, file, capability, sign_in}`` to
``.../views/openings/{opening}/access``. A key goes to the plugin's sign-in route instead, which
answers the question (:meth:`AccessQuestions.given`).

One question for a plugin in a workspace is open at a time, and what tries the same meanwhile
has the same answer. A no holds while the server runs, and one to a sign-in while the view is
open. A view that is closed or ends takes its question away.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Literal

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.views.contract import (
    VIEW_ACCESS_REQUESTED,
    VIEW_ACCESS_SETTLED,
    ViewAccessRequested,
    ViewAccessSettled,
)
from clio_agent.gact.views.openings import OpenView, view_openings
from clio_agent.gact.views.protocol import PageCapability
from clio_agent.plugins.sign_ins import SignInRow

__all__ = ["AccessQuestions", "access_questions"]

type _Key = tuple[str, str, str]
#: What a question is about: a file, a capability or a sign-in, by name.
type _About = tuple[str, str, str]


class AccessQuestions:
    """The questions about plugins' access that wait above a view, and what was refused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: One at a time for a plugin in a workspace.
        self._asking: dict[_Key, threading.Lock] = {}
        #: By opening: the plugin and what it is about, set once it is answered, and the answer.
        self._waiting: dict[str, tuple[tuple[str, str], _About, threading.Event, list[bool]]] = {}
        #: By plugin and place: what was refused. Of a sign-in the place is the opening.
        self._refused: set[tuple[_Key, _About]] = set()

    def ask(
        self,
        app: Any,
        view: OpenView,
        *,
        allowed: Callable[[], bool],
        file: str = "",
        capability: str = "",
        sign_in: SignInRow | None = None,
        lacks: Literal["", "sandbox", "network"] = "",
        withdrawn: threading.Event | None = None,
        put: Callable[[], bool | None] | None = None,
    ) -> bool | None:
        """Ask above ``view`` whether its plugin may run with the person's own access, read
        ``file``, or have its page use ``capability``, or for the ``sign_in`` it lacks.

        Args:
            app: The app.
            view: The opening.
            allowed: Whether that was allowed by now, for what waited on another's question.
            file: The path of a file outside the workspace; empty when it is about none.
            capability: What the page wants; empty when it is about none.
            sign_in: The sign-in that is not there; ``None`` when it is about none.
            lacks: What this computer cannot hold the plugin with, when it is about its own
                access; empty otherwise.
            withdrawn: Takes the question away once it is set.
            put: Asks in the view's conversation, in place of above it. A no is then for that
                conversation.

        Returns:
            The person's answer, for the caller to keep; ``None``: the view was closed first,
            or the question withdrawn.
        """
        opening = view.opening
        where = opening.session_id if put is not None else None
        key = (*view.source.plugin, where or opening.workspace_id)
        about = (file, capability, sign_in.name if sign_in is not None else "")
        kept = (*view.source.plugin, opening.id) if sign_in is not None else key
        with self._lock:
            one = self._asking.setdefault(key, threading.Lock())
        with one:
            if allowed():
                return True
            if (kept, about) in self._refused:
                return False
            if put is not None:
                said = put()
                if said is False:
                    self._refused.add((key, about))
                return said
            over, answer = threading.Event(), list[bool]()
            with self._lock:
                self._waiting[opening.id] = (view.source.plugin, about, over, answer)
            row = ViewAccessRequested(
                opening=opening.id,
                plugin=view.source.plugin[1],
                plugin_title=opening.plugin_title,
                title=opening.title,
                file=file,
                capability=PageCapability(capability) if capability else "",
                marketplace=view.source.plugin[0],
                sign_in=sign_in,
                lacks=lacks,
            )
            try:
                _publish(app, VIEW_ACCESS_REQUESTED, row.encode())
                while not over.wait(0.2):
                    if view_openings(app).get(app, opening.id) is None:
                        break
                    if withdrawn is not None and withdrawn.is_set():
                        break
            finally:
                with self._lock:
                    self._waiting.pop(opening.id, None)
                _publish(app, VIEW_ACCESS_SETTLED, ViewAccessSettled(opening=opening.id).encode())
            if answer == [False]:
                self._refused.add((kept, about))
            return answer[0] if answer else None

    def answer(
        self, opening: str, *, allow: bool, file: str = "", capability: str = "", sign_in: str = ""
    ) -> bool:
        """The person's answer. ``False``: that was not asked above the view."""
        with self._lock:
            asked = self._waiting.get(opening)
            if asked is None or asked[1] != (file, capability, sign_in):
                return False
            del self._waiting[opening]
            asked[3].append(allow)
            asked[2].set()
        return True

    def given(self, plugin: tuple[str, str], sign_in: str) -> None:
        """The person gave ``plugin`` its secret ``sign_in``: what asked for it goes on."""
        with self._lock:
            asked = [
                opening
                for opening, (whose, about, _, _) in self._waiting.items()
                if whose == plugin and about == ("", "", sign_in)
            ]
        for opening in asked:
            self.answer(opening, allow=True, sign_in=sign_in)


def _publish(app: Any, kind: str, payload: dict[str, Any]) -> None:
    app.state.bus.publish(Event(type=kind, session_id=GLOBAL_EVENT_STREAM, payload=payload))


def access_questions(app: Any) -> AccessQuestions:
    """The app's questions, made on first use."""
    questions = getattr(app.state, "view_access_questions", None)
    if questions is None:
        questions = app.state.view_access_questions = AccessQuestions()
    return questions
