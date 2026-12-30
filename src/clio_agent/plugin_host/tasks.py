"""``host.tasks``: work beside the turn, over the task history.

A plugin's own work is kept as a plain call to the server ``plugin:<id>``
(:mod:`clio_agent.gact.external_plain_calls`): the Work list shows it, Stop ends it, and one
that ran when CLIO stopped is closed at the next start, all by what does so for a tool call.
The conversation that has the work is told nothing when it ends: the plugin asked for it, not
the agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from concurrent.futures import Future, InvalidStateError
from typing import Any
from uuid import uuid4

from clio._host_records import plain
from clio.host import HostError, HostReason, TaskHandle, TaskSort, TaskState
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope, on_app_loop
from clio_agent.plugins.declaration import SubagentPart

#: The server a plugin's own work is a call to: ``plugin:<id>``.
SERVER = "plugin:"
#: The background work that runs in this context.
_WORK: contextvars.ContextVar[str] = contextvars.ContextVar("clio_plugin_work", default="")

_STATES = {
    "completed": TaskState.completed,
    "failed": TaskState.failed,
    "cancelled": TaskState.cancelled,
    "interrupted": TaskState.failed,
    "input_required": TaskState.waiting,
    "task_state_uncertain": TaskState.unknown,
    "unknown": TaskState.unknown,
}
#: The states of a job on another computer, as relay records them.
_JOB_RUNNING = frozenset(
    "awaiting_input submitting queued pending configuring running completing stopping".split()
)
_JOB_ENDED = {
    **dict.fromkeys(("completed", "complete", "succeeded", "done", "ended"), TaskState.completed),
    **dict.fromkeys(("failed", "error", "timed_out", "time_limit"), TaskState.failed),
    **dict.fromkeys(("cancelled", "canceled", "stopped"), TaskState.cancelled),
}


def task_state(app: Any, task: Any) -> TaskState:
    """How far a task is; for a job on another computer, how far the job is."""

    if (job := _job_state(app, task)) is not None:
        return job
    if task.kind == "Question" and task.raw_status == "pending":
        return TaskState.waiting
    state = _STATES.get(task.status)
    if state is None:
        return TaskState.running if task.terminal_at is None else TaskState.completed
    return state


def _job_state(app: Any, task: Any) -> TaskState | None:
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        NOT_A_JOB_OUTCOMES,
        doc_never_submitted,
    )
    from clio_agent.gact.routes._compute_operations import read_operation_doc  # noqa: PLC0415
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META  # noqa: PLC0415

    card = (task.metadata or {}).get(RELAY_JOB_META)
    if not isinstance(card, Mapping):
        return None
    if str(card.get("outcome") or "").strip() in NOT_A_JOB_OUTCOMES:
        return TaskState.not_started
    document = read_operation_doc(app, str(card.get("operation_id") or ""))
    if document is None:
        return None
    if doc_never_submitted(document):
        return TaskState.not_started
    said = str(document.get("state") or "").strip().lower()
    return TaskState.running if said in _JOB_RUNNING else _JOB_ENDED.get(said, TaskState.unknown)


def _sort(task: Any) -> TaskSort:
    if task.kind == "Question":
        return TaskSort.question
    if task.kind in ("Session", "Subagent"):
        return TaskSort.subagent
    own = task.backend is not None and task.backend.server.startswith(SERVER)
    return TaskSort.plugin if own else TaskSort.work


class HostTasks:
    """:class:`clio.host.Tasks` over the task history."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    # ---- reading --------------------------------------------------------------------

    async def query(
        self, *, sort: TaskSort | None = None, running: bool = False, conversation: str = ""
    ) -> tuple[TaskHandle, ...]:
        """:meth:`clio.host.Tasks.query`."""

        def read() -> tuple[TaskHandle, ...]:
            from clio_agent.gact.session_export_active import (  # noqa: PLC0415
                TaskRollbackFilter,
            )

            sid = self._scope.reach(conversation)
            history = self._scope.history
            undone = TaskRollbackFilter(self._scope.app, history)
            members = {sid} if conversation else self._scope.below()
            handles = history.tree_handles(sid)
            tasks = [history.task_snapshot(handle) for handle in handles]
            rows = [
                self._handle(task)
                for task in tasks
                if task is not None
                and task.kind != "Session"
                and (task.owner.session_id in members or self._parent(task) in members)
                and not undone.is_discarded(task)
            ]
            return tuple(
                row
                for row in sorted(rows, key=lambda row: row.started_at)
                if (sort is None or row.sort is sort) and not (running and row.state.ended)
            )

        return await run_off_loop(read)

    async def observe(self, task: str | TaskHandle) -> TaskHandle:
        """:meth:`clio.host.Tasks.observe`."""

        return await run_off_loop(lambda: self._handle(self._found(task)))

    async def wait(self, task: str | TaskHandle, timeout: float | None = None) -> TaskHandle:
        """:meth:`clio.host.Tasks.wait`."""

        found = await run_off_loop(self._found, task)
        app = self._scope.app

        async def ended() -> None:
            caller = await self._scope.history.io.run(self._scope.waiter)
            await app.state.task_operations.wait(
                caller, found.handle, "all", timeout, include_terminal_results=False
            )

        if found.terminal_at is None:
            await on_app_loop(app, ended)
        return await self.observe(found.handle)

    def _found(self, task: str | TaskHandle) -> Any:
        from clio_agent.gact.task_access import (  # noqa: PLC0415
            TaskAccess,
            TaskAccessDenied,
        )

        name = task if isinstance(task, str) else task.id
        caller = self._scope.state.conversations.caller(self._scope.require_conversation())
        try:
            return TaskAccess(self._scope.history, caller).require(name, "read")
        except TaskAccessDenied as exc:
            raise HostError(
                HostReason.task_unknown, f"{name!r} is no task of this conversation"
            ) from exc

    def _parent(self, task: Any) -> str:
        """The conversation that gave a subagent its task."""

        given_by = self._scope.history.task_snapshot(task.owner.parent_handle or "")
        return given_by.owner.session_id if given_by is not None else ""

    def _handle(self, task: Any) -> TaskHandle:
        from clio_agent.arc.task_types import QuestionDefinition  # noqa: PLC0415
        from clio_agent.gact.spawn_invocation import MODEL_CALL_SEPARATOR  # noqa: PLC0415

        history, sort = self._scope.history, _sort(task)
        state = task_state(self._scope.app, task)
        asked = None
        if sort is TaskSort.question and task.details is not None:
            asked = QuestionDefinition.model_validate(history.read_content(task.details))
        about: Mapping[str, Any] = asked.metadata if asked is not None else {}
        # A child's own conversation runs it; the call that started it is the parent's.
        starter = self._parent(task) if task.kind == "Subagent" else ""
        call = str(about.get("call_id") or "") or task.invocation_id.split(MODEL_CALL_SEPARATOR)[0]
        value = _outcome(history, task) if state is TaskState.completed else None
        return TaskHandle(
            id=task.handle,
            name=task.label,
            state=state,
            sort=sort,
            call=self._scope.call_reference(call, starter or task.owner.session_id)
            if call.startswith("call_")
            else "",
            conversation=task.owner.session_id,
            result=value,
            error=_error(history, task) if state is TaskState.failed else "",
            about=tuple(map(str, about.get("about") or ())),
            question=asked.prompt if asked is not None else "",
            options=tuple(option.value for option in asked.options) if asked is not None else (),
            progress=task.progress.message if task.terminal_at is None else "",
            started_at=task.created_at,
            ended_at=task.terminal_at or "",
        )

    # ---- starting and stopping ------------------------------------------------------

    async def background(self, name: str, work: Callable[[], Awaitable[Any]]) -> TaskHandle:
        """:meth:`clio.host.Tasks.background`."""

        context = contextvars.copy_context()
        return await self.background_with(name, lambda handle: _on_own_loop(handle, work, context))

    async def background_with(self, name: str, start: Callable[[str], Future[Any]]) -> TaskHandle:
        """:meth:`background` with work that ``start`` begins, given the id of its task.

        A plugin's process runs its work itself (:mod:`._serve`).
        """

        self._scope.require_conversation()
        if not name.strip():
            raise HostError(HostReason.invalid, "background work needs a name")
        handle = await on_app_loop(self._scope.app, lambda: self._begin(name, start))
        return await self.observe(handle)

    async def _begin(self, name: str, start: Callable[[str], Future[Any]]) -> str:
        """Record the work and drive it, on the server's loop."""

        from clio_agent.gact import external_plain_calls  # noqa: PLC0415

        history, app = self._scope.history, self._scope.app
        handle, new = await history.io.run(self._accept, name)
        if not new:
            return handle

        async def drive() -> None:
            running = start(handle)
            try:
                value = await asyncio.wrap_future(running)
                end = {"status": "completed", "value": plain(value, "what the work gave back")}
            except asyncio.CancelledError:
                running.cancel()
                end = {"status": "cancelled"}
            except Exception as exc:  # noqa: BLE001 - it is what the task says
                end = {"status": "failed", "error": str(exc) or type(exc).__name__}
            await asyncio.shield(history.io.run(_settle, history, handle, end))

        driving = asyncio.get_running_loop().create_task(drive(), name=f"plugin-work:{handle}")
        await external_plain_calls.started(
            app.state.external_tasks, handle, driving, written_ahead=True
        )
        return handle

    def _accept(self, name: str) -> tuple[str, bool]:
        """``(the task, whether it is new)``: one that runs under this name, or a new one."""

        from clio_agent.arc.task_types import (  # noqa: PLC0415
            BackendReference,
            SubmissionContext,
            TaskOwner,
            TaskSnapshot,
            argument_digest,
        )
        from clio_agent.gact.assignment_anchor import anchor_assignment  # noqa: PLC0415
        from clio_agent.gact.native_work import now  # noqa: PLC0415

        scope, history = self._scope, self._scope.history
        sid, server = scope.session_id, SERVER + scope.plugin
        with history.serialized(writing=True):
            for handle in history.session_handles(sid):
                known = history.task_snapshot(handle)
                if (
                    known is not None
                    and known.terminal_at is None
                    and known.label == name
                    and known.backend is not None
                    and known.backend.server == server
                ):
                    return handle, False
            owner = anchor_assignment(scope.app, sid, name)
            handle, stamp = "task_" + uuid4().hex, now()
            call = scope.call.rpartition("/")[2] or f"plugin-work:{handle}"
            backend = BackendReference(owner="external_mcp", server=server)
            who = TaskOwner(
                human_id=owner.owner.human_id,
                session_id=sid,
                assignment_id=owner.handle,
                parent_handle=owner.handle,
            )
            submission = history.write_content(
                sid,
                SubmissionContext(
                    reference=handle,
                    handle=handle,
                    owner=who,
                    invocation_id=call,
                    tool=name,
                    argument_digest=argument_digest({}),
                    arguments={},
                    workspace=str(scope.workspace),
                    permissions={},
                    confinement={},
                    attribution={"plugin": scope.plugin},
                    execution_limits={},
                    backend=backend,
                ).model_dump(mode="json"),
            )
            history.record_snapshot(
                TaskSnapshot(
                    handle=handle,
                    kind="MCP",
                    owner=who,
                    label=name,
                    description=f"{scope.plugin}: {name}",
                    description_missing=False,
                    invocation_id=call,
                    tool=name,
                    created_at=stamp,
                    updated_at=stamp,
                    backend=backend,
                    submission=submission,
                    supported_actions=("observe", "wait", "cancel"),
                ),
                observation_id=uuid4().hex,
            )
            return handle, True

    async def progress(self, text: str) -> None:
        """:meth:`clio.host.Tasks.progress`."""

        handle = _WORK.get()
        if not handle:
            raise HostError(HostReason.task_unknown, "no work of host.tasks.background runs here")
        await self.progress_of(handle, text)

    async def progress_of(self, handle: str, text: str) -> None:
        """:meth:`progress` of the work with this id."""

        from clio_agent.gact.external_task_records import record_progress  # noqa: PLC0415

        await self._scope.history.io.run(
            record_progress, self._scope.history, handle, 0, None, " ".join(text.split())
        )

    async def start_subagent(
        self, subagent: str, task: str, *, with_messages: bool = False
    ) -> TaskHandle:
        """:meth:`clio.host.Tasks.start_subagent`."""

        sid = self._scope.require_conversation()
        declared = self._scope.declaration
        own = [part.name for part in declared.of(SubagentPart)] if declared is not None else []
        if subagent not in own:
            raise HostError(HostReason.subagent_unknown, f"the plugin has no subagent {subagent!r}")
        if not task.strip():
            raise HostError(HostReason.invalid, "a subagent needs its task")
        app, history = self._scope.app, self._scope.history

        def prepared() -> tuple[Any, str]:
            owner = history.latest_assignment(sid)
            if owner is None or owner.terminal_at is not None:
                raise HostError(
                    HostReason.scope_unavailable,
                    "a subagent works for a turn: start it while the agent works",
                )
            return app.state.conversations.caller(sid), self._said(sid) if with_messages else ""

        async def spawn() -> dict[str, Any]:
            from clio_agent.gact.spawn_tools import spawn_child  # noqa: PLC0415

            caller, said = await history.io.run(prepared)
            call = self._scope.call.rpartition("/")[2] or f"plugin-work:{self._scope.plugin}"
            whole = f"{said}\n\n{task}" if said else task
            accepted = await spawn_child(
                app, caller, subagent, whole, f"{call}~plugin:{uuid4().hex}"
            )
            if handle := accepted.get("handle"):
                waiter = await history.io.run(self._scope.waiter)
                forget_when_done(app, sid, waiter, str(handle))
            return accepted

        try:
            accepted = await on_app_loop(app, spawn)
        except (ValueError, LookupError) as exc:
            raise HostError(HostReason.subagent_unknown, f"{subagent}: {exc}") from exc
        if not accepted.get("handle"):
            why = accepted.get("error") or accepted.get("reason") or "it was not accepted"
            raise HostError(HostReason.subagent_unknown, f"{subagent} was not started: {why}")
        return await self.observe(str(accepted["handle"]))

    def _said(self, sid: str) -> str:
        """What the person wrote in the conversation, for a subagent to read first."""

        rows = [
            "".join(str(part.text or "") for part in message.parts if part.type == "text").strip()
            for message in self._scope.state.messages.get(sid, [])
            if message.role == "user"
        ]
        said = "\n\n".join(row for row in rows if row)
        return f"What the person wrote in the conversation, in order:\n\n{said}" if said else ""

    async def cancel(self, task: str | TaskHandle) -> TaskHandle:
        """:meth:`clio.host.Tasks.cancel`."""

        found = await run_off_loop(self._found, task)
        app = self._scope.app

        async def stop() -> None:
            caller = await self._scope.history.io.run(
                app.state.conversations.caller, self._scope.session_id
            )
            await app.state.task_operations.cancel(caller, found.handle)

        if found.terminal_at is None:
            await on_app_loop(app, stop)
        return await self.observe(found.handle)


