"""The hooks around a conversation: its start and its end, and before it is forked or rewound.

Each function makes the event of its point from what the call site has, fires it, and gives
back what the site can use.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from clio.hooks import On
from clio.hooks.events import SessionEndEvent, SessionForkEvent, SessionStartEvent
from clio.hooks.words import ForkKind, TurnKept
from clio_agent.hooks import _waiting, engine
from clio_agent.hooks._conversation import (
    HookRefused,
    in_conversation,
    name_of,
    refusal_of,
)

if TYPE_CHECKING:
    from clio_agent.gact.sessions import Session


class SessionStartStopped(Exception):
    """The turn was stopped while the hooks of a new conversation ran.

    ``invocation_started``: at least one of them ran. ``cleanup_confirmed``: none still does.
    """

    def __init__(self, *, invocation_started: bool = False, cleanup_confirmed: bool = True) -> None:
        super().__init__("the turn was stopped while the conversation's start hooks ran")
        self.invocation_started = invocation_started
        self.cleanup_confirmed = cleanup_confirmed


def may_run_at_start(session_id: str) -> bool:
    """Whether a hook of the conversation runs when it is created."""

    dispatcher = engine.installed()
    return dispatcher is not None and dispatcher.runs_on(On.session_start, session_id)


def session_started(session: Session, cancel: threading.Event | None) -> str:
    """Fire ``session_start``; the context its hooks add for the first turn.

    Raises:
        SessionStartStopped: ``cancel`` was set meanwhile.
    """

    outcome = engine.fire(
        On.session_start,
        SessionStartEvent(
            session_id=session.id,
            workspace_id=session.workspace_id,
            parent_session_id=str(session.parent_session_id or ""),
            agent=dict(session.agent),
            mode=session.mode,
        ),
        cancel,
    )
    if outcome.stopped:
        raise SessionStartStopped(
            invocation_started=bool(outcome.records),
            cleanup_confirmed=not outcome.still_running,
        )
    return outcome.added()


def session_ended(session: Session) -> None:
    """Fire ``session_end`` for a conversation that was removed."""

    engine.fire(
        On.session_end, SessionEndEvent(session_id=session.id, workspace_id=session.workspace_id)
    )


def keep_context(sessions: Any, session_id: str, text: str) -> None:
    """Have the conversation's first turn read ``text``, what :func:`session_started` gave."""

    _waiting.add_context(sessions, session_id, text)


def waiting_context(app: Any, session_id: str) -> list[tuple[str, str]]:
    """What was added for the agent and waits: what the conversation's start hooks gave, and what
    the person saved from a view. A turn takes it as it starts and before each of its steps."""

    return _waiting.take_context(app.state.sessions, session_id)


def before_fork(
    app: Any,
    session: Any,
    message: str | Callable[[Sequence[Any]], str],
    kind: ForkKind,
    *,
    leaves_out: bool = False,
) -> None:
    """Fire ``session_fork`` before anything is copied or taken back, and ask what hooks ask.

    ``message`` is the message the fork or rewind names, or finds it among the conversation's;
    hooks get the one that began its turn, which ``turn_start`` gave them, and how much of that
    turn stays. ``leaves_out``: the message named is the first to go, not the last to stay. For a
    thread of its own: it waits for the person. A message there is not is the caller's to refuse.

    Raises:
        HookRefused: A behavior, or the person it asked, refused.
    """

    dispatcher = engine.installed()
    with in_conversation(app, session.id):
        if dispatcher is None or not dispatcher.runs_on(On.session_fork, session.id):
            return
        messages = app.state.messages.get(session.id, [])
        named = message if isinstance(message, str) else message(messages)
        if named and all(row.id != named for row in messages):
            return
        began, keeps = _turn_of(messages, named, leaves_out=leaves_out)
        outcome = engine.fire(
            On.session_fork,
            SessionForkEvent(
                session_id=session.id,
                cwd=str(getattr(session, "workspace_root", "") or ""),
                kind=kind,
                message_id=began,
                keeps=keeps,
            ),
            threading.Event(),
        )
        if outcome.denied is not None:
            raise HookRefused(outcome.denied.reason, name_of(outcome.ended))
        if refused := refusal_of(app, session.id, outcome.questions):
            raise HookRefused(refused, name_of(outcome.questions[0]))


def _turn_of(messages: Sequence[Any], message_id: str, *, leaves_out: bool) -> tuple[str, TurnKept]:
    """The message that began the turn of ``message_id``, and how much of the turn stays.

    Without a message it is the last turn, and all of it stays.
    """

    named = next((at for at, row in enumerate(messages) if row.id == message_id), len(messages) - 1)
    began = next((at for at in range(named, -1, -1) if messages[at].role != "assistant"), None)
    if began is None:
        return "", TurnKept.whole
    end = named if leaves_out and message_id else named + 1
    later = messages[end:]
    if end == began:
        keeps = TurnKept.none
    elif later and later[0].role == "assistant":
        keeps = TurnKept.part
    else:
        keeps = TurnKept.whole
    return messages[began].id, keeps


__all__ = [
    "SessionStartStopped",
    "before_fork",
    "keep_context",
    "may_run_at_start",
    "session_ended",
    "session_started",
    "waiting_context",
]
