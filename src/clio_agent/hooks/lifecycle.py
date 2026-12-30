"""The hooks around a conversation: its start and end, its subagents, a compaction.

Each function makes the event of its point from what the call site has, fires it, and gives
back what the site can use. What a site cannot apply yet is refused as unsupported, with the
reason in the hook's record.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.calls import CallRecord
from clio.hooks.events import (
    PreCompactEvent,
    SessionEndEvent,
    SessionStartEvent,
    StepEndEvent,
    SubagentStartEvent,
    SubagentStopEvent,
)
from clio.hooks.view import TextPart, ViewMessage, ViewRole
from clio.hooks.words import CallStatus, CompactReason, Power, TurnStatus
from clio_agent.hooks import _waiting, engine
from clio_agent.tools.harness_notes import HOOK_MARKER

if TYPE_CHECKING:
    from clio_agent.gact.sessions import Session

#: A subagent is admitted before its start fires, and its answer is out before its end does.
_START_LACKS = frozenset({Power.deny, Power.ask, Power.change})
_STOP_LACKS = frozenset({Power.deny, Power.change, Power.add})
#: The compaction is decided and planned before its hooks run.
_COMPACT_LACKS = frozenset({Power.deny, Power.change})
#: The turn is over when the batch fires.
_BATCH_LACKS = frozenset({Power.add, Power.compact, Power.finish})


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
    """What the conversation's start hooks added, for the turn that starts now."""

    return _waiting.as_injection(_waiting.take_context(app.state.sessions, session_id))


def subagent_started(app: Any, *, session_id: str, cwd: str, task_id: str) -> None:
    """Fire ``subagent_start``; the subagent reads what its hooks add."""

    outcome = engine.fire(
        On.subagent_start,
        SubagentStartEvent(session_id=session_id, cwd=cwd, task_id=task_id),
        lacks=_START_LACKS,
    )
    _waiting.add_context(app.state.sessions, session_id, outcome.added())


def subagent_stopped(*, session_id: str, cwd: str, task_id: str, status: str) -> None:
    """Fire ``subagent_stop`` for a subagent that ended with ``status``."""

    ended = TurnStatus.stopped if status == "cancelled" else TurnStatus.completed
    engine.fire(
        On.subagent_stop,
        SubagentStopEvent(
            session_id=session_id,
            cwd=cwd,
            task_id=task_id,
            status=TurnStatus.failed if status == "failed" else ended,
        ),
        lacks=_STOP_LACKS,
    )


def before_compaction(
    *, session_id: str, cwd: str, records: Sequence[str], transcript: str, asked: bool
) -> str:
    """Fire ``pre_compact``; what its hooks add, for the agent to read with the summary.

    ``records`` are the context records the summary will stand for, and ``transcript`` their
    text as one; ``asked`` says that somebody asked for the compaction.
    """

    parts = tuple(
        TextPart(id=record, text="" if number else transcript)
        for number, record in enumerate(records)
    )
    outcome = engine.fire(
        On.pre_compact,
        PreCompactEvent(
            session_id=session_id,
            cwd=cwd,
            messages=(ViewMessage(ViewRole.user, parts),) if parts else (),
            reason=CompactReason.asked if asked else CompactReason.threshold,
        ),
        lacks=_COMPACT_LACKS,
    )
    added = outcome.added()
    return f"{HOOK_MARKER}{added}" if added else ""


def tools_ran(tools: Sequence[Any], *, session_id: str, turn_id: str, cwd: str) -> None:
    """Fire ``tool_batch`` once for the calls of a turn that is over, as CLIO recorded them."""

    dispatcher = engine.installed()
    if dispatcher is None or not dispatcher.runs_on(On.tool_batch, session_id):
        return
    engine.fire(
        On.tool_batch,
        StepEndEvent(
            event=HOOK_EVENTS[On.tool_batch],
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
            calls=_records_of([row for row in tools if isinstance(row, dict)], session_id),
        ),
        lacks=_BATCH_LACKS,
    )


def _records_of(rows: Sequence[Mapping[str, Any]], session_id: str) -> tuple[CallRecord, ...]:
    """The calls ``rows`` name, from the conversation's record of each."""

    from clio_agent.gact.context import active_app  # noqa: PLC0415 - app layer
    from clio_agent.plugin_host._call_results import (  # noqa: PLC0415
        RecordedCalls,
        read_only_calls,
    )

    app = active_app()
    if app is None:
        return tuple(CallRecord(ref="", tool=str(row.get("name") or "")) for row in rows)
    recorded, reads_only = RecordedCalls(app, session_id), read_only_calls(app)
    found = []
    for row in rows:
        name = str(row.get("call_id") or "")
        if name in recorded.calls:
            found.append(recorded.record(name, reads_only=reads_only))
        else:  # a call with no row in the conversation, such as a page's
            found.append(
                CallRecord(
                    ref="",
                    tool=str(row.get("name") or row.get("tool") or ""),
                    arguments=dict(row.get("args") or {}),
                    original=dict(row.get("args") or {}),
                    result=row.get("result"),
                    status=CallStatus.completed if row.get("ok", True) else CallStatus.failed,
                    conversation=session_id,
                )
            )
    return tuple(found)


__all__ = [
    "SessionStartStopped",
    "before_compaction",
    "keep_context",
    "may_run_at_start",
    "session_ended",
    "session_started",
    "subagent_started",
    "subagent_stopped",
    "tools_ran",
    "waiting_context",
]
