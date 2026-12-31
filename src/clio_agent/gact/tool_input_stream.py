"""What a tool is being given shows in the conversation while the model writes it.

A model writes a file, a script or a plugin as one argument, which can take minutes. The
provider's fragments are read as they come (:class:`~clio_agent.lm.argument_reader.ArgumentReader`)
and published as ``tool.input.delta``: which tool, which argument, the new text of it and where
in the argument it starts. They are published at most every :data:`INTERVAL_S`, not one for each
fragment, and only to who is watching: nothing of them is recorded, the finished call is.

A call that is being written already has the id its row gets when it runs
(:func:`clio_agent.tools.tool_observation.call_identity_scope`), so the preview becomes that
row. A call that gets no row ends with ``dropped`` or ``stopped``.

A provider that sends the arguments whole shows nothing here; its call appears when it runs. Nor
is a call shown whose reply a hook may still change, the ``submit`` that ends a turn, and a
hand-off, which has its own card.

This is for showing only. The call runs on the reply the engine finished, and arguments that are
no JSON object are refused before the tool (:func:`refuse_unreadable`).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from clio_agent.arc.clock import utcnow_iso
from clio_agent.gact import context
from clio_agent.gact.reasoning_extract import _get, chunk_delta
from clio_agent.lm.argument_reader import ArgumentReader

#: The event of the session's stream. Live only: never replayed, never recorded.
EVENT = "tool.input.delta"
#: How long what a model wrote waits, at most, before it is shown.
INTERVAL_S = 0.05
#: The one key of a call whose arguments the engine could not read.
_UNREAD = "partial_json"


class InputState(StrEnum):
    """Where a call is that is being written."""

    writing = "writing"
    #: Its arguments are finished; it has not started yet (a person may be asked first).
    written = "written"
    #: The reply ended before the call could run.
    stopped = "stopped"
    #: The call will not run and there is nothing to say of it: its reply is asked for again.
    dropped = "dropped"


class StopReason(StrEnum):
    """Why a call that was being written did not run."""

    cancelled = "cancelled"
    output_limit = "output_limit"
    failed = "failed"


@dataclass
class _Draft:
    """One call that is being written."""

    turn_id: str
    agent_id: str
    scope: str
    provider_id: str = ""
    tool: str = ""
    title: str = ""
    call_id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex[:12]}")
    started_at: str = field(default_factory=utcnow_iso)
    began: float = field(default_factory=time.monotonic)
    reader: ArgumentReader = field(default_factory=ArgumentReader)
    state: InputState = InputState.writing
    shown: bool = False
    dirty: bool = False
    #: It is written on the loop of the models and read whole on the server's.
    lock: threading.Lock = field(default_factory=threading.Lock)

    def write(self, fragment: str) -> None:
        """Read the next ``fragment`` of the arguments."""

        with self.lock:
            self.reader.feed(fragment)
            self.dirty = True

    def payload(self, *, whole: bool = False, reason: str = "") -> dict[str, Any]:
        """The event: what is new since the last one, or all of it (``whole``)."""

        with self.lock:
            return self._payload(whole, reason)

    def _payload(self, whole: bool, reason: str) -> dict[str, Any]:
        rows = []
        for row in self.reader.fields:
            offset, text = (0, row.text) if whole else row.take()
            if whole or text or not offset:
                rows.append(
                    {
                        "path": list(row.path),
                        "form": row.form.value,
                        "offset": offset,
                        "text": text,
                        "lines": row.lines,
                        "done": row.done,
                    }
                )
        return {
            "call_id": self.call_id,
            "block_id": f"live_{self.call_id}_call",
            "turn_id": self.turn_id,
            "agent_id": self.agent_id,
            "tool": self.tool,
            "title": self.title,
            "state": self.state.value,
            "started_at": self.started_at,
            "elapsed_ms": int((time.monotonic() - self.began) * 1000),
            "fields": rows,
            **({"reason": reason} if reason else {}),
        }


class LiveToolInputs:
    """The calls being written in every conversation of the server, in memory only."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, dict[str, _Draft]] = {}

    def add(self, session: str, draft: _Draft) -> None:
        """Keep ``draft`` until its call starts or its step ends."""

        with self._lock:
            self._rows.setdefault(session, {})[draft.call_id] = draft

    def started(self, session: str, call_id: str) -> None:
        """The call runs: from here on it has its own row."""

        with self._lock:
            rows = self._rows.get(session, {})
            rows.pop(call_id, None)
            if not rows:
                self._rows.pop(session, None)

    def find(self, session: str, scope: str, provider_id: str) -> _Draft | None:
        """The draft of the model's call ``provider_id``."""

        with self._lock:
            rows = self._rows.get(session, {}).values()
            return next(
                (r for r in rows if r.scope == scope and r.provider_id == provider_id), None
            )

    def take_scope(self, session: str, scope: str) -> list[_Draft]:
        """The drafts of an agent whose step ended, which are kept no longer."""

        with self._lock:
            rows = [r for r in self._rows.get(session, {}).values() if r.scope == scope]
            for row in rows:
                self.started(session, row.call_id)
            return rows

    def shown(self, session: str) -> list[dict[str, Any]]:
        """All that a client which connects now has missed."""

        with self._lock:
            rows = self._rows.get(session, {}).values()
            return [draft.payload(whole=True) for draft in rows if draft.shown]


