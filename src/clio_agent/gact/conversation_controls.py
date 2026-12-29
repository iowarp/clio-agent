"""Conversation-owner controls algorithms; no independent state or worker."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from clio_agent.arc.task_types import (
    AssignmentDetails,
    MailItem,
    TaskProgress,
    TaskSnapshot,
)
from clio_agent.gact.assignment_pending import uncertain_call
from clio_agent.gact.conversation_cancel_members import (
    MemberState,
    MemberTurns,
    capture,
    member_result,
    member_state,
    recover,
)
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.gact.session_input import withdraw_assignment_input
from clio_agent.gact.task_access import TaskAccess, TaskCaller
from clio_agent.gact.task_publication import publish_control_outcome, publish_task_notice

if TYPE_CHECKING:
    from clio_agent.gact.conversations import Conversations


logger = logging.getLogger(__name__)


async def pause(self: Conversations, caller: TaskCaller, handle: str) -> dict[str, Any]:
    """Hold model execution and context; accepted workloads continue."""
    token = uuid4().hex

    def request() -> tuple[TaskSnapshot, Any]:
        with self.history.read_view():
            current = TaskAccess(self.history, caller).require(handle, "control")
            self.require_execution_owner(current)
            latest = self.history.latest_assignment(current.owner.session_id)
            if (
                current.kind not in {"Session", "Subagent"}
                or current.terminal_at is not None
                or latest is None
                or latest.handle != handle
                or current.cancellation_requested_at
            ):
                raise ValueError("Pause requires the current uncancelled assignment")
            self._paused[current.owner.session_id] = handle
            self._pause_tokens[current.owner.session_id] = token
            return current, self.runner.request_stop(current.owner.session_id)

    current, reservation = request()

    async def hold() -> None:
        if reservation is not None:
            await self.runner.stop(current.owner.session_id, reservation=reservation)

        def settle() -> None:
            with self.history.serialized():
                if self._pause_tokens.get(current.owner.session_id) != token:
                    return
                latest = self.history.task_snapshot(handle)
                active = self.history.latest_assignment(current.owner.session_id)
                if (
                    latest is not None
                    and latest.terminal_at is None
                    and latest.cancellation_requested_at is None
                    and active is not None
                    and active.handle == handle
                ):
                    self.history.record_snapshot(
                        latest.model_copy(
                            update={
                                "activity": "paused",
                                "updated_at": now(),
                                "supported_actions": (
                                    "observe",
                                    "wait",
                                    "message",
                                    "resume",
                                    "cancel",
                                    "restart",
                                ),
                            }
                        ),
                        observation_id=uuid4().hex,
                    )
                    publish_control_outcome(
                        self.history,
                        caller,
                        latest,
                        "pause",
                        {"status": "paused"},
                        "pause-outcome:" + token,
                    )

        async def confirm() -> None:
            await self.history.io.run(settle)

        try:
            await confirm()
        except Exception as error:
            logger.exception(
                "Task boundary reason=pause_settlement_recording_unconfirmed error_type=%s",
                type(error).__name__,
            )
            self.recovery.defer("conversation-pause-settlement:" + handle, confirm)

    self.retain_control("pause:" + handle, asyncio.create_task(hold()))

    def confirm_pause() -> None:
        with self.history.serialized():
            current_task = self.history.confirmed_snapshot(handle)
            latest = self.history.latest_assignment(current.owner.session_id)
            if (
                self._pause_tokens.get(current.owner.session_id) != token
                or current_task is None
                or latest is None
                or latest.handle != handle
                or latest.terminal_at is not None
                or latest.cancellation_requested_at is not None
            ):
                return
            self.sessions.update(
                current.owner.session_id,
                metadata_patch={
                    "agent_paused": True,
                    "agent_paused_assignment": handle,
                    "agent_pause_token": token,
                },
            )

    self.recovery.defer_recording("conversation-pause:" + handle, confirm_pause)
    return {"handle": handle, "pause_requested": True, "recording": "unconfirmed"}


async def resume(self: Conversations, caller: TaskCaller, handle: str) -> dict[str, Any]:
    """Release the model hold without replaying accepted operations."""
    current = await self.history.io.run(TaskAccess(self.history, caller).require, handle, "control")
    self.require_execution_owner(current)
    if current.kind not in {"Session", "Subagent"} or current.terminal_at is not None:
        raise ValueError("Resume requires the current active assignment")
    sid = current.owner.session_id
    latest = await self.history.io.run(self.history.latest_assignment, sid)
    session = await run_off_loop(self.sessions.get, sid)
    if latest is None or latest.handle != handle or current.cancellation_requested_at is not None:
        raise ValueError("Resume requires the current uncancelled assignment")
    if session is None:
        raise ValueError("Resume session is unavailable")
    if (
        not self.model_paused(sid)
        and current.activity not in {"stopped", "stopping"}
        and not self.runner.stop_requested(sid)
    ):
        return {"handle": handle, "resumed": False, "already_running": True}
    paused_assignment = session.metadata.get("agent_paused_assignment")
    if paused_assignment and paused_assignment != handle:
        raise ValueError("The model hold belongs to another assignment")
    if self.history.requires_recovery:
        raise ValueError("Resume requires confirmed Core input recording")

    def inject() -> None:
        with self.history.serialized():
            inject_locked()

    def inject_locked() -> None:
        current = TaskAccess(self.history, caller).require(handle, "control")
        latest = self.history.latest_assignment(sid)
        if latest is None or latest.handle != handle or current.cancellation_requested_at:
            raise ValueError("Resume no longer addresses the current uncancelled assignment")
        session = self.sessions.get(sid)
        if session is None:
            return
        if (
            not self.model_paused(sid)
            and current.activity not in {"stopped", "stopping"}
            and not self.runner.stop_requested(sid)
        ):
            return
        reservation = self.runner.handle(sid)
        token = (
            self._pause_tokens.get(sid)
            or session.metadata.get("agent_pause_token")
            or ("stop:" + reservation.turn_id if reservation is not None else current.updated_at)
        )
        if current.terminal_at is None:
            self.history.record_snapshot(
                current.model_copy(
                    update={
                        "activity": "stopping" if self.runner.busy(sid) else "yielded",
                        "updated_at": now(),
                        "supported_actions": (
                            "observe",
                            "wait",
                            "message",
                            "pause",
                            "cancel",
                            "restart",
                        ),
                    }
                ),
                observation_id=uuid4().hex,
            )
        content = self.history.write_content(
            sid,
            "Resume this assignment. Accepted operations may still be running; inspect their handles and confirmed effects before retrying anything.",
        )
        identity = "resume:" + handle + ":" + str(token)
        if self.history.mail_item(sid, identity) is None:
            self.history.record_mail(
                MailItem(
                    id=identity,
                    recipient_session=sid,
                    kind="control",
                    content=content,
                    created_at=now(),
                    handle=handle,
                )
            )
        self.sessions.update(
            sid,
            metadata_patch={
                "agent_paused": False,
                "agent_paused_assignment": "",
                "agent_pause_token": "",
            },
        )
        if self._paused.get(sid) == handle:
            self._paused.pop(sid, None)
        self._pause_tokens.pop(sid, None)

    await self.history.io.run(inject)
    self.runner.signal(sid)
    return {"handle": handle, "resumed": True}


async def cancel_task(
    self: Conversations,
    caller: TaskCaller,
    selected: TaskSnapshot,
    *,
    flow_invocation: str | None = None,
    cascade_turns: MemberTurns | None = None,
) -> dict[str, Any]:
    """Pin the selected turn through peer confirmation and local cancellation admission."""
    handle = selected.handle
    reserved = False

    def reserve() -> TaskSnapshot | str:
        nonlocal reserved
        # Serialize with follow-up admission, never hold the history lock across peer I/O.
        with self.history.serialized():
            current = TaskAccess(self.history, caller).require(handle, "control")
            self.require_execution_owner(current)
            if current.handle != handle or current.turn != selected.turn:
                return "stale_task_turn"
            if flow_invocation is not None:
                if current.kind != "Subagent":
                    return "stale_task_turn"
                invocation = current.invocation_id
                if current.turn > 1:
                    if current.details is None:
                        return "stale_task_turn"
                    details = AssignmentDetails.model_validate(
                        self.history.read_content(current.details)
                    )
                    invocation = details.active_turn_invocation or ""
                if invocation != flow_invocation:
                    return "stale_task_turn"
            if current.terminal_at is not None:
                return current
            if handle in self._pending_task_cancels:
                return "task_cancellation_pending"
            self._pending_task_cancels.add(handle)
            reserved = True
            return current

    try:
        if selected.kind == "Subagent" or flow_invocation is not None or cascade_turns is not None:
            current = await join_off_loop(reserve)
            if isinstance(current, str):
                return {"handle": handle, "error": current}
        else:
            current = TaskAccess(self.history, caller).require(handle, "control")
            self.require_execution_owner(current)
            if current.handle != handle or current.turn != selected.turn:
                return {"handle": handle, "error": "stale_task_turn"}
        if current.terminal_at is not None:
            return {"handle": handle, "cancellation_requested": False, "status": current.status}
        if flow_invocation is not None or cascade_turns is not None:
            return await self.cancel(caller, handle, cascade=True, cascade_turns=cascade_turns)
        sid = current.owner.session_id
        ext_mgr = getattr(self.app.state, "external_agents", None)
        if ext_mgr is not None and (binding := ext_mgr.session_binding(sid)):
            result = await ext_mgr.cancel(sid)
            if binding.get("protocol") == "a2a" and not result.get("cancelled"):
                return {
                    "handle": handle,
                    "error": result.get("reason") or "a2a_cancellation_unconfirmed",
                }
        return await self.cancel(caller, handle, expected_turn=selected.turn)
    finally:
        if reserved:
            self._pending_task_cancels.discard(handle)


def cancellation_key(assignment: TaskSnapshot) -> str:
    """Keep each turn's cancellation alive while earlier descendants settle."""
    return f"conversation-cancel:{assignment.handle}:{assignment.turn}"


