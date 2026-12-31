"""SSE event stream for ``GET /v1/sessions/{sid}/events`` (SPEC §7).

Provides the typed event union for the major wire event types plus
:class:`EventStream`, a synchronous iterator that:

* parses the SSE framing (``event:`` / ``id:`` / ``data:``),
* tracks the last *real* event id (ids ``>= 1``; the ``id: 0``
  preamble is connection meta and never advances the cursor — §7.1),
* resumes with the standard ``Last-Event-ID`` header, and
* reconnects gracefully on transport drops — only when the caller
  opted in (``reconnect_attempts > 0``), each attempt logged, never
  silent, never unbounded.

Unknown event types are yielded as the base :class:`StreamEvent`
(never dropped, never a parse failure — SPEC §2 forward compat).

Example:
    >>> with client.sessions.events(sid) as stream:
    ...     for event in stream:
    ...         if isinstance(event, MessagePartDelta):
    ...             print(event.text_append, end="")
    ...         elif isinstance(event, MessageCompleted):
    ...             break
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import Field

from clio_agent.client.errors import ClioConnectionError, error_from_response
from clio_agent.client.types import (
    ErrorInfo,
    Message,
    PermissionRequest,
    UserQuestion,
    _WireModel,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")

#: The preamble (server.connected / session.snapshot) is pinned to id 0
#: and re-sent on every (re)connect — SPEC §7.1.
PREAMBLE_EVENT_ID = 0


class StreamEvent(_WireModel):
    """Base wire event (SPEC §7.2 envelope + the SSE ``id:`` line).

    ``payload`` holds the raw event payload; typed subclasses expose
    the load-bearing fields as properties on top of it.
    """

    id: int = 0
    type: str = ""
    occurred_at: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    replay: bool = False


class ServerConnected(StreamEvent):
    """``server.connected`` — preamble, id 0."""

    @property
    def server_version(self) -> str:
        return str(self.payload.get("server_version", ""))


class ServerHeartbeat(StreamEvent):
    """``server.heartbeat`` — transient liveness ping (never replayed)."""


class SessionSnapshot(StreamEvent):
    """``session.snapshot`` — authoritative status right after connect."""

    @property
    def status(self) -> str:
        return str(self.payload.get("status", ""))


class SessionStatusChanged(StreamEvent):
    """``session.status_changed``."""

    @property
    def status(self) -> str:
        return str(self.payload.get("status", ""))

    @property
    def prev_status(self) -> str:
        return str(self.payload.get("prev_status", ""))


class SessionUpdated(StreamEvent):
    """``session.updated`` — payload IS the full Session object."""


class MessageCreated(StreamEvent):
    """``message.created`` — payload IS the flat wire Message."""

    @property
    def message(self) -> Message:
        return Message.model_validate(self.payload)


class MessagePartAdded(StreamEvent):
    """``message.part.added``."""

    @property
    def message_id(self) -> str:
        return str(self.payload.get("message_id", ""))

    @property
    def part(self) -> dict[str, Any]:
        part = self.payload.get("part")
        return part if isinstance(part, dict) else {}


class MessagePartUpdated(MessagePartAdded):
    """``message.part.updated`` — a part already on the message, replaced whole."""


class MessagePartDelta(StreamEvent):
    """``message.part.delta`` — text/thinking both use ``text_append``."""

    @property
    def part_id(self) -> str:
        return str(self.payload.get("part_id", ""))

    @property
    def text_append(self) -> str:
        delta = self.payload.get("delta")
        if isinstance(delta, dict):
            return str(delta.get("text_append", ""))
        return ""


class MessagePartCompleted(StreamEvent):
    """``message.part.completed`` — ``final_text`` is authoritative:
    replace buffered deltas with it."""

    @property
    def part_id(self) -> str:
        return str(self.payload.get("part_id", ""))

    @property
    def final_text(self) -> str:
        return str(self.payload.get("final_text", ""))


class ToolInputDelta(StreamEvent):
    """``tool.input.delta`` — what the model wrote of a call's arguments, before the call runs.

    Display-only: the call runs on the finished arguments and then has the same
    :attr:`call_id`. Each of :attr:`fields` is one argument, or one member of it, with
    ``path``, ``form`` (``text`` or ``json``), the new ``text`` and its ``offset`` in the
    argument, ``lines`` so far and ``done``.
    """

    @property
    def call_id(self) -> str:
        return str(self.payload.get("call_id", ""))

    @property
    def tool(self) -> str:
        return str(self.payload.get("tool", ""))

    @property
    def state(self) -> str:
        return str(self.payload.get("state", ""))

    @property
    def fields(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.payload.get("fields") or ()]


class MessageCanvas(StreamEvent):
    """``message.canvas`` — one diffusion step's WHOLE answer text (replace, never append).

    Display-only: overwrite the message's live canvas with :attr:`text`; the stream's
    final text arrives afterwards as an ordinary part and replaces the canvas.
    """

    @property
    def message_id(self) -> str:
        return str(self.payload.get("message_id", ""))

    @property
    def step(self) -> int:
        return int(self.payload.get("step") or 0)

    @property
    def shape(self) -> str:
        """``snapshot`` (one diffusion step) or ``append`` (the accumulated answer)."""
        return str(self.payload.get("shape") or "snapshot")

    @property
    def text(self) -> str:
        return str(self.payload.get("text", ""))


class MessageCompleted(StreamEvent):
    """``message.completed`` — one execution segment settled, identified by its turn ID."""

    @property
    def message_id(self) -> str:
        return str(self.payload.get("message_id", ""))

    @property
    def stop_reason(self) -> str:
        return str(self.payload.get("stop_reason", ""))

    @property
    def error_info(self) -> ErrorInfo | None:
        raw = self.payload.get("error_info")
        return ErrorInfo.model_validate(raw) if isinstance(raw, dict) else None


class MessageDeleted(StreamEvent):
    """``message.deleted``."""

    @property
    def message_id(self) -> str:
        return str(self.payload.get("message_id", ""))


class ToolCallStarted(StreamEvent):
    """``tool.call.started`` (payload key is ``tool``, not ``tool_name``)."""

    @property
    def tool(self) -> str:
        return str(self.payload.get("tool", ""))

    @property
    def call_id(self) -> str:
        return str(self.payload.get("call_id", ""))


class ToolCallCompleted(StreamEvent):
    """``tool.call.completed`` (payload key is ``ok``, not ``is_error``)."""

    @property
    def tool(self) -> str:
        return str(self.payload.get("tool", ""))

    @property
    def call_id(self) -> str:
        return str(self.payload.get("call_id", ""))

    @property
    def ok(self) -> bool:
        return bool(self.payload.get("ok", False))


class ToolCallProgress(StreamEvent):
    """``tool.call.progress`` — a running call reported progress or wrote output."""

    @property
    def tool(self) -> str:
        return str(self.payload.get("tool", ""))

    @property
    def call_id(self) -> str:
        return str(self.payload.get("call_id", ""))

    @property
    def progress(self) -> float | None:
        """How far the call is, out of :attr:`total` when it knows one."""
        value = self.payload.get("progress")
        return float(value) if isinstance(value, int | float) else None

    @property
    def total(self) -> float | None:
        value = self.payload.get("total")
        return float(value) if isinstance(value, int | float) else None

    @property
    def message(self) -> str:
        """What the tool says it is doing (empty for plain output)."""
        return str(self.payload.get("progress_message", ""))

    @property
    def output_append(self) -> str:
        """The output this event adds, for a call that streams its output."""
        delta = self.payload.get("presentation_delta")
        return str(delta.get("text", "")) if isinstance(delta, dict) else ""


class TaskUpdated(StreamEvent):
    """``task.updated`` — a hint that a task changed; it names the task, not its state.

    During a run, :class:`~clio_agent.client.run.TaskStarted` and
    :class:`~clio_agent.client.run.TaskSettled` carry the state of the run's subagents.
    """

    @property
    def handle(self) -> str:
        return str(self.payload.get("handle", ""))

    @property
    def kind(self) -> str:
        return str(self.payload.get("kind", ""))

    @property
    def owner_session_id(self) -> str:
        return str(self.payload.get("owner_session_id", ""))


class FileDiffApplied(StreamEvent):
    """``file.diff.applied`` — the agent changed a file."""

    @property
    def change(self) -> dict[str, Any]:
        """The change as ``GET /v1/sessions/{sid}/diffs`` lists it."""
        row = self.payload.get("diff")
        return row if isinstance(row, dict) else {}

    @property
    def path(self) -> str:
        return str(self.change.get("path", ""))

    @property
    def diff(self) -> str:
        return str(self.change.get("unified_diff", ""))


class FileDiffReverted(FileDiffApplied):
    """``file.diff.reverted`` — a change was undone; ``deleted`` when that removed the file."""

    @property
    def deleted(self) -> bool:
        return bool(self.payload.get("deleted", False))


class UserQuestionUpdated(StreamEvent):
    """``user_question.updated``, and the base of the question events."""

    @property
    def question(self) -> UserQuestion:
        return UserQuestion.model_validate(self.payload)


class UserQuestionCreated(UserQuestionUpdated):
    """``user_question.created`` — the agent asked a question."""


class UserQuestionAnswered(UserQuestionUpdated):
    """``user_question.answered``."""


class UserQuestionCancelled(UserQuestionUpdated):
    """``user_question.cancelled``."""


class UserQuestionExpired(UserQuestionUpdated):
    """``user_question.expired`` — nobody answered in time."""


class McpServerError(StreamEvent):
    """``mcp.server.error`` — a tool server failed. Sent to every session's stream."""

    @property
    def server_id(self) -> str:
        return str(self.payload.get("server_id", ""))

    @property
    def name(self) -> str:
        return str(self.payload.get("name", ""))

    @property
    def error(self) -> str:
        return str(self.payload.get("error", ""))