def _live(app: Any) -> LiveToolInputs:
    return app.state.live_tool_inputs


def _scope() -> str:
    return context.run_keyed_scope(context.active_react_scope() or "")


class ToolInputWriter:
    """Shows the calls of one model request while they are written.

    Fed on the loop of the models, chunk by chunk; :meth:`flush` is called on a beat.
    """

    def __init__(self) -> None:
        from clio_agent.runtime.lm_activity import shows_tool_inputs  # noqa: PLC0415

        app, self._session = context.active_app(), context.active_session_id() or ""
        self._live = _live(app) if app is not None and self._session else None
        if not shows_tool_inputs():
            self._live = None
        self._drafts: dict[int, _Draft] = {}
        # What a request that failed before this one had written, which is asked for again.
        _end(self._live, self._session, _scope(), InputState.dropped)

    def feed(self, chunk: Any) -> bool:
        """Read what ``chunk`` adds to the calls of the reply; ``True`` when the first begins."""

        if self._live is None:
            return False
        none_yet = not self._drafts
        for position, call in enumerate(_get(chunk_delta(chunk), "tool_calls") or ()):
            index = _get(call, "index")
            index = index if isinstance(index, int) else position
            draft = self._drafts.get(index)
            if draft is None:
                agent = context.active_react_scope() or ""
                draft = _Draft(context.active_turn_id() or "", agent, _scope())
                self._drafts[index] = draft
            function = _get(call, "function")
            draft.provider_id = str(_get(call, "id") or "") or draft.provider_id
            if (name := str(_get(function, "name") or "")) and not draft.tool:
                draft.tool, draft.title = name, _title(name)
            draft.write(str(_get(function, "arguments") or ""))
        return none_yet and bool(self._drafts)

    def flush(self) -> None:
        """Publish what came since the last time."""

        for draft in self._drafts.values():
            if not draft.dirty or not _has_row(draft.tool):
                continue
            if not draft.shown:
                if draft.reader.complete:
                    continue  # it came whole: there was nothing to watch
                assert self._live is not None
                draft.shown = True
                self._live.add(self._session, draft)
            draft.dirty = False
            _publish(draft.payload())

    def settle(self, calls: Iterable[Any]) -> None:
        """The reply is finished and has these ``calls``, in the order they were written."""

        for draft, call in zip(self._drafts.values(), calls, strict=False):
            if draft.shown and draft.tool == call.name:
                draft.provider_id = str(call.id or "")  # the engine made one if there was none
                draft.state = InputState.written
                draft.dirty = True
        self.flush()