async def cancel(
    self: Conversations,
    caller: TaskCaller,
    handle: str,
    *,
    cascade: bool = False,
    cascade_turns: MemberTurns | None = None,
    expected_turn: int | None = None,
) -> dict[str, Any]:
    """Close admission and acknowledge cancellation before awaiting actual subtree settlement.

    The request records who asked (``cancellation_by``): the person, an agent, or an
    ancestor's cancellation reaching this assignment (``cascade``), and the caller's
    ``intent`` when it names one. A flow reads them to say why its run ended.
    """
    by = "parent" if cascade else "person" if caller.human_action else "agent"
    with self.history.read_view():
        current = TaskAccess(self.history, caller).require(handle, "control")
        self.require_execution_owner(current)
        if expected_turn is not None and current.turn != expected_turn:
            return {"handle": handle, "error": "stale_task_turn"}
        if cascade_turns is not None and cascade_turns.get(current.handle) != current.turn:
            return {"handle": handle, "error": "stale_task_turn"}
        if current.kind not in {"Session", "Subagent"}:
            raise ValueError("Handle is not a conversation assignment")
        if current.terminal_at is not None:
            return {"handle": handle, "cancellation_requested": False, "status": current.status}
        key = cancellation_key(current)
        if self.cancellation_job(current) is not None or self.recovery.is_pending(key):
            return {"handle": handle, "cancellation_requested": True, "recording": "unconfirmed"}
        if current.cancellation_requested_at is not None:
            self.retain_control(key, asyncio.create_task(_cancel_subtree(self, current)))
            return {"handle": handle, "cancellation_requested": True, "recording": "unconfirmed"}
        selected_turn = current.turn
        requested_at = now()
        members = capture(self.history, current, cascade_turns)
        self._control_holds.add(handle)

    def request() -> None:
        with self.history.serialized():
            current = self.history.confirmed_snapshot(handle)
            if current is None:
                self._control_holds.discard(handle)
                return
            # Recovery and subtree completion can confirm in either order. A
            # follow-up may already own the handle and its own cancellation hold.
            if current.turn != selected_turn:
                return
            if current.terminal_at is not None or current.cancellation_requested_at is not None:
                self._control_holds.discard(handle)
                return
            details = (
                AssignmentDetails.model_validate(self.history.read_content(current.details))
                if current.details is not None
                else AssignmentDetails()
            )
            reference = self.history.write_content(
                current.owner.session_id,
                details.model_copy(
                    update={
                        "cancellation_members": tuple(members),
                        "cancellation_turns": members,
                        "cancellation_by": by,
                        "cancellation_reason": caller.intent or None,
                    }
                ).model_dump(mode="json"),
            )
            self.history.record_snapshot(
                current.model_copy(
                    update={
                        "cancellation_requested_at": requested_at,
                        "details": reference,
                        "activity": "cancelling",
                        "updated_at": now(),
                    }
                ),
                observation_id=uuid4().hex,
            )
            self._control_holds.discard(handle)  # the confirmed cancellation now closes admission

    self.recovery.defer_recording(key, request)
    self.retain_control(
        key,
        asyncio.create_task(
            _cancel_subtree(self, current, members=members, confirm_request=request)
        ),
    )
    return {"handle": handle, "cancellation_requested": True, "recording": "unconfirmed"}


