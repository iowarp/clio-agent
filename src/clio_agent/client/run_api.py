"""The run surface of :class:`~clio_agent.client.ClioClient`: ``run``, ``run_flow``,
``stream_flow``, ``run_workflow``, ``stream_workflow`` and ``session``.

Every run creates (or continues) an *unattended* session: the server grants every
permission, answers its questions "the user is not available", takes a tool's declared
defaults and trusts the plugins it needs (:mod:`clio_agent.gact.unattended`). The
options' ``agent``, ``model``, ``max_turns`` and ``max_budget_usd`` apply unless a call
overrides them. :class:`RunSession` runs and controls one conversation.

A refused flow (an unknown flow, options that do not load) and every failed run
return ``Status.failed`` with the server's typed error. Errors in the script's own
use of the library raise: an agent no marketplace provides is
:class:`AgentNotAvailable`, naming the agent and how to get it.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal, Self, TypedDict, Unpack

from clio_agent.client.api.schedules import schedule
from clio_agent.client.connection import ModelNotReachable, ServerSetupError
from clio_agent.client.control import Context, RunHandle, RunStream
from clio_agent.client.errors import (
    ClioAPIError,
    ClioSDKError,
    ConflictError,
    NotFoundError,
    NothingRunning,
    RetryRefused,
    SteeringRefused,
)
from clio_agent.client.model_check import ProviderNotAllowed
from clio_agent.client.names import Status
from clio_agent.client.provider import Provider
from clio_agent.client.results import RunRecords, RunResult, RunTask
from clio_agent.client.run import BUSY_STATUSES, RunEngine
from clio_agent.client.session_api import ExportMode, StopChildren
from clio_agent.client.trace_context import current_traceparent
from clio_agent.client.types import PostMessageAck
from clio_agent.client.uploads import FileArg, message_parts
from clio_agent.traceparent import parse_traceparent

if TYPE_CHECKING:
    from clio import Workflow
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient
    from clio_agent.client.options import ClioOptions
    from clio_agent.client.script_host import ScriptHost
    from clio_agent.client.types import Session

logger = logging.getLogger(__name__)

#: How hard the model thinks on a turn; each model offers some of these.
Effort = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
#: ``edit`` works; ``plan`` reads and proposes, and changes nothing.
SessionMode = Literal["edit", "plan"]
Conversation = Literal["science", "coding"]


class SessionSettings(TypedDict, total=False):
    """What a run may set on the session made for it (:meth:`RunAPI.session`'s keywords)."""

    agent: str | type[Agent] | None
    model: str | Provider | None
    max_turns: int | None
    max_budget_usd: float | None
    mode: SessionMode | None
    conversation: Conversation | None
    title: str
    metadata: dict[str, Any] | None
    memory: bool | None
    effort: Effort | None
    context: Context | None


#: ``run_flow`` refusals: returned as a failed result, the way ``run_flow`` refuses an agent.
FLOW_REFUSALS = frozenset(
    {
        "flow_not_resolved",
        "flow_options_invalid",
        "flow_import_failed",
        "flow_invalid",
        "flow_not_trusted",
        "flow_not_added",
    }
)


#: The session metadata that turns memory off; the server reads it from creation on
#: (``gact/memory/policy.py``).
MEMORY_OFF = "memory_off"
#: How long closing a session waits for the run it cancelled to be let go of.
_CLOSE_WAIT_S = 10.0
_SETTLE_WAIT_S = 30.0
#: How long an external agent may take to say that it has a steering message.
_PEER_STEER_S = 120.0
#: The server's answers to steering a peer that does not work yet, or not any more.
_PEER_STARTING = "session_not_running"
_PEER_IDLE = frozenset({"no_active_turn", "turn_ended"})


def model_ref(model: str | Provider | None) -> str | None:
    """``account/model`` for a model given as that text or as a :class:`Provider`."""

    if model is None:
        return None
    ref = f"{model.id}/{model.model}" if isinstance(model, Provider) else model
    if "/" not in ref:
        raise ValueError(
            f"model must be an account/model id, such as claude_code/claude-sonnet-5-5; got {ref!r}"
        )
    return ref


class SessionAttended(ServerSetupError):
    """The session was started in the app: a run in it would wait there for a person."""


class AgentNotAvailable(ServerSetupError):
    """The server cannot run the requested agent or peer."""

    def __init__(self, message: str, *, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


class RunSession:
    """One conversation across several runs, and the control of the run under way.

    Use it as a context manager (or call :meth:`close`): leaving the block while a run is
    in flight cancels that run on the server first. The session itself stays, to be
    continued with ``client.session(id=...)`` or in the app.
    """

    def __init__(
        self,
        client: ClioClient,
        session: Session,
        workspace_root: str,
        *,
        effort: Effort | None = None,
        announces: bool | None = None,
    ) -> None:
        self.client = client
        self.id = session.id
        self.session = session
        #: The thinking level of each message that does not name its own.
        self.effort = effort
        self._engine = RunEngine(client, session.id, workspace_root, announces=announces)
        self._handle: RunHandle | None = None
        #: Answers the calls to the agent class's own tools and hooks, when it has any.
        self._script_host: ScriptHost | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- running ------------------------------------------------------------- #

    def run(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        effort: Effort | None = None,
        model: str | Provider | None = None,
        timeout: float | None = None,
        traceparent: str | None = None,
    ) -> RunResult:
        """Run ``prompt`` in this session and return its result.

        Args:
            prompt: What to do.
            files: Files the agent should have. One in the workspace is referenced; any
                other file on this machine is uploaded.
            images: Image files (or URLs) the model should see.
            effort: The thinking level of this message.
            model: The model of this message, and of the session from then on.
            timeout: Seconds the run may take. When they run out the run is cancelled on
                the server, its subagents too, and the result's status is ``cancelled``.
            traceparent: The caller's trace (W3C), which the run's exported spans go under.
                Default: that of the OpenTelemetry span this is called in, if any.

        Raises:
            ModelCannotSeeImages: ``images`` (or an image in ``files``) for a model that
                takes none.
            RunInFlight: The session's last run has not ended.
            ValueError: ``traceparent`` is not one.
        """

        return self.stream(
            prompt,
            files=files,
            images=images,
            effort=effort,
            model=model,
            timeout=timeout,
            traceparent=traceparent,
        ).finish()

    def stream(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        effort: Effort | None = None,
        model: str | Provider | None = None,
        timeout: float | None = None,
        traceparent: str | None = None,
    ) -> RunStream:
        """Run ``prompt`` and iterate its typed events, ending with the
        :class:`RunResult`. Takes :meth:`run`'s keywords; ``cancel()`` on what it
        returns stops the run."""

        level = effort or self.effort
        message: dict[str, Any] = {"model": model_ref(model), "effort": level}
        if traceparent is not None:
            parse_traceparent(traceparent)  # says what it takes; the server's 422 does not
        if parent := traceparent or current_traceparent():
            message["fields"] = {"traceparent": parent}
        return self._stream(prompt, files, images, timeout, message)

    def _stream(
        self,
        prompt: str,
        files: Sequence[FileArg] | None,
        images: Sequence[FileArg] | None,
        timeout: float | None,
        message: dict[str, Any],
    ) -> RunStream:
        """The stream of ``prompt``, posted with the keywords ``message`` of
        :meth:`MessagesAPI.post`."""

        def prepare() -> Callable[[], str]:
            parts = message_parts(
                self.client,
                prompt,
                files=files,
                images=images,
                workspace_id=self.session.workspace_id,
                workspace_root=self._engine.workspace_root,
            )
            key = f"sdk-{uuid.uuid4().hex}"
            if timeout is not None:
                # The server keeps the time too: this script may be gone by then.
                message["fields"] = {**(message.get("fields") or {}), "timeout_s": timeout}
            return lambda: self._post(parts, key, message)

        return self._engine.stream(prepare, timeout)

    def _post(self, parts: list[dict[str, Any]], key: str, message: dict[str, Any]) -> str:
        """Post a run's message, and say plainly when the server does not have its model."""

        try:
            posted = self.client.messages.post(self.id, parts=parts, idempotency_key=key, **message)
        except ClioAPIError as exc:
            if exc.error == ProviderNotAllowed.code:
                subject = "The CLIO server refused this conversation's model"
                raise ProviderNotAllowed.from_refusal(
                    subject, exc.details, exc.info.message
                ) from exc
            asked = (exc.details or {}).get("model") if exc.error == "not_implemented" else None
            if not isinstance(asked, dict) or not asked.get("model_id"):
                raise
            provider, model = asked.get("provider_id") or "", asked["model_id"]
            raise ModelNotReachable(
                f"The CLIO server cannot run this conversation on {provider}/{model}: it is not "
                "a model the server has for that provider. Check the spelling of the model's "
                f'name, and that the provider is connected; client.models.of("{provider}") lists '
                "its models."
            ) from exc
        return posted.message_id

    def start(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        effort: Effort | None = None,
        model: str | Provider | None = None,
        timeout: float | None = None,
        traceparent: str | None = None,
    ) -> RunHandle:
        """Start ``prompt`` and return at once. ``result(timeout=)`` on what it returns
        waits for the run, and ``cancel()`` stops it. Takes :meth:`run`'s keywords."""

        return self._start(
            self.stream(
                prompt,
                files=files,
                images=images,
                effort=effort,
                model=model,
                timeout=timeout,
                traceparent=traceparent,
            )
        )

    def _start(self, stream: RunStream) -> RunHandle:
        self._engine.claim(stream._flight)
        self._handle = RunHandle(stream)
        return self._handle

    # -- control ------------------------------------------------------------- #

    def cancel(self, *, keep_children: bool = False) -> None:
        """Stop what this session is running, whoever started it; idle, it does nothing.

        The subagents and background work it started stop too, unless
        ``keep_children=True``.
        """

        children: StopChildren = "keep" if keep_children else "stop"

        flight = self._engine.flight
        if flight is not None and not flight.over.is_set():
            flight.cancel(children)
        else:
            self.client.sessions.cancel(self.id, children=children)

    def steer(self, text: str) -> PostMessageAck:
        """Add ``text`` to the turn that is running; the agent reads it at its next step.

        A message the turn ends without reading gets a turn of its own, and the run ends
        after that one. An external agent is handed the text while it works instead: it is
        not a message of the conversation, so the acknowledgement has no ``message_id``.

        Raises:
            NothingRunning: No turn is running; use :meth:`run`.
            SteeringRefused: The external agent takes no message while it works.
        """

        if self.session.metadata.get("external_agent"):
            return self._steer_peer(text)
        flight = self._engine.flight
        if flight is not None:
            flight.posted.wait()
            with flight.steering:
                if not flight.over.is_set():
                    ack = self._send_steer(text)
                    flight.steers.append(ack.message_id)
                    return ack
        self._require_turn()
        return self._send_steer(text)

    def _require_turn(self) -> None:
        """Raise :class:`NothingRunning` when the server runs no turn of the session."""

        status = self.client.sessions.get(self.id).status
        if status not in BUSY_STATUSES:
            raise NothingRunning(
                f"Session {self.id} is not running a turn (it is {status}), so there is "
                "nothing to steer. Use run() to give it the message."
            )

    def _steer_peer(self, text: str) -> PostMessageAck:
        """Hand ``text`` to the external agent that works on the session's turn.

        A message of the conversation would wait until the peer is done. A turn begins
        before its peer does, which may still have to start: it is asked again until then.
        """

        if not text.strip():
            raise ValueError("steer() needs a text")
        flight = self._engine.flight
        if flight is not None:
            flight.posted.wait()
        path = f"/v1/sessions/{self.id}/external-agent/steer"
        while True:
            if flight is None or flight.over.is_set():
                self._require_turn()
            reason = ""
            try:
                answer = self.client._request(
                    "POST", path, json={"text": text}, timeout=_PEER_STEER_S
                ).json()
            except ClioAPIError as exc:
                if exc.error != _PEER_STARTING:
                    raise
            else:
                if answer.get("accepted"):
                    return PostMessageAck(message_id="", state=str(answer.get("delivery") or ""))
                reason = str(answer.get("reason") or "")
                if reason not in _PEER_IDLE:
                    raise SteeringRefused(reason, _steering_refusal(reason, answer))
            time.sleep(0.2)

    def _send_steer(self, text: str) -> PostMessageAck:
        key = f"sdk-{uuid.uuid4().hex}"
        return self.client.messages.post(self.id, text, delivery="steer", idempotency_key=key)

    def rewind(self, to: str) -> None:
        """Drop every message after the message ``to`` (``result.message_id`` of a run).

        The agent forgets them too. Files it changed stay as they are; undo those with
        ``result.changes[i].revert()``.
        """

        self._settle()
        self.client.sessions.rewind(self.id, to)

    def retry(self, *, timeout: float | None = None) -> RunResult:
        """Run the session's last turn again, from the same message, and return its result.

        Raises:
            RetryRefused: The server did not run it; ``reason`` is why.
        """

        return self.retrying(timeout=timeout).finish()

    def retrying(self, *, timeout: float | None = None) -> RunStream:
        """:meth:`retry` as a stream of the turn's events, ending with its result."""

        return self._retrying(timeout, current_traceparent())

    def _retrying(self, timeout: float | None, traceparent: str) -> RunStream:
        def send() -> str:
            self._await_release()  # this run is the session's flight by now, not the last one
            messages = self.client.messages.list(self.id)  # newest first
            last = next(
                (
                    message.id
                    for message in messages
                    if message.role == "user" and not message.metadata.get("steer_requested")
                ),
                "",
            )
            if not last:
                raise RetryRefused("no_turn", f"Session {self.id} has no turn to run again.")
            attempt = self.client.sessions.retry(
                self.id, last, timeout_s=timeout, traceparent=traceparent
            )
            metadata = attempt.get("metadata") or {}
            turn = str(metadata.get("queued_user_message_id") or "")
            if not turn:
                reason = str(metadata.get("execution_blocked_reason") or attempt.get("status"))
                raise RetryRefused(
                    reason, f"The server did not run the last turn of {self.id} again: {reason}."
                )
            return turn

        return self._engine.stream(lambda: send, timeout)

    def fork(self, title: str | None = None) -> RunSession:
        """A new session that continues from here on its own; this one is unchanged."""

        branch = self.client.sessions.fork(self.id, title=title)
        root = self._engine.workspace_root
        return RunSession(self.client, branch, root, effort=self.effort)

    def export(self, mode: ExportMode = "full") -> bytes:
        """The session as a file: a ZIP archive for ``full`` and ``effects``, an HTML page
        for ``transcript``."""

        return self.client.sessions.export(self.id, mode)

    def compact(self) -> dict[str, Any]:
        """Summarize the conversation so far now, to free the context window. Returns the
        server's record of it."""

        self._settle()
        return self.client.sessions.compact(self.id)

    @property
    def tasks(self) -> list[RunTask]:
        """The subagents and background work of the session so far, as they are now."""

        return RunRecords(self.client, self.id, self._engine.workspace_root).tasks()

    #: Send a prompt to the conversation later (:func:`clio_agent.client.api.schedule`).
    schedule = schedule

    def close(self) -> None:
        """Let go of the session, cancelling a run that is still in flight.

        It returns once the server shows a run that was stopped as ended, for a moment at most:
        a script that ends right after it leaves no run that reads ``stopping``.
        """

        try:
            self._stop_run()
            self._await_stopped()
        finally:
            if self._script_host is not None:
                self._script_host.close()

    def _cancel_run(self) -> bool:
        """Ask the server to stop a run that is still in flight; whether there was one."""

        flight = self._engine.flight
        if flight is None or flight.settled:
            return False
        if flight.over.is_set() and not self._still_running():
            return False  # its stream was left early, and the run has ended since
        flight.cancel(reason="closed")
        return True

    def _stop_run(self) -> None:
        if self._cancel_run() and self._handle is not None:
            self._handle._thread.join(_CLOSE_WAIT_S)

    def _await_stopped(self) -> None:
        """Wait until a run that was stopped has let go of the session at the server."""

        flight = self._engine.flight
        if flight is None or not flight.stopping or not flight.message_id:
            return
        try:
            self._await_release(_CLOSE_WAIT_S)
        except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
            logger.warning(
                "whether the stopped run in session %s has ended was not read: %s "
                "reason=stopped_run_unread",
                self.id,
                exc,
            )

    def _settle(self) -> None:
        """Wait, a moment at most, for a turn that has answered to let go of the session:
        its closing work runs after the answer, and the server refuses to change the
        conversation under it."""

        flight = self._engine.flight
        if flight is None or flight.settled:  # else the server's refusal says it is running
            self._await_release()

    def _await_release(self, within: float = _SETTLE_WAIT_S) -> None:
        """Wait until the server shows no turn of the session running, a moment at most."""

        deadline = time.monotonic() + within
        while self._still_running() and time.monotonic() < deadline:
            time.sleep(0.1)

    def _still_running(self) -> bool:
        return self.client.sessions.get(self.id).status in BUSY_STATUSES


class RunAPI:
    """Mixin: the run methods of :class:`ClioClient` (it provides ``options`` and the API)."""

    options: ClioOptions

    # -- public ------------------------------------------------------------- #

    def run(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        timeout: float | None = None,
        traceparent: str | None = None,
        **settings: Unpack[SessionSettings],
    ) -> RunResult:
        """Run an agent on ``prompt`` in a new session and wait for it to finish.

        ``files``, ``images``, ``timeout`` and ``traceparent`` are :meth:`RunSession.run`'s;
        every other keyword is :meth:`session`'s.
        """

        settings.setdefault("title", prompt)
        with self.session(**settings) as opened:
            return opened.run(
                prompt, files=files, images=images, timeout=timeout, traceparent=traceparent
            )

    def run_flow(
        self,
        flow_id: str,
        input: str,  # noqa: A002 - the flow's input, as run_flow names it
        *,
        options: dict[str, Any] | None = None,
        timeout: float | None = None,
        **settings: Unpack[SessionSettings],
    ) -> RunResult:
        """Run flow ``flow_id`` on ``input`` as a session's own work and wait for it.

        ``options`` are the flow's; every other keyword is :meth:`run`'s.
        """

        stream = self.stream_flow(flow_id, input, options=options, timeout=timeout, **settings)
        result: Any = None
        for item in stream:
            result = item
        return result

    def stream_flow(
        self,
        flow_id: str,
        input: str,  # noqa: A002
        *,
        options: dict[str, Any] | None = None,
        timeout: float | None = None,
        **settings: Unpack[SessionSettings],
    ) -> Iterator[Any]:
        """Run a flow and yield its typed events (its children as :class:`TaskStarted` /
        :class:`TaskSettled`), ending with the :class:`RunResult`."""

        settings.setdefault("title", f"{flow_id}: {input}")
        flow = {"id": flow_id, "options": dict(options or {})}
        try:
            handle = self.session(flow=flow, **settings)
        except ClioAPIError as exc:
            if exc.error not in FLOW_REFUSALS:
                raise
            yield RunResult(status=Status.failed, text="", session_id="", error=exc.info)
            return
        yield from handle.stream(input, timeout=timeout)

    def run_workflow(self, workflow: Workflow, task: str, **kwargs: Any) -> RunResult:
        """Run ``workflow`` on ``task`` as a session's own work and wait for it.

        Takes :meth:`run_flow`'s keywords. See :meth:`stream_workflow`.
        """

        result: Any = None
        for item in self.stream_workflow(workflow, task, **kwargs):
            result = item
        return result

    def stream_workflow(self, workflow: Workflow, task: str, **kwargs: Any) -> Iterator[Any]:
        """Run ``workflow`` on ``task`` and yield its steps' typed events, then the result.

        The server's ``workflow`` flow starts each step as a task as soon as the steps it
        waits on finish; ``$task`` in a step's input is ``task``. A step that targets an
        ``Agent`` class of this script runs that agent, sent to the server first as
        :meth:`run` sends one. Takes :meth:`run_flow`'s keywords except ``options``.
        """

        for step in workflow.steps:
            _refuse_peer(step.target, "a step of a workflow")
        steps = [
            dataclasses.replace(step, target=self._agent_ref(step.target) or "")
            if isinstance(step.target, type)
            else step
            for step in workflow.steps
        ]
        data = type(workflow)(steps=steps, max_concurrency=workflow.max_concurrency).to_dict()
        return self.stream_flow("workflow", task, options={"workflow": data}, **kwargs)

    def session(
        self,
        *,
        id: str | None = None,  # noqa: A002 - the session id to continue
        agent: str | type[Agent] | None = None,
        model: str | Provider | None = None,
        max_turns: int | None = None,
        max_budget_usd: float | None = None,
        mode: SessionMode | None = None,
        conversation: Conversation | None = None,
        title: str = "",
        metadata: dict[str, Any] | None = None,
        memory: bool | None = None,
        effort: Effort | None = None,
        context: Context | None = None,
        flow: dict[str, Any] | None = None,
    ) -> RunSession:
        """A new session for several runs, or ``id``: continue a session a script made
        earlier. What is not given takes the server's default.

        Args:
            id: The session to continue; one started in the app is refused
                (:class:`SessionAttended`). ``model``, ``mode``, ``conversation``, ``title``,
                ``metadata`` and ``context`` then change it; its agent, limits, flow and
                memory were fixed when it was made.
            agent: An agent id, or an ``Agent`` class of this script.
            model: ``account/model``, or a :class:`Provider`.
            max_turns: Most model steps of the whole session tree.
            max_budget_usd: Most the whole session tree may spend.
            mode: ``edit``, or ``plan``: read and propose, change nothing.
            conversation: ``science`` or ``coding``.
            title: The session's name in the app. Default: made from the first message.
            metadata: Your own keys on the session. The server refuses the ones it owns.
            memory: ``False``: no long-term memory and no recall of past sessions, for the
                session and its subagents, for good.
            effort: The thinking level of every message that does not name its own.
            context: When the session compacts (:class:`Context`).
            flow: ``{"id", "options"}``: the flow each message runs.
        """

        client: ClioClient = self  # type: ignore[assignment]
        _refuse_peer(agent, "client.session() and client.run()")
        name = " ".join(title.split())[:80]
        if id is not None:
            fixed = {
                "agent": agent,
                "max_turns": max_turns,
                "max_budget_usd": max_budget_usd,
                "flow": flow,
                "memory": memory,
            }
            _refuse_fixed(id, [key for key, value in fixed.items() if value is not None])
            changes: dict[str, Any] = {
                "title": name or None,
                "mode": mode,
                "conversation_mode": conversation,
                "metadata": metadata or None,
                "model": model_ref(model),
            }
            changes = {key: value for key, value in changes.items() if value is not None}
            existing = self._to_continue(id)
            if changes:
                existing = client.sessions.update(id, **changes)
            root = client.workspaces.get(existing.workspace_id).root_path
            return self._opened(existing, root, effort, context)
        chosen = self.options.with_overrides(
            agent=agent,
            model=model_ref(model),
            max_turns=max_turns,
            max_budget_usd=max_budget_usd,
        )
        workspace_id, root = self._workspace(chosen.workspace_path())
        from clio.run_inputs import wire  # noqa: PLC0415 - imports nothing heavy
        from clio.script_secrets import secrets_with_session  # noqa: PLC0415 - with the class

        with secrets_with_session():
            agent_ref = self._agent_ref(chosen.agent)
        inputs = wire(chosen.agent) if isinstance(chosen.agent, type) else {}
        own = dict(metadata or {})
        if memory is False:
            own[MEMORY_OFF] = True
        created = self._create_session(
            agent_ref,
            workspace_id=workspace_id,
            title=name,
            mode=mode,
            conversation_mode=conversation,
            model=chosen.session_model,
            flow=flow,
            max_turns=chosen.max_turns,
            max_budget_usd=chosen.max_budget_usd,
            metadata=own,
            fields={"inputs": inputs} if inputs else None,
        )
        opened = self._opened(created, root, effort, context)
        if isinstance(chosen.agent, type):
            from clio.script_functions import host  # noqa: PLC0415 - with the class

            opened._script_host = host(opened.client, opened.id, chosen.agent)
        return opened

    def _to_continue(self, session_id: str, *, answered: bool = False) -> Session:
        """The earlier session ``session_id``, for more runs of a script.

        Every way to continue a session passes here, before anything is sent to it. In a
        conversation started in the app the server asks a person, and in one a script
        started it asks nobody; neither changes afterwards. A fork is what the
        conversation it came from is, so the root's flag decides, as on the server
        (``gact/unattended.py::is_unattended``).

        Args:
            session_id: The session.
            answered: The script answers the agent itself (``attended=``).

        Raises:
            SessionAttended: The server would ask a person, and nobody here answers.
            ValueError: The script answers, and the server would ask nobody.
        """

        client: ClioClient = self  # type: ignore[assignment]
        session = root = client.sessions.get(session_id)
        seen = {session.id}
        while root.parent_session_id and root.parent_session_id not in seen:
            seen.add(root.parent_session_id)
            try:
                root = client.sessions.get(root.parent_session_id)
            except NotFoundError:  # deleted: the server stops here too
                break
        unattended = bool(root.metadata.get("unattended"))
        if unattended and answered:
            raise ValueError(
                f"session {session.id} was made unattended, for good: its permissions are "
                "granted and nobody is asked. Leave attended out, or start a new session "
                "(without id=)."
            )
        if not unattended and not answered:
            # No fork is offered: one of an attended conversation is attended too.
            raise SessionAttended(
                f"Session {session.id} was started in the app, so a permission or a question in "
                "it waits for a person there, and a script's run would wait with it. Continue it "
                "in the app, or start a new session (without id=) and give it what it needs from "
                "this one."
            )
        return session

    def _create_session(self, agent_ref: str | None, **fields: Any) -> Session:
        """An unattended session for a run; ``fields`` are :meth:`SessionsAPI.create`'s.

        Raises:
            AgentNotAvailable: The server cannot run the agent.
        """

        client: ClioClient = self  # type: ignore[assignment]
        try:
            return client.sessions.create(agent=agent_ref, unattended=True, **fields)
        except ClioAPIError as exc:
            if exc.error == "agent_unavailable":
                reason = str(exc.details.get("reason") or exc.error)
                message = (
                    exc.info.message
                    if (fields.get("fields") or {}).get("external_agent_id")
                    else _agent_fix(agent_ref, exc)
                )
                raise AgentNotAvailable(message, reason=reason) from exc
            raise

    def _opened(
        self, session: Session, root: str, effort: Effort | None, context: Context | None
    ) -> RunSession:
        client: ClioClient = self  # type: ignore[assignment]
        if context is not None and context != Context():
            client.sessions.set_context_preferences(
                session.id, auto_compact=context.auto_compact, compact_at=context.compact_at
            )
        return RunSession(client, session, root, effort=effort)

    # -- agent ---------------------------------------------------------------- #

    @cached_property
    def _left_out(self) -> dict[str, list[dict[str, str]]]:
        """For each agent sent, by its ref: the plugins it goes without although its class
        did not drop them (``{"id", "reason", "because"}``): one that requires a plugin the
        class drops, a peer the person removed, a plugin that was uninstalled."""

        return {}

    def _agent_ref(self, agent: str | type[Agent] | None) -> str | None:
        """The server's ref for ``agent``: a name as given, a shipped agent's own, or
        ``script/<id>`` for an ``Agent`` class this script defines, whose record is sent
        to the server first.

        The record is data (``Agent.wire()`` imports nothing): its plugins and flow are
        ids the server resolves against what it has installed, and what the class brings
        itself travels as files. The marketplaces it names are installed first. A record
        is sent again only when it changed.
        """

        if agent is None or isinstance(agent, str):
            return agent
        from clio import Agent  # noqa: PLC0415 - imports nothing heavy

        if not (isinstance(agent, type) and issubclass(agent, Agent)):
            raise TypeError(f"agent must be an agent id or an Agent class; got {agent!r}")
        from clio.script_secrets import before_sending  # noqa: PLC0415 - with the class

        client: ClioClient = self  # type: ignore[assignment]
        before_sending(client, agent)
        if shipped := agent.__dict__.get("__shipped__"):
            return str(shipped)
        record = agent.wire()
        checksum = str(record["checksum"])
        known = client._script_agents.get(checksum)
        if known:
            return known
        try:
            entry = client._request("PUT", "/v1/agents/script", json=record).json()
        except ClioAPIError as exc:
            raise AgentNotAvailable(
                _script_agent_fix(agent.__name__, exc), reason=exc.error
            ) from exc
        ref = str(entry["ref"])
        self._left_out[ref] = list(entry.get("left_out") or [])
        for row in self._left_out[ref]:
            if row["reason"] != "cascade":  # its class names it: said without a banner too
                logger.warning(
                    "%s runs without %s reason=%s", agent.__name__, row["id"], row["reason"]
                )
        # The server keeps one record per id: what this replaced must be sent again.
        for replaced in [key for key, held in client._script_agents.items() if held == ref]:
            del client._script_agents[replaced]
        client._script_agents[checksum] = ref
        return ref

    # -- workspace ----------------------------------------------------------- #

    def _workspace(self, path: str) -> tuple[str, str]:
        """``(workspace id, root)`` of the workspace rooted at ``path``, made if needed."""

        client: ClioClient = self  # type: ignore[assignment]
        cached = client._workspace_ids.get(path)
        if cached:
            return cached, path
        found = self._find_workspace(path)
        if found is None:
            name = os.path.basename(path.rstrip("/\\")) or path
            try:
                found = client.workspaces.create(name, root_path=path).id
            except ConflictError:
                found = self._find_workspace(path)  # created meanwhile by another client
                if found is None:
                    raise
        client._workspace_ids[path] = found
        return found, path

    def _find_workspace(self, path: str) -> str | None:
        client: ClioClient = self  # type: ignore[assignment]
        wanted = os.path.normcase(os.path.normpath(path))
        for workspace in client.workspaces.list():
            root = workspace.root_path
            if root and os.path.normcase(os.path.normpath(root)) == wanted:
                return workspace.id
        return None


def _refuse_fixed(session_id: str, given: list[str]) -> None:
    if given:
        raise ValueError(
            f"{', '.join(given)} can only be set when a session is made, and {session_id} "
            "exists. Leave it out, or start a new session (without id=)."
        )


def _refuse_peer(agent: Any, where: str) -> None:
    """An external agent has settings and tasks of its own, which only its class handles.

    Raises:
        TypeError: ``agent`` is the class of one.
    """

    from clio.external import ExternalAgent  # noqa: PLC0415 - imports nothing heavy

    if isinstance(agent, type) and issubclass(agent, ExternalAgent):
        name = agent.__name__
        raise TypeError(
            f"{name} is an external agent, which {where} cannot run: use {name}.run(...) or "
            f"{name}.session(...)"
        )


def _steering_refusal(reason: str, answer: dict[str, Any]) -> str:
    if reason in ("a2a_steer_unsupported", "steering_unsupported"):
        return (
            "The external agent takes no message while it works. Wait for the run's result and "
            "send the message with run(), or cancel() the run first."
        )
    said = str(answer.get("message") or reason or "it gave no reason")
    return f"The external agent did not confirm that it took the message: {said}"


def _agent_fix(agent: str | None, exc: ClioAPIError) -> str:
    reason = str(exc.details.get("reason") or exc.error)
    return (
        f"{exc.info.message} ({reason}). Use an agent the "
        "server lists (GET /v1/agents, or the + menu in CLIO), install the marketplace "
        "that provides it (clio-agent plugin install <source>), or name it as "
        "<marketplace>/<id> to use one from an installed marketplace that is not trusted "
        "yet (an unattended run trusts it)."
    )


def _script_agent_fix(name: str, exc: ClioAPIError) -> str:
    problems = [
        str(row.get("message") or row)
        for row in exc.details.get("errors") or []
        if isinstance(row, dict)
    ]
    listed = "".join(f"\n  - {problem}" for problem in problems)
    refused = f"The server cannot run the agent {name} defines: {exc.info.message}{listed}"
    if exc.error.startswith(("script_content", "script_peers")):
        return refused
    return (
        f"{refused}\nIts plugins and flow must be ones this CLIO has installed: list them with "
        "GET /v1/plugins (or the + menu in CLIO)."
    )


__all__ = [
    "FLOW_REFUSALS",
    "AgentNotAvailable",
    "Conversation",
    "Effort",
    "RunAPI",
    "RunSession",
    "SessionAttended",
    "SessionMode",
    "SessionSettings",
    "model_ref",
]