def _title(name: str) -> str:
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declared_tool_title,
    )

    return declared_tool_title(name)


def _has_row(name: str) -> bool:
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declared_tool_representation,
    )

    return bool(name) and name != "submit" and declared_tool_representation(name) != "handoff"


def _publish(payload: dict[str, Any]) -> None:
    from clio_agent.runtime.lm_activity import note_tool_input  # noqa: PLC0415

    note_tool_input(payload)


def _end(
    live: LiveToolInputs | None, session: str, scope: str, state: InputState, reason: str = ""
) -> None:
    for draft in live.take_scope(session, scope) if live is not None else ():
        draft.state = state
        _publish(draft.payload(reason=reason))


def end_step(error: BaseException | None) -> None:
    """The agent's step is over: a call it wrote that did not start will not run."""

    from clio_agent.gact.runtime.globals import _TurnCancelled  # noqa: PLC0415
    from clio_agent.lm.policy import LMOutputTruncatedError  # noqa: PLC0415

    app, session = context.active_app(), context.active_session_id() or ""
    if app is None or not session:
        return
    if error is None:
        state, reason = InputState.dropped, ""
    elif isinstance(error, _TurnCancelled):
        state, reason = InputState.stopped, StopReason.cancelled
    elif isinstance(error, LMOutputTruncatedError):
        state, reason = InputState.stopped, StopReason.output_limit
    else:
        state, reason = InputState.stopped, StopReason.failed
    _end(_live(app), session, _scope(), state, reason)


def reserved_call_id(provider_id: str) -> str:
    """The id the model's call ``provider_id`` was shown under, or ``""``."""

    app, session = context.active_app(), context.active_session_id() or ""
    draft = _live(app).find(session, _scope(), provider_id) if app is not None else None
    return draft.call_id if draft is not None else ""


def republish(app: Any, session: str) -> None:
    """Send the calls being written, whole, once a client's stream is connected."""

    from clio_agent.gact.events import Event  # noqa: PLC0415

    ids = getattr(app.state, "live_assistant_message_ids", None) or {}
    for payload in _live(app).shown(session):
        payload["message_id"] = str(ids.get(session) or "")
        if payload["message_id"]:
            app.state.bus.publish(
                Event(type=EVENT, session_id=session, payload=payload, transient=True)
            )


# --------------------------------------------------------------------------- #
# arguments that are no JSON object
# --------------------------------------------------------------------------- #


def unreadable(arguments: Mapping[str, Any], tool: Any) -> str:
    """Why the engine could not read a call's arguments; ``""`` when it could.

    The engine gives such a call its raw text as the one argument ``partial_json``.
    """

    raw = arguments.get(_UNREAD)
    if len(arguments) != 1 or not isinstance(raw, str) or _UNREAD in (tool.args or {}):
        return ""
    try:
        json.loads(raw)
    except ValueError as exc:
        return str(exc)
    return "it is not one JSON object"


def refuse_unreadable(name: str, raw: str, problem: str) -> str:
    """Record the call as one that failed; what the model is told of it.

    Called with the call's identity in place. The row shows what could be read of the
    arguments; the raw text is in the step the model wrote.
    """

    from clio_agent.tools.execution import notify_global_tool_observer  # noqa: PLC0415

    reader = ArgumentReader()
    reader.feed(raw)
    read = reader.values()
    reason = f"The arguments are not valid JSON ({problem}), so the call did not run."
    notify_global_tool_observer(name, read, "started")
    notify_global_tool_observer(name, read, "completed", reason)
    return f"{name}: {reason} Send the whole call again with its arguments as one JSON object."


__all__ = [
    "EVENT",
    "INTERVAL_S",
    "InputState",
    "LiveToolInputs",
    "StopReason",
    "ToolInputWriter",
    "end_step",
    "refuse_unreadable",
    "republish",
    "reserved_call_id",
    "unreadable",
]
