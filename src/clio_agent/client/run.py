"""The run engine: follows one run on its session's event feed and builds its result.

A run is one message to a session, followed on the session's event feed until the
turn that answers it completes. The feed is opened first and the message posted once
its preamble arrives, so no event of the run is missed. While it runs:

* child tasks (a flow's researchers, an agent's subagents) surface as
  :class:`TaskStarted` / :class:`TaskSettled` events, read from the server's task
  view on each ``task.updated`` hint;
* each plugin trusted for the run, each tool input request approved with the
  tool's defaults, and each offer refused because nobody was there to answer (all
  recorded on the session by the server), is printed once to stderr.

The result (:mod:`clio_agent.client.results`) reads the server's own records: the final
message, the session's usage (``GET /v1/sessions/{sid}/usage``) and, for a run that
reached ``max_turns`` or ``max_budget_usd``, the limit it reached. A run that fails
returns ``Status.failed`` with the server's typed error; it does not raise. One that is
stopped (:mod:`clio_agent.client.control`) returns ``Status.cancelled``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from clio_agent.client.control import Flight, RunStream
from clio_agent.client.errors import RunInFlight
from clio_agent.client.events import MessageCompleted, SessionSnapshot, StreamEvent
from clio_agent.client.names import Status
from clio_agent.client.results import (
    AGENT_KINDS,
    Artifact,
    RunRecords,
    RunResult,
    Usage,
    final_answer,
    moment,
)
from clio_agent.client.types import ErrorInfo

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

#: Task statuses after which a child task does not change again.
TERMINAL_TASK_STATUSES = frozenset({"completed", "failed", "cancelled", "expired", "rejected"})
_CANCELLED = frozenset({"cancelled", "turn_cancelled"})
#: Session statuses under which a turn is running, or waits to go on.
BUSY_STATUSES = frozenset({"running", "stopping", "waiting_user", "waiting_permission"})


class TaskStarted(StreamEvent):
    """A child task of the run started (derived from ``task.updated``)."""

    @property
    def handle(self) -> str:
        return str(self.payload.get("handle", ""))

    @property
    def label(self) -> str:
        return str(self.payload.get("label", ""))

    @property
    def child_session_id(self) -> str:
        return str(self.payload.get("child_session_id", ""))


class TaskSettled(TaskStarted):
    """A child task of the run settled; ``status`` is its terminal status."""

    @property
    def status(self) -> str:
        return str(self.payload.get("status", ""))


class RunEngine:
    """Follows one session's runs; reused by a multi-turn session handle."""

    def __init__(
        self,
        client: ClioClient,
        session_id: str,
        workspace_root: str = "",
        *,
        announces: bool | None = None,
    ) -> None:
        self.client = client
        self.session_id = session_id
        self.workspace_root = workspace_root
        #: Whether trusts, approvals and refusals are printed as they happen.
        self.announces = client.options.banner if announces is None else announces
        self.announced: set[str] = set()
        self.approvals_seen = 0
        self.refusals_seen = 0
        self.answers_seen = 0
        self._tasks: dict[str, str] = {}
        #: The session's latest run.
        self.flight: Flight | None = None
        #: Called with each run as it begins (:mod:`clio_agent.client.attended` watches it).
        self.on_flight: Callable[[Flight], None] | None = None
        #: Given a run and the turns that completed: the turns still to come for answers the
        #: script gave to questions the agent did not wait for.
        self.turns_due: Callable[[Flight, set[str]], set[str]] | None = None
        self._records: RunRecords | None = None

    # -- the run ------------------------------------------------------------- #

    def stream(
        self, prepare: Callable[[], Callable[[], str]], timeout: float | None = None
    ) -> RunStream:
        """A run whose message ``prepare()`` makes ready (uploading its files) and whose
        ``prepare()()`` sends, returning the message's id. Nothing happens until it is
        iterated."""

        flight = Flight(self.client, self.session_id, timeout)
        return RunStream(flight, self._follow(flight, prepare))

    def claim(self, flight: Flight) -> None:
        """Make ``flight`` the session's run; a session has one at a time."""

        current = self.flight
        if current is not None and current is not flight and not current.over.is_set():
            raise RunInFlight(
                f"Session {self.session_id} is still running its last message. Use steer() to "
                "add to it, wait for its result, or cancel() it first."
            )
        self.flight = flight
        if current is not flight and self.on_flight is not None:
            self.on_flight(flight)

    def _follow(self, flight: Flight, prepare: Callable[[], Callable[[], str]]) -> Iterator[Any]:
        """Send the message and yield the run's events, then its :class:`RunResult`."""

        self.claim(flight)
        started = time.monotonic()
        completed: MessageCompleted | None = None
        ended = False
        try:
            flight.begin()
            send = prepare()
            if not flight.stopping:
                for event in self._events(flight, send):
                    if isinstance(event, _End):
                        completed = event.completed
                    else:
                        yield event
            result = self.result(completed, flight, time.monotonic() - started)
            ended = True
        except KeyboardInterrupt:
            flight.cancel(reason="interrupt")
            raise
        except Exception:
            ended = not flight.message_id  # nothing was started, so nothing is left running
            raise
        finally:
            flight.leave(settled=ended)
        yield result

    def _events(self, flight: Flight, send: Callable[[], str]) -> Iterator[Any]:
        """The run's events from the session's feed, then how it ended (:class:`_End`)."""

        targets: set[str] = set()
        done: set[str] = set()
        redriven = False
        opened = None
        with self.client.sessions.events(self.session_id, reconnect_attempts=5) as feed:
            for event in feed:
                if not flight.message_id:
                    opened = opened or moment(event.occurred_at)
                    if isinstance(event, SessionSnapshot):
                        if flight.stopping:
                            return
                        self._begin_records(event.occurred_at)
                        flight.submit(send)
                        targets = {flight.message_id}
                    continue
                if event.replay and _before(event.occurred_at, opened):
                    continue  # an earlier run's event, replayed when the feed opened
                yield event
                if event.type == "task.updated":
                    yield from self._task_events(event)
                elif event.type == "session.updated":
                    self._announce(event.payload.get("metadata") or {})
                elif isinstance(event, MessageCompleted):
                    identity = str(event.payload.get("turn_id") or "")
                    done.add(identity)
                    if identity not in targets and not redriven:
                        targets |= self._recipient_turn(flight.message_id)
                    if identity in targets or redriven:
                        # A Stop hook blocked the end and queued one more turn on
                        # this session: the run ends when a turn completes unblocked.
                        redriven = bool(event.payload.get("stop_hook_redrive"))
                        if redriven:
                            flight.redriven_messages.append(event.message_id)
                            continue
                        waiting = self.turns_due(flight, done) if self.turns_due else set()
                        waiting = waiting or self._end_turn(flight, done)
                        if not waiting:
                            yield _End(event)
                            return
                        flight.redriven_messages.clear()
                        targets |= waiting
                if flight.overdue:
                    return  # the server did not settle the stopped turn in time

    def _end_turn(self, flight: Flight, done: set[str]) -> set[str]:
        """The turns still to come for steering messages this one ended without reading.

        Empty when there are none, and the run is then over: no steering message can
        join it any more.
        """

        with flight.steering:
            waiting: set[str] = set()
            if not flight.stopping:
                for steer in flight.steers:
                    turns = self._recipient_turn(steer) or {steer}
                    if not turns & done:
                        waiting |= turns
            if not waiting:
                flight.over.set()
            return waiting

    def _begin_records(self, at: str) -> None:
        """This run's records begin at ``at``, and the previous run's end there."""

        if self._records is not None:
            self._records.until = at
        self._records = RunRecords(self.client, self.session_id, self.workspace_root, since=at)

    # -- pieces -------------------------------------------------------------- #

    def _recipient_turn(self, message_id: str) -> set[str]:
        """The turn a message was delivered into, when it is not its own id."""

        submitted = self.client.messages.get(self.session_id, message_id)
        receipt = (submitted.metadata or {}).get("recipient_input") or {}
        turn = str(receipt.get("turn_id") or "") if isinstance(receipt, dict) else ""
        return {turn} if turn else set()

    def _task_events(self, hint: StreamEvent) -> Iterator[StreamEvent]:
        handle = str(hint.payload.get("handle") or "")
        if str(hint.payload.get("kind") or "") not in AGENT_KINDS or not handle:
            return
        if hint.payload.get("owner_session_id") == self.session_id:
            return  # Don't block the stream fetching the run's own assignment.
        view = self.client._request("GET", f"/v1/agent-tasks/{handle}").json()
        if view.get("child_session_id") == self.session_id:
            return  # the run's own assignment, not a child
        status = str(view.get("status") or "")
        previous = self._tasks.get(handle)
        self._tasks[handle] = status
        payload = {
            "handle": handle,
            "status": status,
            "label": view.get("run_label") or view.get("label") or "",
            "child_session_id": view.get("child_session_id") or "",
            "error_reason": view.get("error_reason"),
        }
        if previous is None:
            yield TaskStarted(id=hint.id, type="task.started", payload=payload)
        if status in TERMINAL_TASK_STATUSES and previous not in TERMINAL_TASK_STATUSES:
            yield TaskSettled(id=hint.id, type="task.settled", payload=payload)

    def _announce(
        self, metadata: dict[str, Any]
    ) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
        """Print the run's new trusts, approvals and refusals; return all of them."""

        from clio_agent.client.connection import (  # noqa: PLC0415
            print_approved,
            print_refused,
            print_unattended,
        )

        approved = [dict(row) for row in metadata.get("unattended_approved") or []]
        for row in approved[self.approvals_seen :]:
            if self.announces:
                print_approved(str(row.get("question") or ""), row.get("answer") or {})
        self.approvals_seen = max(self.approvals_seen, len(approved))
        refused = [dict(row) for row in metadata.get("unattended_refused") or []]
        for row in refused[self.refusals_seen :]:
            if self.announces:
                print_refused(str(row.get("what") or ""), str(row.get("why") or ""))
        self.refusals_seen = max(self.refusals_seen, len(refused))
        for row in _answers(metadata)[self.answers_seen :]:
            if self.announces and row.get("about") != "plugin":  # print_trusted has those
                print_unattended(row)
        self.answers_seen = max(self.answers_seen, len(_answers(metadata)))
        return self._announce_trusted(metadata), approved, refused

    def _announce_trusted(self, metadata: dict[str, Any]) -> list[str]:
        from clio_agent.client.connection import print_trusted  # noqa: PLC0415

        rows = list(metadata.get("unattended_trusted") or [])
        for row in rows:
            name = str(row.get("plugin"))
            if name not in self.announced and self.announces:
                print_trusted(name, list(row.get("settings") or []))
            self.announced.add(name)
        return [str(row.get("plugin")) for row in rows]

    def result(
        self,
        completed: MessageCompleted | None,
        flight: Flight | None = None,
        duration_s: float = 0.0,
    ) -> RunResult:
        """The result from the server's records once the run is over (or its feed ended)."""

        flight = flight or Flight(self.client, self.session_id)
        session = self.client.sessions.get(self.session_id)
        trusted, approved, refused = self._announce(session.metadata)
        error: ErrorInfo | None = None
        status = Status.completed
        text = said = trace_id = ""
        submitted: dict[str, Any] | None = None
        message = None
        if completed is not None:
            message = self.client.messages.get(self.session_id, completed.message_id)
            text, said = final_answer(message), message.text()
            submitted = message.metadata.get("output")
            if peer := message.metadata.get("external_agent"):
                if isinstance(peer, dict) and "report" in peer:
                    submitted = {"value": peer["report"], "corrections": 0}
                if message.stop_reason in (Status.input_required, Status.auth_required):
                    status = Status(message.stop_reason)
            trace_id = str(message.metadata.get("otel_trace_id") or "")
            error = message.error_info or completed.error_info
        elif not flight.stopping:
            error = ErrorInfo(
                error="stream_ended",
                message="The event stream ended before the run's turn completed.",
            )
        reached = (session.metadata or {}).get("run_limit_reached")
        if isinstance(reached, dict) and reached.get("limit") == "timeout_s":
            # The script's clock and the server's are one limit, whichever ran out first.
            flight.stop_reason = "timeout"
            flight.timeout = flight.timeout or float(reached["value"])
            error = _stop_error(flight, error, confirmed=completed is not None)
        elif isinstance(reached, dict) and reached.get("limit"):
            error = ErrorInfo(
                error="run_limit_reached",
                message=f"The run reached its {reached['limit']} limit ({reached.get('value')}).",
                details=dict(reached),
            )
        elif flight.stopping and (completed is None or error is not None):
            error = _stop_error(flight, error, confirmed=completed is not None)
        if error is not None:
            status = Status.cancelled if error.code in _CANCELLED else Status.failed
        elif message is not None and message.stop_reason == "end_turn" and not text:
            # A Stop hook can elicit the same answer twice. Only the first copy is
            # kept. Follow explicit drops in this chain, never a previous request.
            for message_id in reversed(flight.redriven_messages):
                if message.metadata.get("restated_answer_dropped") is not True:
                    break
                message = self.client.messages.get(self.session_id, message_id)
                if message.error_info is not None or message.stop_reason != "end_turn":
                    break
                if text := final_answer(message):
                    break
        return RunResult(
            status=status,
            text=text,
            session_id=self.session_id,
            error=error,
            trusted=trusted,
            approved=approved,
            refused=refused,
            unattended_answers=_answers(session.metadata),
            usage=Usage(self.client.sessions.usage(self.session_id)),
            message_id=completed.message_id if completed is not None else "",
            transcript_text=said,
            duration_s=duration_s,
            trace_id=trace_id,
            _records=self._records if flight.message_id else None,
            _submitted=submitted,
        )


