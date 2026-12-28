"""A script that answers the agent itself: :class:`Attended` and what serves it.

A run is unattended by default: nobody is asked anything. With ``attended=Attended(...)``
the session is created attended, and an :class:`Attendant` answers what the agent asks by
calling the script's functions. It follows the session's event feed to hear of a request
at once, and reads ``GET /v1/sessions/{root}/interactions`` (subagents included) for what
is really waiting, so a request raised while the feed was reconnecting is not missed.

The server waits for an answer with no deadline, so every request gets one from here: a
function that fails, answers something unusable or takes too long is a refusal with a
typed reason (:data:`RefusalReason`), which the agent reads and ``result.refused`` lists.
"""

from __future__ import annotations

import atexit
import inspect
import json
import logging
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.client.control import Flight
from clio_agent.client.errors import ClioAPIError, ClioSDKError
from clio_agent.client.names import InputKind
from clio_agent.client.results import AGENT_KINDS, RunRecords
from clio_agent.client.run import BUSY_STATUSES, TERMINAL_TASK_STATUSES
from clio_agent.client.types import UserQuestionOption

if TYPE_CHECKING:
    from clio_agent.client.events import EventStream
    from clio_agent.client.results import RunResult
    from clio_agent.client.run_api import RunSession

logger = logging.getLogger("clio_agent.client")

#: Why a request was refused.
RefusalReason = Literal[
    "attended_denied",  # the script's function said no
    "attended_callback_failed",
    "attended_callback_timeout",
    "attended_answer_invalid",
    "attended_answer_rejected",  # the server did not accept the script's answer
    "attended_no_input_callback",
]

#: Events that say a request was raised.
_ASKS = ("permission.requested", "user_question.", "connector.setup.")
#: How often the requests are read when no event says to.
_SWEEP_S = 2.0
#: The same, while the server's reviewer is still deciding a permission.
_REVIEW_S = 0.5
_REVIEWING = "ai_review_reviewer_pending"
#: How long the end of a run waits for the watcher to notice.
_FINISH_S = 15.0
#: How long the server may take to give the agent an answer it did not wait for.
_DELIVERY_S = 30.0


# --------------------------------------------------------------------------- #
# what a script writes
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Allow:
    """Let the agent do what it asked.

    ``for_session=True`` also allows the same for the rest of the session. A folder outside
    the workspace can only be allowed for the workspace, which either answer then does.
    """

    for_session: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.for_session, bool):
            raise TypeError(f"for_session is True or False; got {self.for_session!r}")


@dataclass(frozen=True)
class Deny:
    """Refuse what the agent asked. The agent reads ``reason``."""

    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str):
            raise TypeError(f"reason is the text the agent reads; got {self.reason!r}")


@dataclass(frozen=True)
class AskedQuestion:
    """A question the agent asks. Answer with text, or with one of ``options``."""

    prompt: str
    #: The choices offered, each with a ``label``, ``value`` and ``description``.
    options: tuple[UserQuestionOption, ...] = ()
    #: Whether an answer may be text that is none of ``options``.
    allow_text: bool = True
    #: The session whose agent asks: the run's own, or a subagent's.
    session_id: str = ""


@dataclass(frozen=True)
class AskedPermission:
    """Something the agent may only do with permission. Answer :class:`Allow` or :class:`Deny`."""

    #: The tool's full name, such as ``fs_write_file`` or ``shell_bash``.
    tool: str
    summary: str
    #: The file or folder it is about, as the agent named it; empty when it is about none.
    path: str = ""
    #: The host it wants to reach; empty when it is about none.
    host: str = ""
    #: The arguments of the tool call, such as a command's ``command``.
    input: dict[str, Any] = field(default_factory=dict)
    session_id: str = ""


@dataclass(frozen=True)
class AskedInput:
    """A tool's own form, a link it wants opened, or a connector to add or set up.

    Answer with the values as ``{field name: value}``, :class:`Allow` to accept without
    any, or :class:`Deny` to decline.
    """

    kind: InputKind
    title: str
    prompt: str
    #: What is asked for, each with a ``name`` and what the tool or connector says of it.
    fields: tuple[dict[str, Any], ...] = ()
    url: str = ""
    tool: str = ""
    session_id: str = ""