async def restart(self: Conversations, caller: TaskCaller, handle: str) -> dict[str, Any]:
    """Request a linked assignment after known cancellation/worker settlement."""
    from clio_agent.gact.conversation_restart import restart as restart_assignment

    return await restart_assignment(self, caller, handle)


#: Member settlements that say nothing confirmed what the work did before it ended.
_EFFECTS_UNKNOWN = frozenset({"unknown", "historical_unknown"})


def _member_settled(task: MemberState) -> bool:
    """Whether a member no longer holds its parent's cancellation: its record has ended.

    A conversation turn can be archived after it ends (``terminal_at``).
    Work CLIO can still reach or clean up never ends its record: it stays ``running``,
    ``cleanup_pending`` or a reachable ``task_state_uncertain``, and keeps holding. So an
    ended member is settled whatever its own settlement says. One that ended with
    ``settlement: unknown`` (a call a stop cut off on the wire, a call a restart left
    ``interrupted`` with its transport gone, a native task whose runtime died) keeps that
    record, and the parent's result lists it under ``effects_unknown``; but no
    confirmation can ever arrive for it, so it must not hold the parent's cancellation,
    and the conversation's deletion, open forever (409 ``session_has_active_work``).
    """
    return task is not None and task.terminal_at is not None


async def _cancel_subtree(
    self: Conversations,
    assignment: TaskSnapshot,
    *,
    members: MemberTurns | None = None,
    request_members: bool = True,
    confirm_request: Callable[[], None] | None = None,
) -> None:
    self.require_execution_owner(assignment)
    sid = assignment.owner.session_id
    key = cancellation_key(assignment)
    previous_watch = self._cancel_watches.pop(key, None)
    if previous_watch is not None:
        previous_watch()

    turns = (
        members
        if members is not None
        else await self.history.io.run(recover, self.history, assignment)
    )
    handles = tuple(turns)

    def read_states() -> list[MemberState]:
        return [member_state(self.history, handle, turns[handle]) for handle in handles]

    # A call already uncertain when the stop arrived (cut off by a restart, never
    # resubmitted) is no work the stop can cancel: it keeps its own recorded status
    # and does not hold the stop unconfirmed for ever.
    def orphaned_calls() -> set[str]:
        return {
            handle
            for handle, turn in turns.items()
            if (task := self.history.task_snapshot(handle)) is not None
            and task.turn == turn
            and uncertain_call(task)
        }

    orphaned = await self.history.io.run(orphaned_calls)

    async def stop_selected() -> None:
        # request_stop signals immediately, before the reservation protects the join.
        with self.history.read_view():
            current = self.history.latest_assignment(sid)
            if (
                current is None
                or current.handle != assignment.handle
                or current.turn != assignment.turn
            ):
                return
            # A probe after completion can admit the successor, not this assignment;
            # a finite transcript replacement is not a stoppable turn either.
            if current.terminal_at is not None and not self.runner.working(
                sid, include_transcript_replacement=False
            ):
                return
            reservation = self.runner.request_stop(sid)
        if reservation is not None:
            await self.runner.stop(sid, reservation=reservation)

    changed, loop = asyncio.Event(), asyncio.get_running_loop()
    retirement = asyncio.create_task(stop_selected())

    def retired(_task: asyncio.Task[None]) -> None:
        loop.call_soon_threadsafe(changed.set)

    retirement.add_done_callback(retired)
    errors: dict[str, dict[str, str]] = {}

    async def request_member(handle: str) -> None:
        task = self.history.task_snapshot(handle)
        if (
            task is None
            or task.turn != turns[handle]
            or task.terminal_at is not None
            or handle in orphaned
        ):
            errors.pop(handle, None)
            return
        try:
            if task.kind in {"Session", "Subagent"}:
                await self.cancel_task(
                    TaskCaller(assignment.owner.session_id, assignment.owner.human_id),
                    task,
                    cascade_turns=turns,
                )
            else:
                effect = await self.cancel_work(task)
                if effect.get("error"):
                    errors[handle] = {"handle": handle, "error": str(effect["error"])}
                    return
            errors.pop(handle, None)
        except Exception as error:
            logger.exception(
                "Task boundary reason=subtree_member_control_failed error_type=%s",
                type(error).__name__,
            )
            errors[handle] = {"handle": handle, "error": str(error)}
            if self.history.requires_recovery:

                async def retry_recording() -> bool:
                    latest = await self.history.io.run(
                        self.history.task_snapshot, assignment.handle
                    )
                    if (
                        latest is None
                        or latest.turn != assignment.turn
                        or latest.terminal_at is not None
                    ):
                        return True
                    await request_member(handle)
                    return handle not in errors

                self.recovery.defer(
                    f"{key}:request:{handle}",
                    retry_recording,
                )

    if request_members:
        await asyncio.gather(*(request_member(handle) for handle in handles))

    def wake(_revision: int) -> None:
        loop.call_soon_threadsafe(changed.set)

    def watch_unconfirmed() -> None:
        def recheck() -> None:
            if self._closing or self._cancel_watches.get(key) is not remove_watch:
                return
            job = self._controls.get(key)
            if job is not None and not job.done():
                job.add_done_callback(lambda _done: recheck())
                return
            self.retain_control(
                key,
                asyncio.create_task(
                    _cancel_subtree(
                        self,
                        assignment,
                        members=turns,
                        request_members=False,
                        confirm_request=confirm_request,
                    )
                ),
            )

        def observed(_revision: int) -> None:
            loop.call_soon_threadsafe(recheck)

        remove_watch = self.history.listen(observed, handles=handles)
        self._cancel_watches[key] = remove_watch
        if changed.is_set():
            loop.call_soon(recheck)

    remove = self.history.listen(
        wake,
        handles=handles,
    )
    try:
        while True:
            changed.clear()
            states = await self.history.io.run(read_states)
            retired_cleanly = (
                retirement.done() and not retirement.cancelled() and retirement.exception() is None
            )
            startup_error = None
            if retired_cleanly:
                startup_error = await self.history.io.run(
                    self.sessions.startup_retirement_error, sid
                )
            if (
                retired_cleanly
                and not startup_error
                and all(
                    _member_settled(task) or handle in orphaned
                    for handle, task in zip(handles, states, strict=True)
                )
            ):
                break
            uncertain = [
                handle
                for handle, task in zip(handles, states, strict=True)
                if handle not in orphaned
                and (task is None or task.status == "task_state_uncertain")
            ]
            retirement_error = (
                str(retirement.exception())
                if retirement.done()
                and not retirement.cancelled()
                and retirement.exception() is not None
                else "Parent retirement was interrupted"
                if retirement.cancelled()
                else startup_error
            )
            current_errors = tuple(errors.values()) + (
                ({"handle": assignment.handle, "error": retirement_error},)
                if retirement_error
                else ()
            )
            parent = self.history.task_snapshot(assignment.handle)
            unconfirmed = bool(current_errors or uncertain)
            if unconfirmed or parent is not None and parent.attention_episode is not None:

                async def record_cancellation_state(
                    uncertain: list[str] = uncertain,
                    current_errors: tuple[dict[str, str], ...] = current_errors,
                    states: list[MemberState] = states,
                    unconfirmed: bool = unconfirmed,
                ) -> None:
                    def record() -> None:
                        with self.history.serialized():
                            current = self.history.task_snapshot(assignment.handle)
                            if (
                                current is None
                                or current.turn != assignment.turn
                                or current.terminal_at is not None
                            ):
                                return
                            if not unconfirmed and read_states() != states:
                                return  # New owner evidence must be evaluated before clearing attention.
                            message = (
                                "Descendant cancellation settlement is unconfirmed: "
                                + json.dumps(
                                    {
                                        "members": [
                                            {
                                                "handle": task.handle,
                                                "raw_status": task.raw_status,
                                                "episode": task.attention_episode,
                                            }
                                            for task in states
                                            if isinstance(task, TaskSnapshot)
                                            and task.handle in uncertain
                                        ],
                                        "unavailable": [
                                            {"handle": handle, "turn": turns[handle]}
                                            for handle, task in zip(handles, states, strict=True)
                                            if task is None
                                        ],
                                        "handles": uncertain,
                                        "errors": current_errors,
                                    }
                                )
                                if unconfirmed
                                else "Cancellation requested; physical cleanup is progressing."
                            )
                            status = "task_state_uncertain" if unconfirmed else "active"
                            episode = (
                                (current.attention_episode or uuid4().hex) if unconfirmed else None
                            )
                            if (
                                current.status == status
                                and current.progress.message == message
                                and current.attention_episode == episode
                            ):
                                return
                            observed = current.model_copy(
                                update={
                                    "status": status,
                                    "activity": "cancelling",
                                    "settlement": "unknown",
                                    "updated_at": now(),
                                    "progress": TaskProgress(message=message),
                                    "attention_episode": episode,
                                    "supported_actions": (
                                        "observe",
                                        "wait",
                                        "message",
                                        "cancel",
                                        "restart",
                                    ),
                                }
                            )
                            self.history.record_snapshot(observed, observation_id=uuid4().hex)
                            if unconfirmed:
                                publish_task_notice(self.history, observed, episode=episode or "")

                    await self.history.io.run(record)

                try:
                    await record_cancellation_state()
                except Exception as error:
                    logger.exception(
                        "Task boundary reason=cancel_attention_recording_unconfirmed error_type=%s",
                        type(error).__name__,
                    )
                    self.recovery.defer(f"{key}:attention", record_cancellation_state)
                if retired_cleanly and all(
                    task is None or handle in uncertain or task.terminal_at is not None
                    for handle, task in zip(handles, states, strict=True)
                ):
                    # Unknown evidence cannot be obtained by keeping a waiter
                    # suspended. Recheck only when an owner records a change.
                    if not self._closing:
                        watch_unconfirmed()
                    return
            await changed.wait()

        def clear_pause(current: TaskSnapshot) -> None:
            latest = self.history.latest_assignment(current.owner.session_id)
            session = self.sessions.get(current.owner.session_id)
            if latest is not None and latest.handle == current.handle and session is not None:
                from clio_agent.gact.question_surface import release_cancelled_assignment_gate

                release_cancelled_assignment_gate(self.app, current)
                if (
                    session.metadata.get("agent_paused_assignment", current.handle)
                    != current.handle
                ):
                    return
                self.sessions.update(
                    current.owner.session_id,
                    metadata_patch={
                        "agent_paused": False,
                        "agent_paused_assignment": "",
                        "agent_pause_token": "",
                    },
                )
                if self._paused.get(current.owner.session_id) == current.handle:
                    self._paused.pop(current.owner.session_id, None)
                self._pause_tokens.pop(current.owner.session_id, None)

        def finish() -> TaskSnapshot | None:
            with self.history.serialized():
                if confirm_request is not None:
                    confirm_request()
                current = self.history.task_snapshot(assignment.handle)
                if current is None or current.turn != assignment.turn:
                    return None
                if current.terminal_at is None or current.status == "cancelled":
                    withdraw_assignment_input(
                        self.history, current.owner.session_id, current.handle
                    )
                if current.terminal_at is not None:
                    if current.status == "cancelled":
                        clear_pause(current)
                        publish_task_notice(self.history, current)
                    return None
                stamp = now()
                unknown = [
                    task
                    for task in states
                    if isinstance(task, TaskSnapshot)
                    and task.terminal_at is not None
                    and task.settlement in _EFFECTS_UNKNOWN
                ]
                note = (
                    f"Cancelled. Whether the service acted on {len(unknown)} call(s) before "
                    "they ended is not known: "
                    + ", ".join(sorted({task.tool or task.label or task.kind for task in unknown}))
                    + "."
                    if unknown
                    else ""
                )
                result = self.history.write_content(
                    current.owner.session_id,
                    {
                        "handle": current.handle,
                        "status": "cancelled",
                        "settlement": "confirmed",
                        "settlement_scope": "clio_owned_execution",
                        "members": [
                            member_result(handle, task)
                            for handle, task in zip(handles, states, strict=True)
                            if task is not None
                        ],
                        **(
                            {
                                "effects_unknown": [task.handle for task in unknown],
                                "message": note,
                            }
                            if unknown
                            else {}
                        ),
                    },
                )
                settled = current.model_copy(
                    update={
                        "status": "cancelled",
                        "raw_status": "cancelled",
                        "activity": "",
                        "attention_episode": None,
                        "progress": TaskProgress(message=note),
                        "settlement": "confirmed",
                        "terminal_at": stamp,
                        "updated_at": stamp,
                        "result": result,
                        "supported_actions": ("get_result", "message", "restart"),
                    }
                )
                self.history.record_snapshot(settled, observation_id=uuid4().hex)
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self.arm_deadline, settled.handle, None)
                clear_pause(settled)
                publish_task_notice(self.history, settled)
                return settled

        async def confirm_finish() -> None:
            settled = await self.history.io.run(finish)
            if settled is not None:
                from clio_agent.gact.conversation_assignments import observe_child_lifecycle

                await self.history.io.run(observe_child_lifecycle, self, settled, started=False)
            self.runner.signal(sid)

        try:
            await confirm_finish()
        except Exception:
            if not self.history.requires_recovery:
                raise
            self.recovery.defer(f"{key}:final", confirm_finish)
    finally:
        remove()