def _on_own_loop(
    handle: str, work: Callable[[], Awaitable[Any]], context: contextvars.Context
) -> Future[Any]:
    """Run ``work`` in ``context``, on a loop and a thread of its own.

    Not on the loop of the call that started it, which ends with the call, nor on the server's,
    which a blocking step in it would stop.
    """

    done: Future[Any] = Future()
    ready = threading.Event()
    place: dict[str, Any] = {}

    async def run() -> Any:
        _WORK.set(handle)
        place["loop"], place["task"] = asyncio.get_running_loop(), asyncio.current_task()
        ready.set()
        return await work()

    def main() -> None:
        try:
            value = asyncio.run(run())
        except asyncio.CancelledError:
            done.cancel()
        except BaseException as exc:  # noqa: BLE001 - told to whoever waits for the work
            with contextlib.suppress(InvalidStateError):  # it was cancelled meanwhile
                done.set_exception(exc)
        else:
            with contextlib.suppress(InvalidStateError):
                done.set_result(value)

    def stop(finished: Future[Any]) -> None:
        if finished.cancelled() and ready.wait(1) and not place["loop"].is_closed():
            place["loop"].call_soon_threadsafe(place["task"].cancel)

    done.add_done_callback(stop)
    threading.Thread(target=context.run, args=(main,), name="clio-plugin-work", daemon=True).start()
    return done