class McpServerReconnected(StreamEvent):
    """``mcp.server.reconnected`` — a tool server answers again."""

    @property
    def server_id(self) -> str:
        return str(self.payload.get("server_id", ""))

    @property
    def name(self) -> str:
        return str(self.payload.get("name", ""))

    @property
    def tools(self) -> list[str]:
        return [str(name) for name in self.payload.get("tools") or []]


class LMProviderFailed(StreamEvent):
    """``lm.provider.failed`` — the server could not switch to a model provider."""

    @property
    def provider_id(self) -> str:
        return str(self.payload.get("provider_id", ""))

    @property
    def model(self) -> str:
        return str(self.payload.get("model", ""))

    @property
    def error(self) -> str:
        """The typed reason."""
        return str(self.payload.get("error", ""))

    @property
    def message(self) -> str:
        return str(self.payload.get("message", ""))


class TurnRetryRequested(StreamEvent):
    """``turn.retry_requested`` — someone asked for a turn to run again."""

    @property
    def attempt_id(self) -> str:
        return str(self.payload.get("id", ""))

    @property
    def source_message_id(self) -> str:
        return str(self.payload.get("source_message_id", ""))

    @property
    def status(self) -> str:
        return str(self.payload.get("status", ""))


class SessionCleared(StreamEvent):
    """``session.cleared`` — the conversation's messages were removed."""

    @property
    def session_id(self) -> str:
        return str(self.payload.get("session_id", ""))


