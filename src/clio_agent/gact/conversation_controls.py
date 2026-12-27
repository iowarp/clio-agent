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
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import join_off_loop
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
            latest = self.history.latest_assignment(current.owner.session_id)
            if (
                self._pause_tokens.get(current.owner.session_id) != token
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
    session = self.sessions.get(sid)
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


def _members_at_request(
    self: Conversations, current: TaskSnapshot, stamp: str, *, active_only: bool = False
) -> tuple[str, ...]:
    """Use one immutable request boundary for live and recovered subtree membership."""
    return tuple(
        sorted(
            member
            for member in self.history.tree_handles(
                current.owner.session_id, active_only=active_only
            )
            if member != current.handle
            and (row := self.history.task_snapshot(member)) is not None
            and row.created_at <= stamp
            and (row.terminal_at is None or row.terminal_at > stamp)
        )
    )


async def cancel_task(
    self: Conversations,
    caller: TaskCaller,
    selected: TaskSnapshot,
    *,
    flow_invocation: str | None = None,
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
            if current.turn != selected.turn:
                return "stale_task_turn"
            if flow_invocation is not None:
                if current.handle != handle or current.kind != "Subagent":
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
        if selected.kind == "Subagent" or flow_invocation is not None:
            current = await join_off_loop(reserve)
            if isinstance(current, str):
                return {"handle": handle, "error": current}
        else:
            current = TaskAccess(self.history, caller).require(handle, "control")
            self.require_execution_owner(current)
        if current.terminal_at is not None:
            return {"handle": handle, "cancellation_requested": False, "status": current.status}
        if flow_invocation is not None:
            return await self.cancel(caller, handle, cascade=True)
        sid = current.owner.session_id
        ext_mgr = getattr(self.app.state, "external_agents", None)
        if ext_mgr is not None and (binding := ext_mgr.session_binding(sid)):
            result = await ext_mgr.cancel(sid)
            if binding.get("protocol") == "a2a" and not result.get("cancelled"):
                return {
                    "handle": handle,
                    "error": result.get("reason") or "a2a_cancellation_unconfirmed",
                }
        return await self.cancel(caller, handle)
    finally:
        if reserved:
            self._pending_task_cancels.discard(handle)


async def cancel(
    self: Conversations, caller: TaskCaller, handle: str, *, cascade: bool = False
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
        if current.kind not in {"Session", "Subagent"}:
            raise ValueError("Handle is not a conversation assignment")
        if current.terminal_at is not None:
            return {"handle": handle, "cancellation_requested": False, "status": current.status}
        self._control_holds.add(handle)
        selected_turn = current.turn
        requested_at = current.cancellation_requested_at or now()
        members = _members_at_request(self, current, requested_at)

    def request() -> None:
        with self.history.serialized():
            current = self.history.task_snapshot(handle)
            if current is None:
                raise ValueError("Cancellation assignment is unavailable")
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
                        "cancellation_members": members,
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

    self.recovery.defer_recording("conversation-cancel:" + handle, request)
    job = self._controls.get(handle)
    if job is None or job.done():
        self.retain_control(
            handle,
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


def _member_settled(task: TaskSnapshot | None) -> bool:
    """Whether a member no longer holds its parent's cancellation: its record has ended.

    Every task record ends once (``terminal_at``) and no writer changes it after that.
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
    members: tuple[str, ...] | None = None,
    request_members: bool = True,
    confirm_request: Callable[[], None] | None = None,
) -> None:
    self.require_execution_owner(assignment)
    sid = assignment.owner.session_id
    previous_watch = self._cancel_watches.pop(assignment.handle, None)
    if previous_watch is not None:
        previous_watch()

    def membership() -> set[str]:
        if members is not None:
            return set(members)
        with self.history.serialized():
            current = self.history.task_snapshot(assignment.handle) or assignment
            details = (
                AssignmentDetails.model_validate(self.history.read_content(current.details))
                if current.details is not None
                else AssignmentDetails()
            )
            if details.cancellation_members is not None:
                return set(details.cancellation_members)
            # Legacy cancellation lacks a captured set. Preserve work that was
            # active at the recorded request, including terminal replies since it.
            stamp = current.cancellation_requested_at or now()
            return set(_members_at_request(self, current, stamp))

    if members is not None:
        selected_members = set(members)
    else:
        selected_members = await self.history.io.run(membership)
    handles = tuple(sorted(selected_members - {assignment.handle}))
    # A call already uncertain when the stop arrived (cut off by a restart, never
    # resubmitted) is no work the stop can cancel: it keeps its own recorded status
    # and does not hold the stop unconfirmed for ever.
    orphaned = await self.history.io.run(
        lambda: {h for h in handles if uncertain_call(self.history.task_snapshot(h))}
    )

    async def stop_selected() -> None:
        # A delayed cascade or watcher may reach the runner after a follow-up.
        with self.history.read_view():
            current = self.history.task_snapshot(assignment.handle)
            if current is not None and current.turn != assignment.turn:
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
        if task is None or task.terminal_at is not None or handle in orphaned:
            errors.pop(handle, None)
            return
        try:
            if task.kind in {"Session", "Subagent"}:
                await self.cancel(
                    TaskCaller(assignment.owner.session_id, assignment.owner.human_id),
                    handle,
                    cascade=True,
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
                    "conversation-cancel-request:" + assignment.handle + ":" + handle,
                    retry_recording,
                )

    if request_members:
        await asyncio.gather(*(request_member(handle) for handle in handles))

    def wake(_revision: int) -> None:
        loop.call_soon_threadsafe(changed.set)

    remove = self.history.listen(
        wake,
        handles=handles,
    )
    try:
        while True:
            changed.clear()
            states = [self.history.task_snapshot(handle) for handle in handles]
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
                    states: list[TaskSnapshot | None] = states,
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
                            if not unconfirmed and any(
                                self.history.task_snapshot(handle) != state
                                for handle, state in zip(handles, states, strict=True)
                            ):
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
                                            if task is not None and task.handle in uncertain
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
                    self.recovery.defer(
                        "conversation-cancel-attention:" + assignment.handle,
                        record_cancellation_state,
                    )
                if retired_cleanly and all(
                    task is None or task.handle in uncertain or task.terminal_at is not None
                    for task in states
                ):
                    # Unknown evidence cannot be obtained by keeping a waiter
                    # suspended. Recheck only when an owner records a change.
                    def recheck() -> None:
                        if self._closing:
                            return
                        job = self._controls.get(assignment.handle)
                        if job is not None and not job.done():
                            job.add_done_callback(lambda _done: recheck())
                            return
                        if assignment.handle not in self._cancel_watches:
                            return
                        self.retain_control(
                            assignment.handle,
                            asyncio.create_task(
                                _cancel_subtree(
                                    self,
                                    assignment,
                                    members=tuple(handles),
                                    request_members=False,
                                    confirm_request=confirm_request,
                                )
                            ),
                        )

                    def observed(_revision: int) -> None:
                        loop.call_soon_threadsafe(recheck)

                    if not self._closing:
                        self._cancel_watches[assignment.handle] = self.history.listen(
                            observed, handles=tuple(handles)
                        )
                        if changed.is_set():
                            loop.call_soon(recheck)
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
                    if task is not None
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
                            task.model_dump(
                                include={"handle", "status", "raw_status", "settlement"}
                            )
                            for task in states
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
            self.recovery.defer("conversation-cancel-final:" + assignment.handle, confirm_finish)
    finally:
        remove()