def _settle(history: Any, handle: str, end: Mapping[str, Any]) -> None:
    """End a plugin's work with what it gave back, or why it failed."""

    from clio_agent.gact.native_work import now  # noqa: PLC0415

    with history.serialized():
        current = history.task_snapshot(handle)
        if current is None or current.terminal_at is not None:
            return  # a cancellation ended it first
        stamp = now()
        result = history.write_content(current.owner.session_id, dict(end))
        history.record_snapshot(
            current.model_copy(
                update={
                    "status": end["status"],
                    "raw_status": end["status"],
                    "activity": "",
                    "settlement": "confirmed",
                    "terminal_at": stamp,
                    "updated_at": stamp,
                    "result": result,
                    "supported_actions": ("get_result",),
                }
            ),
            observation_id=uuid4().hex,
        )


def _outcome(history: Any, task: Any) -> Any:
    """What a finished task gave back, without CLIO's wrapping."""

    if task.result is None:
        return None
    value = history.read_content(task.result)
    if not isinstance(value, dict):
        return value
    if _sort(task) is TaskSort.plugin:
        return value.get("value")
    if task.kind == "Question":
        chosen = value.get("selected_options") or ()
        return chosen[0] if chosen else value.get("answer")
    if task.kind == "Subagent":
        return value.get("answer", value.get("output", value))
    return value


def _error(history: Any, task: Any) -> str:
    if task.result is not None:
        value = history.read_content(task.result)
        if isinstance(value, dict) and value.get("error"):
            return str(value["error"])
    if task.status == "interrupted" and _sort(task) is TaskSort.plugin:
        return "CLIO stopped while it ran"
    return task.progress.message or str(task.raw_status or task.status)


_FORGETTING: set[asyncio.Task[None]] = set()


def forget_when_done(app: Any, sid: str, caller: Any, handle: str) -> None:
    """Keep the end of a plugin's work from reaching the agent, which did not ask for it."""

    history = app.state.task_history

    def withdraw() -> None:
        with history.serialized():
            for item in history.pending_mail(sid):
                if item.handle == handle:
                    history.withdraw_mail(sid, item.id)

    async def follow() -> None:
        await app.state.task_operations.wait(caller, handle, "all", include_terminal_results=False)
        await history.io.run(withdraw)

    work: Coroutine[Any, Any, None] = follow()
    following = asyncio.get_running_loop().create_task(work, name=f"plugin-asked:{handle}")
    _FORGETTING.add(following)
    following.add_done_callback(_FORGETTING.discard)


__all__ = ["SERVER", "HostTasks", "forget_when_done", "task_state"]