@dataclass(frozen=True, kw_only=True)
class Attended:
    """The functions that answer an agent during a run, instead of a person.

    They are called one at a time, on a thread of the client, never on the one that
    called ``run``; one must not call ``run`` on the session that is asking.

    Attributes:
        question: Answers the agent's question with text or one of its options. An external
            agent's question that asks for one value is one too.
        permission: Answers a permission request with :class:`Allow` or :class:`Deny`.
        input: Answers a tool's or an external agent's form of several fields, a link to
            open, or a connector's set-up. Without it they are declined.
        timeout: Seconds a function may take before it counts as a refusal.
    """

    question: Callable[[AskedQuestion], str | UserQuestionOption | Deny]
    permission: Callable[[AskedPermission], Allow | Deny]
    input: Callable[[AskedInput], Mapping[str, Any] | Allow | Deny] | None = None
    timeout: float = 60.0

    def __post_init__(self) -> None:
        for name in ("question", "permission", "input"):
            function = getattr(self, name)
            if function is None and name == "input":
                continue
            if not callable(function):
                raise TypeError(
                    f"Attended({name}=...) takes a function that answers; got {function!r}"
                )
            if inspect.iscoroutinefunction(function):
                raise TypeError(
                    f"Attended({name}=...) takes a plain function, not an async one: it is "
                    "called on a thread of the client, outside your event loop"
                )
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, int | float):
            raise TypeError(f"Attended(timeout=...) takes seconds; got {self.timeout!r}")
        if not self.timeout > 0:
            raise ValueError(f"Attended(timeout=...) must be more than 0; got {self.timeout!r}")

    def __str__(self) -> str:
        given = {
            name: getattr(function, "__name__", type(function).__name__)
            for name in ("question", "permission", "input")
            if (function := getattr(self, name)) is not None
        }
        listed = ", ".join(f"{name}={function}" for name, function in given.items())
        return f"{listed}, timeout={self.timeout:g}"


# --------------------------------------------------------------------------- #
# answering
# --------------------------------------------------------------------------- #


class _Refused(Exception):
    """A request the script did not grant; ``str()`` is what the agent reads."""

    def __init__(self, reason: RefusalReason, text: str) -> None:
        super().__init__(text)
        self.reason = reason


class _RunEnded(Exception):
    """The run ended while the script's function was still thinking."""