class PermissionRequested(StreamEvent):
    """``permission.requested`` — payload IS the flat permission row."""

    @property
    def permission(self) -> PermissionRequest:
        return PermissionRequest.model_validate(self.payload)


class PermissionResolved(StreamEvent):
    """``permission.resolved`` — may arrive WITHOUT a matching
    ``permission.requested`` (every auto/direct resolution)."""

    @property
    def permission_id(self) -> str:
        return str(self.payload.get("permission_id", ""))

    @property
    def action(self) -> str:
        return str(self.payload.get("action", ""))


_EVENT_TYPES: dict[str, type[StreamEvent]] = {
    "server.connected": ServerConnected,
    "server.heartbeat": ServerHeartbeat,
    "session.snapshot": SessionSnapshot,
    "session.status_changed": SessionStatusChanged,
    "session.updated": SessionUpdated,
    "message.created": MessageCreated,
    "message.part.added": MessagePartAdded,
    "message.part.updated": MessagePartUpdated,
    "message.part.delta": MessagePartDelta,
    "message.part.completed": MessagePartCompleted,
    "message.canvas": MessageCanvas,
    "message.completed": MessageCompleted,
    "message.deleted": MessageDeleted,
    "tool.input.delta": ToolInputDelta,
    "tool.call.started": ToolCallStarted,
    "tool.call.completed": ToolCallCompleted,
    "permission.requested": PermissionRequested,
    "permission.resolved": PermissionResolved,
    "tool.call.progress": ToolCallProgress,
    "task.updated": TaskUpdated,
    "file.diff.applied": FileDiffApplied,
    "file.diff.reverted": FileDiffReverted,
    "user_question.created": UserQuestionCreated,
    "user_question.updated": UserQuestionUpdated,
    "user_question.answered": UserQuestionAnswered,
    "user_question.cancelled": UserQuestionCancelled,
    "user_question.expired": UserQuestionExpired,
    "mcp.server.error": McpServerError,
    "mcp.server.reconnected": McpServerReconnected,
    "lm.provider.failed": LMProviderFailed,
    "turn.retry_requested": TurnRetryRequested,
    "session.cleared": SessionCleared,
}