class _End:
    """How a run's events ended: with the completion of its last turn."""

    def __init__(self, completed: MessageCompleted) -> None:
        self.completed = completed


def _before(stamp: str, opened: Any) -> bool:
    at = moment(stamp)
    return at is not None and opened is not None and at < opened


def _answers(metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The questions of trust of a run that nobody was there for."""

    return [dict(row) for row in (metadata or {}).get("unattended_answers") or []]


def _stop_error(flight: Flight, turn_error: ErrorInfo | None, *, confirmed: bool) -> ErrorInfo:
    """Why a stopped run is ``cancelled``, keeping what its turn itself reported."""

    message = "The run was cancelled by the script."
    details: dict[str, Any] = {"reason": flight.stop_reason}
    if flight.stop_reason == "timeout":
        message = f"The run was cancelled: its timeout of {flight.timeout:g} s ran out."
        details["timeout_s"] = flight.timeout
    if flight.overdue and not confirmed:
        details["settlement"] = "unconfirmed"
        message += " The server has not confirmed that it stopped."
        if flight.stop_error:
            details["cancel_error"] = flight.stop_error
            message += f" ({flight.stop_error})"
    if turn_error is not None:
        details["turn_error"] = turn_error.model_dump()
    return ErrorInfo(error="cancelled", message=message, details=details, recoverable=True)


__all__ = [
    "BUSY_STATUSES",
    "Artifact",
    "RunEngine",
    "RunResult",
    "TERMINAL_TASK_STATUSES",
    "TaskSettled",
    "TaskStarted",
]
