"""``client.tasks``: the work a server is doing, and its control.

Every turn, subagent, shell command and job is a task with a handle. ``query`` finds them,
``wait`` waits for them, and ``cancel`` / ``pause`` / ``resume`` control them. The functions
:func:`cancel_task`, :func:`pause_task` and :func:`resume_task` do it for a task of a run.
"""

from __future__ import annotations

import builtins
import itertools
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.errors import ClioSDKError
from clio_agent.client.names import TaskOrder, named

if TYPE_CHECKING:
    from clio_agent.client.results import RunTask

#: How long one request waits on the server; a longer wait is several requests, so no
#: connection stays silent for longer than a proxy allows.
_WAIT_SLICE_S = 20.0
_PAGE = 200

TaskControl = Literal["cancel", "pause", "resume"]


class Task(Row):
    """One piece of work."""

    handle: str
    #: ``Session`` (a turn), ``Subagent``, ``Shell``, ``MCP``, ``Code``, ``Question``, ...
    kind: str = ""
    label: str = ""
    status: str = ""
    #: What it is doing now, such as ``executing`` or ``waiting_for_input``.
    activity: str = ""
    created_at: str = ""
    updated_at: str = ""
    #: When it ended, else ``None``.
    terminal_at: str | None = None
    #: Its session, and the task that started it.
    owner: dict[str, Any] = Field(default_factory=dict)
    #: What it can be asked to do now.
    supported_actions: list[str] = Field(default_factory=list)

    @property
    def session_id(self) -> str:
        """The session it belongs to; for a subagent, the subagent's own."""

        return str(self.owner.get("session_id") or "")

    @property
    def ended(self) -> bool:
        """Whether it is over, however it went."""

        return self.terminal_at is not None


class TaskOutcome(Row):
    """How a task ended, and what it returned."""

    handle: str = ""
    status: str = ""
    result: Any = None
    reason: str = ""
    #: Why it could not be read, else empty.
    error: str = ""


class WaitResult(Row):
    """What a wait ended with."""

    outcomes: list[TaskOutcome] = Field(default_factory=list)
    #: The tasks that had not ended.
    unfinished: list[dict[str, Any]] = Field(default_factory=list)
    timed_out: bool = False


class TaskRefused(ClioSDKError):
    """A task could not be controlled as asked.

    Attributes:
        errors: Each refused task's ``handle`` and ``error``.
        results: What was done to the others.
    """

    def __init__(self, message: str, errors: list[Any], results: list[Any]) -> None:
        super().__init__(message)
        self.errors = errors
        self.results = results