class Attendant:
    """Answers one session's requests while it runs, with the functions of ``attended``.

    Made once per session; every run of the session is then attended from its start.
    """

    def __init__(self, session: RunSession, attended: Attended) -> None:
        self.attended = attended
        self._client = session.client
        self._root = session.id
        self._engine = session._engine
        self._engine.on_flight = self._attend
        self._engine.turns_due = self._turns_due
        self._wake = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        #: Requests already answered, and replies the server has not received yet.
        self._answered: set[str] = set()
        self._undelivered: dict[str, dict[str, Any]] = {}
        #: The session's own questions among them.
        self._questions: set[str] = set()
        self._refused: list[dict[str, Any]] = []
        #: When the session's first run began, on the server's clock.
        self._since = ""

    # -- the session's runs ------------------------------------------------ #

    def _attend(self, flight: Flight) -> None:
        """Watch the session for as long as ``flight``, a run that begins, goes on."""

        self._closed.clear()
        self._questions.clear()  # those of a run that was stopped were cancelled with it
        _cancel_at_exit(flight)
        self._thread = threading.Thread(
            target=self._watch, args=(flight,), name="clio-attended", daemon=True
        )
        self._thread.start()

    def complete(self, result: RunResult) -> None:
        """The run ended: add what was refused during it to ``result``."""

        records = self._engine._records
        self._since = self._since or (records.since if records is not None else "")
        self._join()
        result.refused = [*result.refused, *self._refused]
        self._refused = []

    def close(self) -> None:
        """The script lets go of the session: from here on nobody answers it.

        Subagents that its runs left working, and whatever still asks, are stopped: they
        would wait forever for an answer.
        """

        self._closed.set()
        self._join()
        flight, records = self._engine.flight, self._engine._records
        if flight is None or flight.stopping or records is None:
            return  # nothing ran, or it was cancelled with all it started
        try:
            since = self._since or records.since
            tasks = RunRecords(self._client, self._root, since=since).tasks()
            left = [
                task.label or task.kind
                for task in tasks
                if task.kind in AGENT_KINDS and task.status not in TERMINAL_TASK_STATUSES
            ]
            left += [str(row.get("title") or row["kind"]) for row in self._waiting()]
            if left:
                self._client.sessions.cancel(self._root, children="stop")
                logger.warning(
                    "the run in session %s left work behind (%s), which was stopped: the "
                    "script that answers it is done reason=attended_session_closed",
                    self._root,
                    ", ".join(left),
                )
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            logger.warning(
                "what session %s left behind was not checked: %s "
                "reason=attended_leftovers_unchecked",
                self._root,
                exc,
            )

    def _join(self) -> None:
        self._wake.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(_FINISH_S)

    # -- watching ----------------------------------------------------------- #

    def _watch(self, flight: Flight) -> None:
        feed = self._client.sessions.events(self._root, reconnect_attempts=5)
        threading.Thread(
            target=self._listen, args=(feed,), name="clio-attended-feed", daemon=True
        ).start()
        try:
            self._set_plan_aside()
            flight.posted.wait()
            failing = False
            while flight.message_id and not (flight.settled or self._closed.is_set()):
                self._wake.clear()
                pause = _SWEEP_S
                try:
                    answered, reviewing = self._sweep(flight)
                    if not answered and self._left(flight):
                        _ATTENDED.discard(flight)
                        return
                    pause = _REVIEW_S if reviewing else _SWEEP_S
                    failing = False
                except Exception as exc:  # noqa: BLE001 - without this thread a request waits forever
                    if flight.settled or self._client.closed:
                        return
                    if not failing:
                        logger.warning(
                            "the requests of session %s could not be read or answered, and "
                            "are tried again: %s reason=attended_requests_unread",
                            self._root,
                            exc,
                        )
                    failing = True
                self._wake.wait(pause)
        finally:
            feed._closed = True  # its thread lets go of it at the next event

    def _listen(self, feed: EventStream) -> None:
        """Wake the watcher when the session's feed says that something is asked."""

        try:
            for event in feed:
                if event.type.startswith(_ASKS):
                    self._wake.set()
                if feed._closed:
                    return
        except Exception as exc:  # noqa: BLE001 - the sweep goes on without the feed
            if not feed._closed:
                logger.warning(
                    "the event feed of session %s ended (%s); its requests are read every "
                    "%g s instead reason=attended_feed_lost",
                    self._root,
                    exc,
                    _SWEEP_S,
                )
        finally:
            feed.close()

    def _set_plan_aside(self) -> None:
        """Take back an earlier run's finished plan from review, which holds the session: a
        new message would wait behind it."""

        try:
            for row in self._client.sessions.questions(self._root, status="pending"):
                if row.source == "plan_exit":
                    path = f"/v1/sessions/{self._root}/interactions/question:{row.id}/respond"
                    self._client._request("POST", path, json={"action": "cancel"})
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            logger.warning(
                "session %s may still wait for its plan to be reviewed: %s "
                "reason=attended_plan_not_set_aside",
                self._root,
                exc,
            )

    def _left(self, flight: Flight) -> bool:
        """Whether the run is over although nobody followed it to its end."""

        return flight.over.is_set() and (
            self._client.sessions.get(self._root).status not in BUSY_STATUSES
        )

    def _turns_due(self, flight: Flight, done: set[str]) -> set[str]:
        """The turns still to come once those in ``done`` ended.

        ``ask_user`` does not wait, so a turn can end before its question is answered. The
        server then gives the agent the answer in a turn of its own, which is still this run.
        """

        while not flight.stopping:
            asked = self._client.sessions.questions(self._root, status="pending")
            if all(row.source.startswith(("mcp", "plan_exit")) for row in asked):
                break
            time.sleep(0.2)
        due: set[str] = set()
        deadline = time.monotonic() + _DELIVERY_S
        for question_id in sorted(self._questions):
            while not flight.stopping:
                row = self._client.sessions.question(self._root, question_id)
                turn = str((getattr(row, "answer_input", None) or {}).get("turn_id") or "")
                if turn:
                    due |= {turn} - done
                    self._questions.discard(question_id)
                    break
                if time.monotonic() > deadline:
                    logger.warning(
                        "session %s did not give its agent the answer to %r within %g s, and "
                        "the run ends without it reason=attended_answer_undelivered",
                        self._root,
                        row.prompt,
                        _DELIVERY_S,
                    )
                    self._questions.discard(question_id)
                    break
                time.sleep(0.2)
        return due

    def _waiting(self) -> list[dict[str, Any]]:
        """Every request of the session's tree that waits for an answer, oldest first."""

        path = f"/v1/sessions/{self._root}/interactions"
        body = self._client._request("GET", path, params={"include_children": "true"}).json()
        return [
            row
            for row in reversed(body.get("interactions") or [])
            if row.get("requires_human_response")
            and row["id"] not in self._answered
            and _takes_answer(row)
        ]

    def _sweep(self, flight: Flight) -> tuple[bool, bool]:
        """Answer every request that waits.

        Returns:
            Whether one was answered, and whether the server's reviewer still decides one.
        """

        rows = self._waiting()
        reviewed: set[str] = set()
        if any(row["kind"] == "permission" for row in rows):
            waiting = self._client.permissions.list(status="pending").permissions
            reviewed = {f"permission:{row.id}" for row in waiting if row.reason == _REVIEWING}
        for row in rows:
            if row["id"] not in reviewed:
                self._answer(row, flight)
        return bool(rows), bool(reviewed)

    def _answer(self, row: dict[str, Any], flight: Flight) -> None:
        body = self._undelivered.get(row["id"])
        if body is None:
            try:
                body = self._reply(row, flight)
            except _RunEnded:
                return
            except _Refused as refused:
                body = _refusal(row, str(refused))
                self._record(row, refused)
            self._undelivered[row["id"]] = body
        own = row["kind"] == "question" and row["owner_session_id"] == self._root
        # An external agent waits for its answer, which so has no turn of its own.
        if own and not _is_input(row) and _peer_field(row) is None:
            self._questions.add(row["payload"]["question_id"])
        try:
            self._post(row, body)
        except ClioAPIError as exc:
            unusable = _Refused(
                "attended_answer_rejected", f"CLIO did not accept the script's answer: {exc}"
            )
            self._record(row, unusable)
            self._undelivered[row["id"]] = body = _refusal(row, str(unusable))
            self._post(row, body)

    def _post(self, row: dict[str, Any], body: dict[str, Any]) -> None:
        path = f"/v1/sessions/{self._root}/interactions/{row['id']}/respond"
        try:
            self._client._request("POST", path, json={**body, "answered_by": "script"})
        except ClioAPIError as exc:
            if exc.error != "interaction_resolved":  # else it was answered or cancelled
                raise
        self._answered.add(row["id"])
        self._undelivered.pop(row["id"], None)

    def _record(self, row: dict[str, Any], refused: _Refused) -> None:
        what = str((row.get("source") or {}).get("tool_name") or "")
        if row["kind"] != "permission" or not what:
            what = str(row.get("prompt") or row.get("title") or "")
        self._refused.append(
            {
                "what": what,
                "why": str(refused),
                "reason": refused.reason,
                "session_id": row["owner_session_id"],
                "refused_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        level = logging.INFO if refused.reason == "attended_denied" else logging.WARNING
        logger.log(level, "refused %r: %s reason=%s", what, refused, refused.reason)

    # -- the script's functions -------------------------------------------- #

    def _reply(self, row: dict[str, Any], flight: Flight) -> dict[str, Any]:
        """The body that answers ``row``, from the script's function for its kind."""

        payload = row.get("payload") or {}
        if row["kind"] == "permission":
            asked = _asked_permission(row)
            return _permission_reply(row, self._call("permission", asked, flight))
        if _is_input(row):
            if self.attended.input is None:
                from clio_agent.gact.unattended import NOT_AVAILABLE_REPLY  # noqa: PLC0415

                raise _Refused("attended_no_input_callback", NOT_AVAILABLE_REPLY)
            return _input_reply(row, self._call("input", _asked_input(row), flight))
        owner = row["owner_session_id"]
        bundle = (payload.get("metadata") or {}).get("question_bundle")
        if bundle:
            answers = {
                item["id"]: self._ask(_question(item["question"], item, owner), flight)
                for item in bundle["questions"]
            }
            return {"action": "answer", "metadata": {"answers": answers}}
        if (value := _peer_field(row)) is not None:
            return {"action": "answer", **self._ask(_peer_question(row, value), flight)}
        return {
            "action": "answer",
            **self._ask(_question(str(row.get("prompt") or ""), payload, owner), flight),
        }

    def _ask(self, question: AskedQuestion, flight: Flight) -> dict[str, Any]:
        return _question_reply(question, self._call("question", question, flight))

    def _call(self, name: str, asked: Any, flight: Flight) -> Any:
        """What the script's function ``name`` answers to ``asked``.

        It runs on a thread of its own, which is left behind when it takes too long:
        Python can not stop it.

        Raises:
            _Refused: It said no, failed or took too long.
            _RunEnded: The run ended first, and what was asked with it.
        """

        answers: list[Any] = []
        errors: list[Exception] = []
        done = threading.Event()

        def work() -> None:
            try:
                answers.append(getattr(self.attended, name)(asked))
            except Exception as exc:  # noqa: BLE001 - it becomes the refusal's text
                errors.append(exc)
            finally:
                done.set()

        threading.Thread(target=work, name=f"clio-attended-{name}", daemon=True).start()
        waited = 0.0
        limit = self.attended.timeout
        while waited < limit and not done.wait(step := min(0.2, limit - waited)):
            if flight.settled or self._closed.is_set():
                raise _RunEnded
            waited += step
        if errors:
            logger.warning("the script's %s function failed", name, exc_info=errors[0])
            raise _Refused(
                "attended_callback_failed",
                f"The script's {name} function failed: {type(errors[0]).__name__}: {errors[0]}",
            )
        if not answers:
            raise _Refused(
                "attended_callback_timeout",
                f"The script's {name} function did not answer within {limit:g} s.",
            )
        if isinstance(answers[0], Deny):
            reason = answers[0].reason or "The script that runs this agent refused it."
            raise _Refused("attended_denied", reason)
        return answers[0]


# --------------------------------------------------------------------------- #
# the server's rows, and the bodies that answer them
# --------------------------------------------------------------------------- #


def _is_input(row: dict[str, Any]) -> bool:
    """Whether ``row`` is a tool's own form or a connector, not the agent's question."""

    source = row.get("source") or {}
    return row["kind"] == "connector_setup" or (
        row["kind"] == "question" and source.get("protocol") == "mcp" and _peer_field(row) is None
    )


def _peer_field(row: dict[str, Any]) -> dict[str, Any] | None:
    """The one value an external agent asks for, else ``None``.

    An ACP peer asks with a form, as a tool does, and has no other way to ask. A form with
    one field that takes one value is therefore its question; any other stays a form.
    """

    payload = row.get("payload") or {}
    if row["kind"] != "question" or payload.get("namespace") != "acp":
        return None
    fields = payload.get("fields") or []
    if payload.get("mode") != "form" or len(fields) != 1 or fields[0].get("multi"):
        return None
    return dict(fields[0])


def _peer_question(row: dict[str, Any], asked: dict[str, Any]) -> AskedQuestion:
    """The question of an external agent, with what it says of the value it wants."""

    prompt, more = str(row.get("prompt") or ""), str(asked.get("description") or "")
    if more and more not in prompt:
        prompt = f"{prompt}\n{more}"
    options = (row.get("payload") or {}).get("options") or []
    # The server takes no other answer to a field with choices.
    return _question(prompt, {"options": options}, row["owner_session_id"])


def _takes_answer(row: dict[str, Any]) -> bool:
    """Whether something of the run waits on ``row``.

    Nothing waits on a finished plan's review: the run ends with the plan, and approving it
    would start work that belongs to no run. Nor on the card that lists what an agent's
    plugins still need, or on an optional Add card left for a person across runs.
    """

    payload = row.get("payload") or {}
    if "plan_exit" in payload or payload.get("intent") == "agent_needs":
        return False
    if row["kind"] == "connector_setup" and payload.get("detached"):
        return False
    return row["kind"] in ("permission", "question", "connector_setup")


def _asked_permission(row: dict[str, Any]) -> AskedPermission:
    payload = row.get("payload") or {}
    call = payload.get("tool_call") or {}
    given = dict(call.get("input") or {})
    access = payload.get("access") or {}
    places = [*(access.get("paths") or []), *(access.get("folders") or []), given.get("path")]
    return AskedPermission(
        tool=str(call.get("tool_name") or ""),
        summary=str(payload.get("summary") or row.get("title") or ""),
        path=str(next(filter(None, places), "")),
        host=str(given.get("host") or ""),
        input=given,
        session_id=row["owner_session_id"],
    )


def _permission_reply(row: dict[str, Any], answer: Any) -> dict[str, Any]:
    if not isinstance(answer, Allow):
        raise _invalid("permission", "Allow() or Deny(reason)", answer)
    # A question that offers less than the answer asks for gets the nearest it offers.
    wanted = ["allow", "allow_session", "allow_workspace"]
    if answer.for_session:
        wanted = ["allow_session", "allow", "allow_workspace"]
    offered = row.get("actions") or wanted
    action = next((action for action in wanted if action in offered), "")
    if not action:
        raise _Refused("attended_answer_invalid", f"This request takes only: {', '.join(offered)}.")
    return {"action": action}


def _question(prompt: str, row: Mapping[str, Any], session_id: str) -> AskedQuestion:
    options = tuple(UserQuestionOption.model_validate(o) for o in row.get("options") or [])
    free = bool(row.get("allow_freeform")) or not options
    return AskedQuestion(prompt=prompt, options=options, allow_text=free, session_id=session_id)


def _question_reply(question: AskedQuestion, answer: Any) -> dict[str, Any]:
    if isinstance(answer, UserQuestionOption):
        answer = answer.value or answer.label
    if not isinstance(answer, str) or not answer.strip():
        raise _invalid("question", "text or one of the question's options", answer)
    for option in question.options:
        if answer in (option.value, option.label):
            return {"selected_options": [option.value or option.label]}
    if not question.allow_text:
        listed = ", ".join(repr(option.value or option.label) for option in question.options)
        raise _invalid("question", f"one of {listed}", answer)
    return {"answer": answer}


def _asked_input(row: dict[str, Any]) -> AskedInput:
    payload = row.get("payload") or {}
    kind = InputKind.form
    if row["kind"] == "connector_setup":
        kind = InputKind.connector
    elif payload.get("mode") == "url":
        kind = InputKind.url
    fields = payload.get("fields") or payload.get("missing") or []
    tool = payload.get("tool_name") or (row.get("source") or {}).get("tool_name") or ""
    return AskedInput(
        kind=kind,
        title=str(row.get("title") or ""),
        prompt=str(row.get("prompt") or ""),
        fields=tuple({"name": f.get("key", ""), **f} for f in fields if isinstance(f, dict)),
        url=str(payload.get("url") or ""),
        tool=str(tool),
        session_id=row["owner_session_id"],
    )


def _input_reply(row: dict[str, Any], answer: Any) -> dict[str, Any]:
    if not isinstance(answer, Allow | Mapping):
        raise _invalid("input", "a dict of values, Allow() or Deny(reason)", answer)
    values = {} if isinstance(answer, Allow) else dict(answer)
    try:
        json.dumps(values)
    except (TypeError, ValueError) as exc:  # never quote a value: it may be a key
        raise _Refused(
            "attended_answer_invalid", f"The script's input values are not plain data: {exc}"
        ) from None
    if row["kind"] == "connector_setup":
        return {"action": "submit", "values": values}
    return {"action": "answer", "metadata": values}


def _invalid(name: str, takes: str, answer: Any) -> _Refused:
    got = "nothing" if answer is None else f"a value of type {type(answer).__name__}"
    if isinstance(answer, str) and name == "question":
        got = repr(answer)
    return _Refused(
        "attended_answer_invalid", f"The script's {name} function gave {got}, not {takes}."
    )


def _refusal(row: dict[str, Any], text: str) -> dict[str, Any]:
    """The body that refuses ``row``, with ``text`` for the agent."""

    if row["kind"] == "permission":
        return {"action": "deny", "answer": text}
    if row["kind"] == "connector_setup":
        return {"action": "decline"}
    return {"action": "decline", "answer": text}


# --------------------------------------------------------------------------- #
# the script's end
# --------------------------------------------------------------------------- #

_ATTENDED: weakref.WeakSet[Flight] = weakref.WeakSet()
_registered = False


def _cancel_at_exit(flight: Flight) -> None:
    """Have the interpreter's exit cancel ``flight`` if it is still going: a run nobody
    answers any more must not be left waiting."""

    global _registered  # noqa: PLW0603 - one exit hook per process
    _ATTENDED.add(flight)
    if not _registered:
        _registered = True
        atexit.register(_at_exit)


def _at_exit() -> None:
    for flight in list(_ATTENDED):
        try:
            flight.cancel(reason="closed")  # nothing, once it ended or was stopped
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            logger.warning("run in session %s was not cancelled: %s", flight.session_id, exc)


__all__ = [
    "Allow",
    "AskedInput",
    "AskedPermission",
    "AskedQuestion",
    "Attendant",
    "Attended",
    "Deny",
    "RefusalReason",
]
