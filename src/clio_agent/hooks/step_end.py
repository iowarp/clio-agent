"""``step_end``: once a reply of the agent and the calls it made are recorded.

It fires on the agent's own loop, before the next request, on the thread of the turn. What a hook
adds there is read with the results of the step, ``compact`` runs before the next request, and
``finish`` ends the turn with a reason the person reads. Of the three the strongest counts when
one step gets several. After the last step of a turn there is no next request: what is added
waits for the next turn, and there is nothing left to end.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio.hooks import On
from clio.hooks.actions import Compact, Finish
from clio.hooks.calls import CallRecord, ContextSize
from clio.hooks.events import StepEndEvent
from clio.hooks.words import CallStatus
from clio_agent.hooks import _waiting, engine
from clio_agent.hooks._conversation import name_of
from clio_agent.hooks._outcome import Taken


@dataclass(frozen=True)
class Ended:
    """The turn ends after this step, because a behavior says so."""

    by: tuple[str, ...]
    reason: str

    @property
    def text(self) -> str:
        """For the person and for whoever waits for the answer."""

        return f"{', '.join(self.by)} ended this turn: {self.reason}"


def step_ended(
    loop: Any, *, text: str, thinking: Sequence[Any], rows: Sequence[Mapping[str, Any]]
) -> Ended | None:
    """Fire ``step_end`` for the step ``loop`` just recorded, and apply what came of it.

    ``rows`` are its calls: ``call_id`` as CLIO recorded it, ``name``, ``args``, ``result`` and
    ``ok``.

    Returns:
        That the turn ends here, when a hook has it end.
    """

    from clio_agent.gact import context  # noqa: PLC0415 - app layer

    dispatcher = engine.installed()
    sid = loop.session
    if dispatcher is None or context.active_react_run() >= 0:
        return None
    if not dispatcher.runs_on(On.step_end, sid):
        return None
    from clio_agent.lm.model_said import raise_if_stopped, where  # noqa: PLC0415

    outcome = engine.fire(
        On.step_end,
        StepEndEvent(
            **where(),
            text=text,
            thinking="".join(part.text for part in thinking),
            calls=_records_of(rows, sid),
            context=_size(loop),
        ),
    )
    raise_if_stopped(outcome)
    if added := outcome.added():
        loop.recorder.injections(_waiting.as_injection(added))
    if ended := _joined([t for t in outcome.taken if isinstance(t.action, Finish)]):
        return ended
    asked = [t.action.focus for t in outcome.taken if isinstance(t.action, Compact)]
    if asked:
        from clio_agent.plugin_host.context import ask_for_compaction  # noqa: PLC0415

        ask_for_compaction(context.active_app(), sid, "\n".join(filter(None, asked)))
    return None


def _joined(taken: Sequence[Taken]) -> Ended | None:
    if not taken:
        return None
    reasons = [t.action.reason for t in taken if isinstance(t.action, Finish)]
    names = tuple(dict.fromkeys(name_of(t) for t in taken))
    return Ended(names, " ".join(filter(None, reasons)) or "it gave no reason")


def _size(loop: Any) -> ContextSize:
    """How full the context was with the step's own request."""

    from clio_agent.gact import context  # noqa: PLC0415 - app layer
    from clio_agent.gact.runtime.context_tokens import _last_prompt_tokens  # noqa: PLC0415

    tokens = _last_prompt_tokens() or sum(
        loop.arc.segment_tokens_by_kind(loop.session, loop.scope).values()
    )
    return ContextSize(tokens=int(tokens), limit=int(context.active_react_context_window() or 0))


def _records_of(rows: Sequence[Mapping[str, Any]], session_id: str) -> tuple[CallRecord, ...]:
    """The calls ``rows`` name, from the conversation's record of each."""

    if not rows:
        return ()
    from clio_agent.gact.context import active_app  # noqa: PLC0415 - app layer
    from clio_agent.plugin_host._call_results import (  # noqa: PLC0415
        RecordedCalls,
        read_only_calls,
    )

    app = active_app()
    recorded = RecordedCalls(app, session_id) if app is not None else None
    reads_only = read_only_calls(app) if app is not None else None
    found = []
    for row in rows:
        name = str(row.get("call_id") or "")
        if recorded is not None and reads_only is not None and name in recorded.calls:
            found.append(recorded.record(name, reads_only=reads_only))
        else:  # a call with no row in the conversation, such as one that names no tool there is
            args = dict(row.get("args") or {})
            found.append(
                CallRecord(
                    ref="",
                    tool=str(row.get("name") or ""),
                    arguments=args,
                    original=args,
                    result=row.get("result"),
                    status=CallStatus.completed if row.get("ok", True) else CallStatus.failed,
                    conversation=session_id,
                )
            )
    return tuple(found)


__all__ = ["Ended", "step_ended"]