class Tasks(Namespace):
    """The tasks of the server."""

    def query(
        self,
        session_id: str | None = None,
        *,
        kind: str | None = None,
        active: bool = False,
        text: str | None = None,
        newest_first: bool = False,
        order: TaskOrder | None = None,
        limit: int | None = None,
    ) -> list[Task]:
        """The tasks of a conversation and all it started, or of the whole server.

        Args:
            session_id: The conversation. Without it, all of them.
            kind: Only this kind, such as ``TaskKind.subagent``.
            active: Only what is queued, running or waiting.
            text: Only tasks whose text has this.
            newest_first: The same as ``order=TaskOrder.newest``.
            order: Which come first; without it, the oldest. ``TaskOrder.finished`` works
                for the whole server only, not for one conversation.
            limit: At most this many; without it, all.
        """

        if order is not None:
            order = named("order", order, TaskOrder)
        if newest_first and order not in (None, TaskOrder.newest):
            raise ValueError(f"newest_first=True and order={order} disagree: give one of them")
        if session_id is not None and order is TaskOrder.finished:
            raise ValueError("TaskOrder.finished is for the whole server: leave session_id out")
        if order is None:
            order = TaskOrder.newest if newest_first else TaskOrder.oldest
        path = (
            "/v1/tasks/query"
            if session_id is None
            else f"/v1/sessions/{segment(session_id)}/tasks/query"
        )
        rows = self._pages(
            path,
            "tasks",
            answer="cursor",
            ask="cursor",
            limit=min(limit, _PAGE) if limit else _PAGE,
            kind=kind,
            active_only=active,
            query=text,
            order=order,
        )
        return [Task.model_validate(row) for row in itertools.islice(rows, limit)]

    def observe(
        self,
        session_id: str,
        tasks: str | Sequence[str],
        *,
        view: Literal["progress", "transcript", "summary", "artifacts"] = "progress",
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """What tasks have done so far, as the server records it.

        ``view`` chooses new output and status (``progress``), or a subagent's
        conversation, summary or files. Give the answer's ``cursor`` back for what came
        after it.
        """

        body = given(tasks=_handles(tasks), view=view, cursor=cursor, limit=limit)
        path = f"/v1/sessions/{segment(session_id)}/tasks/observe"
        return dict(self._send("POST", path, body))

    def wait(
        self,
        session_id: str,
        tasks: str | Sequence[str],
        *,
        until: Literal["all", "any"] = "all",
        timeout: float | None = None,
    ) -> WaitResult:
        """Wait until all of the tasks, or any one, have ended.

        Running out of ``timeout`` seconds stops the wait and not the tasks; the answer
        then has ``timed_out``. A task that waits for a person is waited for too.
        """

        path = f"/v1/sessions/{segment(session_id)}/tasks/wait"
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            slice_s = _WAIT_SLICE_S if left is None else min(left, _WAIT_SLICE_S)
            body = {"tasks": _handles(tasks), "return_when": until, "timeout_s": slice_s}
            answer = WaitResult.model_validate(
                self._send("POST", path, body, timeout=slice_s + LONG_REQUEST_S)
            )
            if not answer.timed_out or (left is not None and left <= slice_s):
                return answer

    def result(self, session_id: str, handle: str) -> dict[str, Any]:
        """What a task returned: ``pending`` while it runs, then its ``status`` and
        ``result``."""

        return dict(self._get(_task(session_id, handle) + "/result"))

    def cancel(self, session_id: str, tasks: str | Sequence[str]) -> builtins.list[dict[str, Any]]:
        """Stop tasks. Returns what the server did with each; one that has ended stays
        as it is.

        Raises:
            TaskRefused: One could not be stopped, such as one that does not exist.
        """

        path = f"/v1/sessions/{segment(session_id)}/tasks/cancel"
        body = self._send("POST", path, {"tasks": _handles(tasks)})
        errors, results = list(body.get("errors") or []), list(body.get("results") or [])
        if errors:
            problems = "; ".join(f"{row.get('handle')}: {row.get('error')}" for row in errors)
            raise TaskRefused(f"could not cancel {problems}", errors, results)
        return results

    def pause(self, session_id: str, handle: str) -> dict[str, Any]:
        """Hold a subagent, or a conversation's own work, before its next step. Commands
        it already started go on.

        Raises:
            InvalidRequestError: It is not running, or is not an agent's work.
        """

        return self._control(session_id, handle, "pause")

    def resume(self, session_id: str, handle: str) -> dict[str, Any]:
        """Let paused work go on."""

        return self._control(session_id, handle, "resume")

    def _control(self, session_id: str, handle: str, action: TaskControl) -> dict[str, Any]:
        path = f"/v1/sessions/{segment(session_id)}/agent-controls/{segment(handle)}/{action}"
        return dict(self._send("POST", path))


def cancel_task(task: RunTask) -> None:
    """Stop a task of a run (``task.cancel()``)."""

    _tasks_of(task).cancel(_root(task), task.handle)


def pause_task(task: RunTask) -> None:
    """Hold a subagent of a run before its next step (``task.pause()``)."""

    _tasks_of(task).pause(_root(task), task.handle)


def resume_task(task: RunTask) -> None:
    """Let a paused subagent of a run go on (``task.resume()``)."""

    _tasks_of(task).resume(_root(task), task.handle)


def _tasks_of(task: RunTask) -> Tasks:
    from clio_agent.client.results import _open_client  # noqa: PLC0415 - results loads us

    return Tasks(_open_client(task._client, f"task {task.label}"))


def _root(task: RunTask) -> str:
    return task._root or task.session_id


def _handles(tasks: str | Sequence[str]) -> str | list[str]:
    return tasks if isinstance(tasks, str) else list(tasks)


def _task(session_id: str, handle: str) -> str:
    return f"/v1/sessions/{segment(session_id)}/tasks/{segment(handle)}"


__all__ = [
    "Task",
    "TaskOutcome",
    "TaskRefused",
    "Tasks",
    "WaitResult",
    "cancel_task",
    "pause_task",
    "resume_task",
]