def parse_event(event_id: int, data: dict[str, Any]) -> StreamEvent:
    """Build the typed event for one decoded ``data:`` payload.

    Unknown ``type`` values return the base :class:`StreamEvent`
    with everything preserved (SPEC §2).
    """

    event_type = str(data.get("type", ""))
    cls = _EVENT_TYPES.get(event_type, StreamEvent)
    raw_payload = data.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    return cls(
        id=event_id,
        type=event_type,
        occurred_at=str(data.get("occurred_at", "")),
        payload=payload,
        replay=bool(data.get("replay", False)),
    )


class EventStream:
    """Iterator over one session's SSE feed with resume + reconnect.

    Use as a context manager (or call :meth:`close`) so the underlying
    HTTP stream is released when you stop consuming.
    """

    def __init__(
        self,
        client: ClioClient,
        session_id: str,
        *,
        last_event_id: int | None = None,
        reconnect_attempts: int = 0,
        reconnect_wait_s: float = 1.0,
    ) -> None:
        self._client = client
        self._session_id = session_id
        self._reconnect_attempts = reconnect_attempts
        self._reconnect_wait_s = reconnect_wait_s
        #: Highest real (>=1) event id seen; sent as ``Last-Event-ID``.
        self.last_event_id = int(last_event_id or 0)
        self._response_cm: Any = None
        self._closed = False

    # -- lifecycle ---------------------------------------------------- #

    def __enter__(self) -> EventStream:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Stop consuming and release the underlying HTTP stream."""

        self._closed = True
        if self._response_cm is not None:
            self._response_cm.__exit__(None, None, None)
            self._response_cm = None

    # -- iteration ---------------------------------------------------- #

    def __iter__(self) -> Iterator[StreamEvent]:
        attempts_left = self._reconnect_attempts
        while True:
            try:
                yield from self._consume_once()
                # Server closed the stream cleanly. SPEC §7.1 says it
                # streams forever, so a close is a drop in practice.
                drop: Exception | None = None
            except (httpx.TransportError, httpx.StreamError) as exc:
                drop = exc
            finally:
                if self._response_cm is not None:
                    self._response_cm.__exit__(None, None, None)
                    self._response_cm = None
            if self._closed:
                return
            if attempts_left <= 0:
                raise ClioConnectionError(
                    f"event stream for {self._session_id} dropped "
                    f"(last_event_id={self.last_event_id})"
                ) from drop
            attempts_left -= 1
            logger.warning(
                "SSE stream for %s dropped (%s); reconnecting with "
                "Last-Event-ID=%d (%d attempt(s) left)",
                self._session_id,
                drop or "server closed stream",
                self.last_event_id,
                attempts_left,
            )
            if self._reconnect_wait_s > 0:
                time.sleep(self._reconnect_wait_s)

    def _consume_once(self) -> Iterator[StreamEvent]:
        """Open one HTTP stream and yield its events until it ends."""

        headers = {"Accept": "text/event-stream"}
        if self.last_event_id > 0:
            headers["Last-Event-ID"] = str(self.last_event_id)
        cm = self._client._stream(
            "GET",
            f"/v1/sessions/{self._session_id}/events",
            headers=headers,
        )
        response = cm.__enter__()
        self._response_cm = cm
        if response.status_code >= 400:
            response.read()
            raise error_from_response(response)

        event_id = 0
        data_lines: list[str] = []
        for line in response.iter_lines():
            if line == "":
                # Frame boundary — dispatch what we buffered.
                if data_lines:
                    event = self._decode("\n".join(data_lines), event_id)
                    data_lines = []
                    if event is not None:
                        if event.id > PREAMBLE_EVENT_ID:
                            self.last_event_id = max(self.last_event_id, event.id)
                        yield event
                event_id = 0
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line.startswith("id:"):
                try:
                    event_id = int(line[3:].strip())
                except ValueError:
                    event_id = 0
            # `event:` lines are redundant with data.type (SPEC §7.2)
            # and comment lines (`:`) are keep-alive noise — skipped.

    def _decode(self, raw: str, event_id: int) -> StreamEvent | None:
        try:
            data = json.loads(raw)
        except ValueError:
            logger.warning(
                "SSE frame id=%d for %s carried undecodable data (%d bytes) — skipped",
                event_id,
                self._session_id,
                len(raw),
            )
            return None
        if not isinstance(data, dict):
            return None
        return parse_event(event_id, data)
