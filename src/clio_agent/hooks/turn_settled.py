"""``turn_settled``: once everything about a turn is saved and shown.

A hook there has no say in the answer. It may follow up: its text starts another turn once this
one has let go of the conversation, and that turn says who started it. The person's Stop ends
what would follow too, until they write again. How many turns in a row plugins may start is
:data:`LIMIT_KEY`; past it the person is asked, and nobody there means no.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from clio.hooks import On
from clio.hooks.actions import Ask, FollowUp
from clio.hooks.events import TurnSettledEvent
from clio.hooks.words import Power, TurnStatus, Unattended
from clio_agent.hooks import engine
from clio_agent.hooks._conversation import in_conversation, name_of, refusal_of
from clio_agent.hooks._outcome import Taken
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.hooks.prompt_source import FOLLOW_UP_KEY, PLUGIN_TURNS_KEY, source_of

if TYPE_CHECKING:
    from clio_agent.gact.types import Message

LIMIT_KEY = "hooks.plugin_turns"
LIMIT_ENV = "CLIO_HOOKS_PLUGIN_TURNS"
_LIMIT = 5
#: The typed reason of a follow-up that did not start.
NOT_FOLLOWED = "hook_follow_up_refused"


def turn_settled(
    app: Any, *, session_id: str, message: Message, answer: str, status: TurnStatus
) -> None:
    """Fire ``turn_settled`` for the turn ``message`` began, and start what follows it."""

    dispatcher = engine.installed()
    if dispatcher is None or not dispatcher.runs_on(On.turn_settled, session_id):
        return
    session = app.state.sessions.get(session_id)
    turns = int((message.metadata or {}).get(PLUGIN_TURNS_KEY) or 0)
    stopped = status is TurnStatus.stopped
    outcome = engine.fire(
        On.turn_settled,
        TurnSettledEvent(
            session_id=session_id,
            turn_id=message.id,
            cwd=str(getattr(session, "workspace_root", "") or ""),
            answer=answer,
            status=status,
            source=source_of(app, session_id, message),
            plugin_turns=turns,
        ),
        lacks=frozenset({Power.follow_up}) if stopped else frozenset(),
    )
    follow = [taken for taken in outcome.taken if isinstance(taken.action, FollowUp)]
    if outcome.stopped or not follow:
        return
    if turns < _limit():
        _start(app, session_id, follow, turns + 1)
        return
    # The person may take their time, and the conversation is not held for the answer.
    threading.Thread(
        target=_ask_first,
        args=(app, session_id, follow, turns),
        name=f"clio-follow-up-{session_id}",
        daemon=True,
    ).start()


def _limit() -> int:
    from clio_agent import conf  # noqa: PLC0415 - app layer

    return max(int(conf.resolve(LIMIT_KEY, env=LIMIT_ENV, default=_LIMIT, cast=conf.as_int)), 0)


def _start(app: Any, session_id: str, follow: list[Taken], turns: int) -> None:
    from clio_agent.gact.session_input import accept_session_input  # noqa: PLC0415 - app layer

    for taken in follow:
        assert isinstance(taken.action, FollowUp)
        accept_session_input(
            app,
            session_id,
            taken.action.text,
            metadata={
                FOLLOW_UP_KEY: name_of(taken),
                PLUGIN_TURNS_KEY: turns,
                "plugin": taken.plugin,
                "hook": taken.hook,
            },
        )


def _ask_first(app: Any, session_id: str, follow: list[Taken], turns: int) -> None:
    """Ask whether plugins may go on, and start what follows after a yes."""

    names = ", ".join(dict.fromkeys(name_of(taken) for taken in follow))
    times = "1 turn" if turns == 1 else f"{turns} turns"
    question = Ask(
        f"Plugins have started {times} in a row here. May {names} start another?",
        always=True,
        unattended=Unattended.deny,
    )
    asked = Taken(follow[0].hook, question, follow[0].plugin, names)
    with in_conversation(app, session_id):
        refused = refusal_of(app, session_id, [asked])
        if refused is None:
            _start(app, session_id, follow, 1)
            return
    record_hook_reason(NOT_FOLLOWED, hook_id=asked.hook, session_id=session_id, error=refused)


__all__ = ["LIMIT_KEY", "NOT_FOLLOWED", "turn_settled"]
