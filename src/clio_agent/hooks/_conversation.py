"""A point that fires for a conversation outside its turn, and the person's answer there.

A call and a turn have their own ways to ask (``gact/call_hooks.py``,
:mod:`clio_agent.hooks.turn_approval`). Before a fork, before a subagent starts and after a turn
there is neither, so the question is one of the conversation's own, as ``host.questions`` asks
it: it shows, is answered and is kept like any other.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from clio.hooks.actions import Ask
from clio.host import HostError
from clio_agent.hooks._outcome import Taken

if TYPE_CHECKING:
    from fastapi import HTTPException

#: The code of an error and of a refusal that is a behavior's word.
HOOK_DENIED = "hook_denied"


class HookRefused(Exception):
    """A behavior, or the person it asked, refused what was about to happen."""

    def __init__(self, reason: str, by: str) -> None:
        super().__init__(reason or f"{by} stopped this")
        self.reason = str(self)
        self.by = by


@contextmanager
def in_conversation(app: Any, session_id: str) -> Iterator[None]:
    """Bind the conversation where no turn of it runs: its plugins' hooks are found by it."""

    from clio_agent.gact import context  # noqa: PLC0415 - app layer

    with ExitStack() as bound:
        if context.active_app() is not app or context.active_session_id() != session_id:
            bound.callback(context.reset, context.set_app(app))
            bound.callback(context.reset, context.set_session_id(session_id))
        yield


def name_of(taken: Taken | None) -> str:
    """The behavior by the name a person knows."""

    return (taken.title or taken.plugin or taken.hook) if taken is not None else "A behavior"


def refusal_of(app: Any, session_id: str, asked: Iterable[Taken]) -> str | None:
    """Ask the person each question; ``None`` when every answer was a yes.

    Waits for the answers, so it is for a thread of its own and never the event loop's. The
    first no ends it. What happens with nobody there, and in the approval mode that approves
    everything, is what ``host.questions`` does.

    Returns:
        Why it is refused, with the person's own words when they gave some.
    """

    from clio_agent.plugin_host._scope import HostScope  # noqa: PLC0415 - app layer
    from clio_agent.plugin_host.questions import HostQuestions  # noqa: PLC0415

    for taken in asked:
        action = taken.action
        if not isinstance(action, Ask):
            continue
        questions = HostQuestions(HostScope(app, taken.plugin or taken.hook, session_id))
        try:
            answer = asyncio.run(
                questions.ask(
                    action.question,
                    options=action.options,
                    approves=action.approves,
                    always=action.always,
                    unattended=action.unattended,
                )
            )
        except HostError as failed:
            return f"{name_of(taken)} asked, and there was no answer: {failed}"
        if not answer.approved:
            said = answer.comment or answer.choice
            told = f"{name_of(taken)} asked: {action.question} The answer was no"
            return f"{told} ({said})." if said and said != "No" else f"{told}."
    return None


def http_refusal(session_id: str, refused: HookRefused) -> HTTPException:
    """The error of a request that a behavior refused: 403 ``hook_denied``, with its reason."""

    from fastapi import HTTPException  # noqa: PLC0415 - app layer

    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    error = ErrorInfo(
        error=HOOK_DENIED,
        message=refused.reason,
        details={"session_id": session_id, "behavior": refused.by},
        recoverable=True,
    )
    return HTTPException(
        status_code=403, detail=ErrorEnvelope(error=error).model_dump(exclude_none=True)
    )


__all__ = ["HOOK_DENIED", "HookRefused", "http_refusal", "in_conversation", "name_of", "refusal_of"]
