"""Shared reads, mixed waits and controls over the single Core task representation."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from typing import Any

from clio_agent.arc.task_types import CoordinationRight, TaskSnapshot, TaskSubscription
from clio_agent.gact.assignment_input import (
    AWAITING_INPUT,
    STOPPED,
    awaiting_input_outcome,
    waiting_for_input,
)
from clio_agent.gact.assignment_report import (
    active_assignment_result,
    assignment_report,
    reports_work,
)
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.relay_job_runs import split_relay_job_run_handle
from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller
from clio_agent.gact.task_cursors import decode_cursor as _decode
from clio_agent.gact.task_cursors import encode_cursor as _cursor
from clio_agent.gact.task_forks import family_members
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.task_observations import (
    pattern_text,
    read_observations,
    resolve_observed_target,
)
from clio_agent.gact.task_publication import (
    kept_refusals,
    publish_task_notice,
    task_owner_recipient,
)
from clio_agent.gact.task_queries import query_tasks
from clio_agent.gact.task_result_content import committed_evidence, read_cursor, result_page
from clio_agent.gact.task_result_spill import save_task_result
from clio_agent.gact.tool_observation import CollectedTaskResult
from clio_agent.runtime.commitment_activity import track

CancelOwner = Callable[[TaskSnapshot, TaskCaller], Awaitable[dict[str, Any]]]


logger = logging.getLogger(__name__)


def _handles(tasks: str | list[str]) -> tuple[str, ...]:
    values = [tasks] if isinstance(tasks, str) else tasks
    if isinstance(tasks, str) and tasks.lstrip().startswith("["):
        # Format-only repair: a handle list a model wrote as one JSON string.
        try:
            parsed = json.loads(tasks)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            logger.info("Task handles reason=handle_list_json_string count=%d", len(parsed))
            values = parsed
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(item, str) or not item for item in values)
    ):
        raise ValueError("tasks must be a handle or nonempty handle list")
    return tuple(dict.fromkeys(values))


def _timeout(value: float | None) -> float | None:
    if value is not None and (not math.isfinite(value) or value < 0):
        raise ValueError("timeout_s must be finite and nonnegative")
    return value


def unfinished_state(task: TaskSnapshot) -> dict[str, Any]:
    """An unfinished member as its own record observes it: running, queued or submitting.

    Observe-level fields only, so any waiter allowed to wait on the task may see them.
    """
    state: dict[str, Any] = {"handle": task.handle, "status": task.status}
    if task.activity:
        state["activity"] = task.activity
    return state


def _unfinished_row(task: TaskSnapshot, left_open: dict[str, Any]) -> dict[str, Any]:
    """``unfinished_state``, marked when the child yielded with nothing to wake it.

    Such a child is ``waiting`` ``awaiting_input`` and carries its last report as
    ``last_report`` when the waiter may read its result.
    """
    state = unfinished_state(task)
    if task.handle in left_open:
        state["waiting"] = AWAITING_INPUT
        if left_open[task.handle] is not None:
            state["last_report"] = left_open[task.handle]
    return state


def _wait_value(
    outcomes: list[dict[str, Any]],
    unfinished: list[dict[str, Any]],
    *,
    timed_out: bool,
    interrupted: str = "",
    awaiting: list[str] | None = None,
) -> CollectedTaskResult:
    """Carry each disclosed wait outcome's permission to recipient-input commitment.

    ``awaiting`` names the unfinished tasks that asked a question and wait for its answer
    (MCP ``input_required``), so a returned wait does not report them as plain running.
    """
    rows = [row for row in outcomes if row.get("handle") and not row.get("error")]
    reads = {row["handle"] for row in rows if row.get("pending") is False}
    unfinished_handles = {row["handle"] for row in unfinished}
    observations = {row["handle"] for row in rows} | unfinished_handles
    value: dict[str, Any] = {
        "outcomes": outcomes,
        "unfinished": unfinished,
        "timed_out": timed_out,
    }
    if waiting := [handle for handle in awaiting or () if handle in unfinished_handles]:
        value["awaiting_input"] = waiting
    if interrupted:
        value["interrupted"] = interrupted
    return CollectedTaskResult(
        value,
        (),
        tuple(sorted(reads)),
        observe_handles=tuple(sorted(observations - reads)),
    )


class TaskOperations:
    """Common controls delegate execution; no task is driven or scheduled here."""

    def __init__(
        self,
        history: TaskHistory,
        cancel_owner: CancelOwner,
        *,
        refresh_owner: Callable[[TaskSnapshot], None] | None = None,
        app: Any = None,
    ) -> None:
        self.history, self.cancel_owner = history, cancel_owner
        self.refresh_owner = refresh_owner
        self.app = app

    query = query_tasks

    def _check_past_session_search(self, caller: TaskCaller) -> None:
        """Text search across other conversations follows the past-session switches."""
        if self.app is None or not caller.session_id:
            return
        from clio_agent.gact.memory.policy import (  # noqa: PLC0415
            PastSessionSearchWithheld,
            past_session_search_reason,
        )

        if reason := past_session_search_reason(self.app, caller.session_id):
            raise PastSessionSearchWithheld(reason)

    def _matches_text(
        self,
        caller: TaskCaller,
        task: TaskSnapshot,
        query: str | None,
        *,
        message_after: datetime | None = None,
        message_before: datetime | None = None,
    ) -> bool:
        """Search only readable task content through the existing conversation source."""
        if self.app is None or "read" not in TaskAccess(self.history, caller).rights(task):
            return False
        from clio_agent.gact.task_transcripts import matches_task_text

        return matches_task_text(
            self.app,
            caller,
            task,
            query,
            message_after=message_after,
            message_before=message_before,
        )

    def result(
        self,
        caller: TaskCaller,
        handle: str,
        cursor: str | None = None,
        select: list[str] | None = None,
        *,
        report: bool = False,
    ) -> dict[str, Any]:
        """Read immutable result content outside the writer lock, then recheck disclosure.

        ``report`` reads a finished child agent's result as its report, without its work
        record (:mod:`clio_agent.gact.assignment_report`); a selection or cursor reads
        the active work record, excluding calls discarded by rewind. If Undo changes
        the parent's retained turns during a read, the caller must restart the read.
        Oversized results also check their source branch before publishing files.
        """
        value = self._read_result(caller, handle, cursor, select, report)
        self._require_retained(value["handle"], self._rollback_discarded())
        if value.get("result_kind") == "shared_evidence":
            pin = committed_evidence(self.history, caller, value["handle"])
            if value.get("result_reference") != pin.result.model_dump(mode="json"):
                raise TaskAccessDenied("The exact delegated result is unavailable")
        else:
            TaskAccess(self.history, caller).require(value["handle"], "read")
        return value

    def _require_retained(
        self, handle: str, is_discarded: Callable[[TaskSnapshot], bool] | None
    ) -> None:
        """Apply the same source-task rollback check before reading, publishing and returning."""
        if is_discarded is not None:
            snap = self.history.task_snapshot(handle)
            if snap is not None and is_discarded(snap):
                raise TaskAccessDenied("Task is unavailable")

    def _rollback_discarded(self) -> Callable[[TaskSnapshot], bool] | None:
        """Return a scoped rollback discard predicate for live task reads/observations."""
        if self.app is None:
            return None
        from clio_agent.gact.session_export_active import TaskRollbackFilter  # noqa: PLC0415

        return TaskRollbackFilter(self.app, self.history).is_discarded

    def _read_result(
        self,
        caller: TaskCaller,
        handle: str,
        cursor: str | None,
        select: list[str] | None,
        report: bool = False,
    ) -> dict[str, Any]:
        """Capture a retained reference and read its bounded page without serializing writers."""
        canonical = self.history.resolve_handle(handle) or handle
        self._require_retained(canonical, self._rollback_discarded())
        position = read_cursor(cursor, caller, canonical) if cursor is not None else {}
        current = None
        if position.get("mode") != "shared_evidence":
            try:
                current = TaskAccess(self.history, caller).require(handle, "read")
            except TaskAccessDenied:
                if position:
                    raise  # A task-result continuation cannot silently change read mode.
        if current is None:
            pin = committed_evidence(self.history, caller, canonical)
            source_task = self.history.task_snapshot(pin.handle)
            return {
                "result_kind": "shared_evidence",
                "handle": pin.handle,
                "status": pin.status,
                "pending": False,
                "source_owner": pin.owner.model_dump(mode="json"),
                "terminal_at": pin.terminal_at,
                "description": pin.description,
                "description_missing": pin.description_missing,
                "partial": pin.partial,
                **result_page(
                    self.history,
                    caller,
                    pin.handle,
                    pin.result,
                    "shared_evidence",
                    position,
                    select,
                    self._saver(caller, pin.handle),
                    (
                        (lambda value: active_assignment_result(value, source_task, app=self.app))
                        if source_task is not None and reports_work(source_task)
                        else None
                    ),
                ),
            }
        recheck_turns: Callable[[], None] | None = None
        if current.turn > 1 and current.terminal_at and self.app is not None:
            from clio_agent.gact.assignment_rewind import retained_result
            from clio_agent.gact.session_export_active import TaskRollbackFilter

            source = current
            discarded = TaskRollbackFilter(self.app, self.history).discarded_follow_ups(
                source, caller.session_id
            )
            current = retained_result(self.history, source, discarded)

            def check_history() -> None:
                # The projected turn may be older than the handle's last admission.
                live = TaskRollbackFilter(self.app, self.history)
                if live.is_discarded(source) or (
                    live.discarded_follow_ups(source, caller.session_id) != discarded
                ):
                    raise TaskAccessDenied("Task result history changed; restart this read")

            recheck_turns = check_history
        result: dict[str, Any] = {
            "handle": current.handle,
            "status": current.status,
            "pending": current.terminal_at is None,
            "settlement": current.settlement,
        }
        if current.status in {"failed", "task_state_uncertain"}:
            result["reason"] = current.progress.message
        if current.terminal_at is None or current.result is None:
            # No result content carries the refusals yet (a settled reply embeds them).
            result.update(kept_refusals(self.history, current))
        if current.terminal_at is None:
            if current.backend_observation is not None and current.raw_status in {
                "completed",
                "failed",
                "cancelled",
                "inline",
            }:
                result.update(
                    result_page(
                        self.history,
                        caller,
                        current.handle,
                        current.backend_observation,
                        "task_result",
                        position,
                        select,
                        self._saver(caller, current.handle),
                    )
                )
                result.update(
                    result_kind="backend_evidence",
                    raw_status=current.raw_status,
                    evidence_is_final=False,
                )
            return result
        if current.result is None:
            if recheck_turns is not None:
                recheck_turns()
            result["result"] = None
            return result

        save = self._saver(caller, current.handle, before_save=recheck_turns)

        def project(value: Any) -> Any:
            if report and save is not None and select is None and not position:
                return assignment_report(value, current, session_id=caller.session_id, app=self.app)
            return active_assignment_result(value, current, app=self.app)

        result.update(
            result_page(
                self.history,
                caller,
                current.handle,
                current.result,
                "task_result",
                position,
                select,
                save,
                project if reports_work(current) else None,
            )
        )
        if recheck_turns is not None:
            recheck_turns()
        return result

    def _saver(
        self, caller: TaskCaller, handle: str, *, before_save: Callable[[], None] | None = None
    ) -> Callable[[Any, str], dict[str, Any]] | None:
        """Save a result too big to return whole into the caller's session (#1844)."""
        if self.app is None:
            return None
        app = self.app

        @contextmanager
        def publication() -> Iterator[None]:
            from clio_agent.gact.session_export_active import TaskRollbackFilter

            sessions = app.state.sessions
            live = TaskRollbackFilter(app, self.history)
            self._require_retained(handle, live.is_discarded)
            stamps = live.checked_stamps()
            if before_save is not None:
                if caller.session_id not in stamps:
                    stamps[caller.session_id] = sessions.rollback_stamp(caller.session_id)
                before_save()
            # Shared evidence can be read outside the source tree. Guard the
            # sessions that actually decided visibility, in a stable order.
            with ExitStack() as guards:
                for sid in sorted(stamps):
                    guards.enter_context(sessions.rollback_guard(sid))
                if any(sessions.rollback_stamp(sid) != stamp for sid, stamp in stamps.items()):
                    raise TaskAccessDenied("Task result history changed; restart this read")
                yield

        def save(value: Any, encoded: str) -> dict[str, Any]:
            if before_save is not None:
                before_save()
            return save_task_result(
                app, caller.session_id, handle, value, encoded, publication=publication()
            )

        return save

    async def wait(
        self,
        caller: TaskCaller,
        tasks: str | list[str],
        return_when: str = "all",
        timeout_s: float | None = None,
        *,
        settle_awaiting_input: bool = False,
        interrupt_on_mail: bool = False,
        report: bool = False,
        settle_stopped: bool = False,
        include_terminal_results: bool = True,
    ) -> dict[str, Any]:
        """Await mixed owner observations; timeout/cancellation never cancels a member.

        ``settle_awaiting_input`` (a flow's wait) settles a child that yielded, or whose
        turn stopped, with nothing left to wake it as ``awaiting_input`` or ``stopped``
        instead of waiting on it forever (:mod:`clio_agent.gact.assignment_input`).
        ``settle_stopped`` (an agent's wait) settles only the stopped child: a person's
        Stop on the child alone leaves its assignment open, and nothing else would end
        the parent's wait. The parent is told, and decides what follows. A yielded child
        stays open and the wait goes on (the person or a message may still answer it);
        whenever the wait returns with it unfinished, its row is marked ``waiting``
        ``awaiting_input`` with its last report (#1971).
        ``interrupt_on_mail`` returns a truthful snapshot when authorized
        coordination/input needs the caller. It never settles or consumes a task.
        ``report`` (an agent's wait) returns a finished child agent's report without its
        work record (:mod:`clio_agent.gact.assignment_report`).
        ``include_terminal_results=False`` observes terminal status without projecting
        or collecting results. MCP input reads the original typed reply itself.
        A member that has not finished is listed in ``unfinished`` with its own
        recorded ``status`` and ``activity``.
        """
        with track(timeout_s != 0, session_id=caller.session_id):
            if return_when not in {"all", "any"}:
                raise ValueError("return_when must be all or any")
            handles, timeout = (
                await self.history.io.run(self._canonical_observed, caller, _handles(tasks)),
                _timeout(timeout_s),
            )
            deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
            changed, loop = asyncio.Event(), asyncio.get_running_loop()
            # An agent's wait ends when its own conversation is stopped (the waited
            # tasks keep running): Stop retires the turn only once this call returns.
            # A cancellation is different: it cascades to the waited members, and the
            # caller (a flow above all) keeps waiting to observe them settle.
            own = (
                None
                if caller.human_action
                else await self.history.io.run(self.history.latest_assignment, caller.session_id)
            )

            def wake(_revision: int) -> None:
                loop.call_soon_threadsafe(changed.set)

            watched = handles + ((own.handle,) if own is not None else ())
            remove = self.history.listen(wake, handles=watched, recipient_session=caller.session_id)
            try:
                while True:
                    changed.clear()
                    # Reading a finished member's report must not occupy the FIFO writer.
                    # _outcomes serializes its final disclosure checks separately.
                    outcomes, unfinished, awaiting = await run_off_loop(
                        self._outcomes,
                        caller,
                        handles,
                        settle_awaiting_input,
                        wake,
                        report,
                        settle_stopped,
                        include_terminal_results,
                    )
                    pending = [row["handle"] for row in unfinished]
                    for handle in pending:
                        # A cancellation can end unconfirmed with no further history change.
                        if (job := self._cancellation_job(handle)) is not None:
                            job.get_loop().call_soon_threadsafe(
                                job.add_done_callback, lambda _job: wake(0)
                            )
                    if own is not None and await self.history.io.run(self._stopping, own.handle):
                        interrupted = "stopped"
                        break
                    uncertain = any(
                        item.get("status") == "task_state_uncertain" for item in outcomes
                    )
                    if not pending or uncertain or (return_when == "any" and outcomes):
                        return _wait_value(outcomes, unfinished, timed_out=False, awaiting=awaiting)
                    remaining = None if deadline is None else max(0.0, deadline - loop.time())
                    if remaining == 0:
                        return _wait_value(outcomes, unfinished, timed_out=True, awaiting=awaiting)
                    if interrupt_on_mail and await self.history.io.run(
                        self._has_interrupting_input, caller
                    ):
                        interrupted = "mail_received"
                        break
                    try:
                        await asyncio.wait_for(changed.wait(), remaining)
                    except TimeoutError:
                        interrupted = ""
                        break

                # A yield notice or Stop can arrive after the member read, while the
                # child is still retiring. Return the state after the interrupt.
                outcomes, unfinished, awaiting = await run_off_loop(
                    self._outcomes,
                    caller,
                    handles,
                    settle_awaiting_input,
                    None,
                    report,
                    settle_stopped,
                    include_terminal_results,
                )
                return _wait_value(
                    outcomes,
                    unfinished,
                    timed_out=not interrupted,
                    interrupted=interrupted,
                    awaiting=awaiting,
                )
            finally:
                remove()

    def _has_interrupting_input(self, caller: TaskCaller) -> bool:
        """Use the sole mailbox's authorization and delivery policy for addressed input."""
        owner = getattr(getattr(self.app, "state", None), "conversations", None)
        return bool(owner is not None and owner.mail.interrupting_input(caller))

    def assignment_stopped(self, handle: str) -> bool:
        """Whether assignment ``handle`` was stopped or has ended (a held call returns)."""
        return self._stopping(handle)

    def _stopping(self, handle: str) -> bool:
        """Whether the calling assignment was stopped (not cancelled) or has ended.

        A cancellation unwinds through ``stopping`` too, before its request is recorded.
        """
        current = self.history.task_snapshot(handle)
        if current is None:
            return False
        if current.terminal_at is not None:
            return True
        conversations = getattr(getattr(self.app, "state", None), "conversations", None)
        cancelling = (
            conversations.cancelling(current)
            if conversations is not None
            else current.cancellation_requested_at is not None
        )
        return current.activity == "stopping" and not cancelling

    def _cancellation_settling(self, current: TaskSnapshot) -> bool:
        """A cancellation still being confirmed is progress, not an uncertain state.

        Its job marks a member uncertain while descendants settle; the wait goes on
        until the job confirms the cancellation or records it as unconfirmed.
        """
        return self._cancellation_job(current.handle) is not None

    def _cancellation_job(self, handle: str) -> asyncio.Task[None] | None:
        conversations = getattr(getattr(self.app, "state", None), "conversations", None)
        return conversations.cancellation_job(handle) if conversations is not None else None

    def _observed_watch_handles(
        self, caller: TaskCaller, handles: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Include authorized parent handles for projected relay ``:job:`` observations."""
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            watched: list[str] = list(handles)
            for handle in handles:
                if split_relay_job_run_handle(handle) is None:
                    continue
                parent, _, _, projected = resolve_observed_target(access, handle)
                if projected and parent is not None:
                    watched.append(parent.handle)
            return tuple(dict.fromkeys(watched))

    def _canonical_observed(self, caller: TaskCaller, handles: tuple[str, ...]) -> tuple[str, ...]:
        """Authorize aliases before registering for canonical owner observations."""
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            resolved: list[str] = []
            for handle in handles:
                try:
                    resolved.append(access.require(handle, "observe").handle)
                except ValueError:
                    resolved.append(handle)  # Preserve an independent, non-disclosing outcome.
            return tuple(dict.fromkeys(resolved))

    def _outcomes(
        self,
        caller: TaskCaller,
        handles: tuple[str, ...],
        settle_awaiting_input: bool = False,
        wake: Callable[[int], None] | None = None,
        report: bool = False,
        settle_stopped: bool = False,
        include_terminal_results: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        outcomes: list[dict[str, Any]] = []
        pending: list[str] = []
        awaiting: list[str] = []
        left_open: dict[str, Any] = {}
        observed: dict[str, TaskSnapshot] = {}
        checks: dict[int, tuple[str, CoordinationRight]] = {}
        is_discarded = self._rollback_discarded()
        # Waiting on a handle waits on its forks too (task_forks): read again on every
        # pass, since a fork may be created while the wait is open.
        for handle in family_members(self.history, handles):
            access = TaskAccess(self.history, caller)
            try:
                current = access.require(handle, "observe")
                if is_discarded is not None and is_discarded(current):
                    raise TaskAccessDenied("Task is unavailable")
                own_active = (
                    not caller.human_action
                    and current.kind in {"Session", "Subagent"}
                    and current.owner.session_id == caller.session_id
                    and current.terminal_at is None
                )
                waiting = (
                    waiting_for_input(self.app, current)
                    if (settle_awaiting_input or settle_stopped)
                    and current.terminal_at is None
                    and not own_active
                    else ""
                )
                if waiting == AWAITING_INPUT and not settle_awaiting_input:
                    # An agent's wait keeps a yielded child open (its parent can message
                    # it) but marks it when nothing in CLIO will wake it (#1971).
                    waiting, idle = "", True
                else:
                    idle = False
                if own_active:
                    outcomes.append(
                        {"handle": current.handle, "error": "cannot_wait_for_own_active_assignment"}
                    )
                elif waiting in {AWAITING_INPUT, STOPPED}:
                    row = awaiting_input_outcome(self.app, current, waiting)
                    if report and reports_work(current):
                        row["result"] = assignment_report(
                            row["result"], current, session_id=caller.session_id, app=self.app
                        )
                    outcomes.append(row)
                elif current.terminal_at is None:
                    if waiting == "retiring" and wake is not None:
                        # No history change follows the release: look again once it lands.
                        sid = current.owner.session_id
                        self.app.state.conversations.runner.run_when_released(sid, lambda: wake(0))
                    pending.append(handle)
                    observed[handle] = current
                    if idle:
                        left_open[handle] = (
                            awaiting_input_outcome(self.app, current)["result"]
                            if "read" in access.rights(current)
                            else None
                        )
                        if report and reports_work(current):
                            left_open[handle] = assignment_report(
                                left_open[handle],
                                current,
                                session_id=caller.session_id,
                                app=self.app,
                            )
                    if (
                        current.status == "input_required"
                        or current.activity == "waiting_for_input"
                    ):
                        awaiting.append(handle)
                    if (
                        current.status == "task_state_uncertain"
                        or current.attention_episode is not None
                    ) and not self._cancellation_settling(current):
                        checks[len(outcomes)] = (handle, "observe")
                        outcomes.append({"handle": handle, "status": "task_state_uncertain"})
                elif not include_terminal_results:
                    checks[len(outcomes)] = (handle, "observe")
                    outcomes.append({"handle": current.handle, "status": current.status})
                elif "read" in access.rights(current):
                    value = self.result(caller, handle, report=report)
                    checks[len(outcomes)] = (handle, "read")
                    outcomes.append(value)
                else:
                    checks[len(outcomes)] = (handle, "observe")
                    outcomes.append(access.view(current))
            except TaskAccessDenied:
                outcomes.append({"handle": handle, "error": "task_unavailable"})
        # Another member's bounded Core read may have overlapped revocation.
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            for index, (handle, right) in checks.items():
                try:
                    access.require(handle, right)
                except TaskAccessDenied:
                    outcomes[index] = {"handle": handle, "error": "task_unavailable"}
                    pending = [item for item in pending if item != handle]
            for handle in tuple(pending):
                try:
                    access.require(handle, "observe")
                except TaskAccessDenied:
                    pending.remove(handle)
                    if not any(
                        row.get("handle") == handle and row.get("error") for row in outcomes
                    ):
                        outcomes.append({"handle": handle, "error": "task_unavailable"})
            for row in outcomes:
                member = self.history.task_snapshot(str(row.get("handle") or ""))
                if member is not None and member.fork_of and member.handle not in handles:
                    row["fork_of"] = member.fork_of
        return (
            outcomes,
            [_unfinished_row(observed[handle], left_open) for handle in pending],
            [handle for handle in awaiting if handle in pending],
        )

    async def observe(
        self,
        caller: TaskCaller,
        tasks: str | list[str],
        cursor: str | None = None,
        pattern: str | None = None,
        timeout_s: float | None = None,
        notify: bool | None = None,
        *,
        progress_every_s: float | None = None,
        row_limit: int | None = None,
        include_state: bool = False,
        view: str = "progress",
        history: str = "assignment",
        limit: int = 50,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        """Read available changes immediately, or explicitly await output/settlement."""
        if progress_every_s is not None and (notify is not True or progress_every_s <= 0):
            raise ValueError("progress_every_s needs notify=true and a positive number of seconds")
        if view != "progress":
            if self.app is None or pattern is not None or notify is not None:
                raise ValueError(
                    "Context views are immediate reads; use progress for patterns/subscriptions"
                )
            from clio_agent.gact.off_loop import join_off_loop
            from clio_agent.gact.task_transcripts import read_task_context

            return await join_off_loop(
                read_task_context,
                self.app,
                caller,
                _handles(tasks),
                view,
                history,
                cursor,
                limit,
                artifact_id,
            )
        with track(pattern is not None and timeout_s != 0, session_id=caller.session_id):
            handles = await self.history.io.run(self._canonical_observed, caller, _handles(tasks))
            watched = await self.history.io.run(self._observed_watch_handles, caller, handles)
            timeout, previous = _timeout(timeout_s), _decode(cursor)
            search_start = _cursor(previous) if previous else None
            scanned_pages = 0
            try:
                expression = re.compile(pattern) if pattern is not None else None
            except re.error as error:
                raise ValueError("Observation pattern is invalid") from error
            deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
            changed, loop = asyncio.Event(), asyncio.get_running_loop()

            def wake(revision: int) -> None:
                loop.call_soon_threadsafe(changed.set)

            remove = self.history.listen(wake, handles=watched, recipient_session=caller.session_id)
            try:
                initial: dict[str, Any] | None = await self.history.io.run(
                    self._observations,
                    caller,
                    handles,
                    previous,
                    row_limit,
                    include_state,
                    expression,
                )
                if self.refresh_owner is not None:
                    for handle in watched:
                        try:
                            task = await self.history.io.run(
                                TaskAccess(self.history, caller).require, handle, "observe"
                            )
                        except ValueError:
                            continue
                        if task.terminal_at is None and task.status == "task_state_uncertain":
                            self.refresh_owner(task)
                subscription_errors = []
                if notify is not None:
                    subscription_errors = await self.history.io.run(
                        self._subscribe, caller, handles, notify, progress_every_s
                    )
                while True:
                    if initial is not None:
                        result, initial = initial, None
                    else:
                        changed.clear()
                        result = await self.history.io.run(
                            self._observations,
                            caller,
                            handles,
                            previous,
                            row_limit,
                            include_state,
                            expression,
                        )
                    if expression is not None:
                        result.update(search_start_cursor=search_start, scanned_pages=scanned_pages)
                    if subscription_errors:
                        result["subscription_errors"] = subscription_errors
                    if (
                        expression is None
                        or result["any_settled"]
                        or any(
                            "pattern_match" in chunk
                            for row in result["tasks"]
                            for chunk in row.get("output", [])
                        )
                        or any(expression.search(pattern_text(row)) for row in result["tasks"])
                    ):
                        return result
                    remaining = None if deadline is None else max(0.0, deadline - loop.time())
                    if remaining == 0:
                        return {
                            **result,
                            "search_start_cursor": search_start,
                            "scanned_pages": scanned_pages,
                            "timed_out": True,
                        }
                    previous = _decode(result["cursor"])
                    if result["has_more"]:
                        scanned_pages += 1
                        await asyncio.sleep(0)  # Cancellation remains responsive while paging.
                        continue
                    try:
                        await asyncio.wait_for(changed.wait(), remaining)
                    except TimeoutError:
                        return {
                            **await self.history.io.run(
                                self._observations,
                                caller,
                                handles,
                                previous,
                                row_limit,
                                include_state,
                                expression,
                            ),
                            **(
                                {"subscription_errors": subscription_errors}
                                if subscription_errors
                                else {}
                            ),
                            "search_start_cursor": search_start,
                            "scanned_pages": scanned_pages,
                            "timed_out": True,
                        }
            finally:
                remove()

    def _observations(
        self,
        caller: TaskCaller,
        handles: tuple[str, ...],
        previous: dict[str, Any],
        row_limit: int | None = None,
        include_state: bool = False,
        pattern: re.Pattern[str] | None = None,
    ) -> dict[str, Any]:
        result = read_observations(
            self.history,
            caller,
            handles,
            previous,
            row_limit,
            include_state,
            pattern,
            app=self.app,
        )
        if self.app is not None and isinstance(result, dict):
            from clio_agent.gact.relay_run_views import view_evidence  # noqa: PLC0415

            # Frames can change even when the task cursor has not advanced.
            views_by_handle = {}
            access = TaskAccess(self.history, caller)
            is_discarded = self._rollback_discarded()
            for handle in handles:
                if evidence := view_evidence(self.app, handle):
                    current, _, readable, _ = resolve_observed_target(access, handle)
                    if (
                        readable
                        and current is not None
                        and (is_discarded is None or not is_discarded(current))
                    ):
                        views_by_handle[handle] = evidence
            if views_by_handle:
                result["views"] = views_by_handle
        return result

    def _subscribe(
        self,
        caller: TaskCaller,
        handles: tuple[str, ...],
        enabled: bool,
        progress_every_s: float | None = None,
    ) -> list[dict[str, str]]:
        errors: list[dict[str, str]] = []
        every = progress_every_s if enabled else None
        is_discarded = self._rollback_discarded()
        access = TaskAccess(self.history, caller)
        candidates: list[tuple[str, TaskSnapshot | None, bool, bool]] = []
        with self.history.serialized():
            for handle in handles:
                current, _, readable, projected = resolve_observed_target(access, handle)
                candidates.append((handle, current, readable, projected))
        discarded_handles = {
            handle
            for handle, current, _, _ in candidates
            if current is not None and is_discarded is not None and is_discarded(current)
        }
        with self.history.serialized():
            for handle in handles:
                if handle in discarded_handles:
                    errors.append({"handle": handle, "error": "task_unavailable"})
                    continue
                current, _, readable, projected = resolve_observed_target(access, handle)
                if current is None or not readable:
                    errors.append({"handle": handle, "error": "task_unavailable"})
                    continue
                if projected:
                    # A subscription changes mail for a whole task, not one scheduler job.
                    errors.append(
                        {
                            "handle": handle,
                            "error": "subscription_requires_parent",
                            "parent_handle": current.handle,
                        }
                    )
                    continue
                previous = next(
                    (
                        subscription
                        for subscription in self.history.subscriptions(current.handle)
                        if subscription.recipient_session == caller.session_id
                    ),
                    None,
                )
                if previous is not None and previous.recipient_human not in {None, caller.human_id}:
                    errors.append({"handle": handle, "error": "task_unavailable"})
                    continue
                if (
                    previous is not None
                    and previous.enabled == enabled
                    and previous.recipient_human == caller.human_id
                    and previous.progress_every_s == every
                ):
                    continue
                generation = previous.generation if previous is not None else 1
                if enabled and previous is not None and not previous.enabled:
                    generation += 1
                self.history.record_subscription(
                    TaskSubscription(
                        handle=current.handle,
                        recipient_session=caller.session_id,
                        recipient_human=caller.human_id,
                        enabled=enabled,
                        updated_at=now(),
                        generation=generation,
                        progress_every_s=every,
                    )
                )
                if enabled:
                    publish_task_notice(self.history, current)
                else:
                    owner = task_owner_recipient(self.history, current)
                    for item in self.history.pending_mail(caller.session_id):
                        if item.handle == current.handle and (
                            item.kind in {"task_progress", "task_change"}
                            or owner != caller.session_id
                            and item.kind in {"task_result", "attention", "question_answer"}
                        ):
                            self.history.withdraw_mail(caller.session_id, item.id)
        return errors

    async def cancel(
        self,
        caller: TaskCaller,
        tasks: str | list[str],
        *,
        expected_turns: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Authorize and independently request each task's owner to cancel it."""
        outcomes = []
        for handle in _handles(tasks):
            try:
                current = TaskAccess(self.history, caller).require(handle, "control")
                if expected_turns and expected_turns.get(handle, current.turn) != current.turn:
                    outcomes.append({"handle": handle, "error": "stale_task_turn"})
                    continue
                outcomes.append(await self.cancel_owner(current, caller))
            except Exception as error:
                logger.exception(
                    "Task boundary reason=task_member_control_failed error_type=%s",
                    type(error).__name__,
                )
                outcomes.append({"handle": handle, "error": str(error)})
        return {"outcomes": outcomes}
