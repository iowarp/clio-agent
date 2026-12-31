"""Lifespan bindings for Core history, conversation ownership and native MCP roots."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, suppress
from functools import partial
from typing import Any

from clio_agent.arc.task_types import AssignmentDetails, SubmissionContext, TaskSnapshot
from clio_agent.gact import boot_timing
from clio_agent.gact.conversations import ConversationOutcome, Conversations, ConversationSegment
from clio_agent.gact.core_recovery import CoreRecovery
from clio_agent.gact.external_tasks import ExternalTasks
from clio_agent.gact.obligations import Obligations
from clio_agent.gact.question_events import QuestionEvents
from clio_agent.gact.question_surface import prepare_question_gate
from clio_agent.gact.questions import QuestionCommands
from clio_agent.gact.restart_interruptions import RESUMES_TURN
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.spawn_context import prepare_child_session
from clio_agent.gact.task_access import TaskAccess, TaskCaller
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.task_operations import TaskOperations
from clio_agent.gact.task_publication import subscription_caller

logger = logging.getLogger(__name__)


async def ensure_native_tools_ready(app: Any) -> None:
    """Await background ``NativeTools`` and ``BuiltinBoundary`` startup when still running."""
    ready = getattr(getattr(app, "state", None), "native_tools_ready", None)
    if ready is not None:
        if not ready.done():
            await asyncio.shield(ready)
        else:
            ready.result()
        return
    task = getattr(getattr(app, "state", None), "native_tools_task", None)
    if task is not None and not task.done():
        await asyncio.shield(task)


def authorization_mode(tool_name: str, args: Any, *, session_mode: str, human_action: bool) -> str:
    """Return the session mode a durable submission's policy check resolves under.

    A person's own action, and a call the gate classifies as a read, resolve without the
    plan/architect lock (``""``), so a fast-allowed read is not refused after acceptance.
    Policies still apply in that resolution, so a person's deny keeps holding.
    """
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415

    if human_action or is_read_only("tool", tool_name, args, None):
        return ""
    return session_mode


class _StartupAbortedByShutdown(Exception):
    """Internal control flow: shutdown arrived while ``start(app)`` was still running."""


def _abort_if_stopping(stopping: asyncio.Event | None) -> None:
    if stopping is not None and stopping.is_set():
        raise _StartupAbortedByShutdown()


async def run_lifespan(
    app: Any, readiness: asyncio.Future[None], stopping: asyncio.Event
) -> tuple[BaseException, ...]:
    """Own SDK entry and exit in one task while health can serve during Core attachment."""
    if stopping.is_set():
        logger.info("Task runtime startup skipped reason=server_stopping")
        if not readiness.done():
            readiness.cancel()
        return ()
    try:
        await start(app, stopping=stopping)
    except _StartupAbortedByShutdown:
        logger.info(
            "Task runtime startup aborted reason=server_stopping; settling partial resources"
        )
        if not readiness.done():
            readiness.cancel()
        return await close(app, defer_external_subprocesses=True)
    except BaseException as error:
        logger.exception("Task runtime unavailable reason=startup_failed; settling owned resources")
        try:
            cleanup_errors = await close(app)
        except BaseException as cleanup_error:
            logger.exception("Task runtime unsettled reason=startup_cleanup_failed")
            failure: BaseException = BaseExceptionGroup(
                "Task runtime startup settlement failed", [error, cleanup_error]
            )
            readiness.set_exception(failure)
            readiness.exception()
            raise failure from None  # Do not release Core past unknown owner settlement.
        failure = (
            BaseExceptionGroup("Task runtime startup failed", [error, *cleanup_errors])
            if cleanup_errors
            else error
        )
        readiness.set_exception(failure)
        readiness.exception()
        return (failure,)
    readiness.set_result(None)
    boot_timing.mark(app, "task_runtime_ready")
    await stopping.wait()
    return await close(app, defer_external_subprocesses=True)


async def start(app: Any, *, stopping: asyncio.Event | None = None) -> None:
    """Attach one confirmed Core writer before exposing durable task acceptance."""
    from clio_agent.gact import lazy_routes  # noqa: PLC0415
    from clio_agent.gact.server_boot import process_arc_off_loop

    _abort_if_stopping(stopping)
    session_store: SessionStore = app.state.sessions
    # Warm Tier-1 chat-core routes off-loop without gating task_runtime_ready;
    # LazyRoutesMiddleware also mounts on demand if a request arrives first.
    app.state.chat_core_mount_task = asyncio.create_task(
        asyncio.to_thread(lazy_routes.ensure_chat_core_mounted, app),
        name="clio-mount-chat-core",
    )
    arc = await process_arc_off_loop(app)
    _abort_if_stopping(stopping)
    if arc is None:
        raise RuntimeError("Durable tasks require clio-core; History mode cannot accept them")
    history = getattr(app.state, "task_history", None)
    if history is None:
        history = TaskHistory(arc)
        app.state.task_history = history  # Startup failure still owns and retires this writer.
        await boot_timing.timed(app, "task_history_restore", history.io.run(history.restore))
    _abort_if_stopping(stopping)
    # Before any tree loads; normally `clio-agent migrate` copied it (one marker read).
    from clio_agent.gact.store_migrations import ensure_at_boot

    await history.io.run(ensure_at_boot, app, "task_event_lane")
    await history.io.run(ensure_at_boot, app, "task_lane_reads")  # after the lane copy
    _abort_if_stopping(stopping)
    recovery = CoreRecovery(history)
    app.state.task_history, app.state.task_recovery = history, recovery
    connected_storage = getattr(app.state, "connected_storage", None)
    if connected_storage is not None:
        clio_id = connected_storage.store.clio_id
    else:
        from clio_agent import paths
        from clio_agent.gact.storage.cluster_resource_graph import (  # noqa: PLC0415
            resolve_storage_root,
        )
        from clio_agent.gact.storage.store import SourceStore

        clio_id = SourceStore(
            resolve_storage_root(paths.user_data_dir() / "connected-sources")
        ).clio_id
    app.state.human_principal = "human:" + str(clio_id)
    # One-time (normally done by `clio-agent migrate`): historical formats migrate from
    # the build's full replay, then the derived task records are written. Boot reads
    # the marker; later boots replay nothing.
    await history.io.run(ensure_at_boot, app, "task_index_build")
    _abort_if_stopping(stopping)
    app.state.questions = QuestionCommands(history)
    app.state.question_events = QuestionEvents(app)
    app.state.questions.on_change = app.state.question_events.changed
    app.state.questions.before_post = lambda task, definition: prepare_question_gate(
        app, task, definition
    )
    from clio_agent.gact.unattended import auto_reply  # noqa: PLC0415

    app.state.questions.auto_reply = lambda task, definition: auto_reply(app, task, definition)
    app.state.external_tasks = ExternalTasks(app)
    from clio_agent.gact.external_agents.manager import ExternalAgentManager  # noqa: PLC0415

    app.state.external_agents = ExternalAgentManager(app)

    def authorize(submission: SubmissionContext) -> None:
        from clio_agent.gact.permission_gate import _policy_action_for_tool
        from clio_agent.tools.task_call_context import (
            permission_snapshot,
            permissions_only_widened,
        )

        session = session_store.get(submission.owner.session_id)
        assignment = history.task_snapshot(submission.owner.assignment_id)
        if session is None or assignment is None or assignment.owner.session_id != session.id:
            raise PermissionError("Execution owner is unavailable")
        continuation = submission.provider_continuation
        cleanup_only = bool(continuation and continuation.cancellation_only)
        try:
            app.state.conversations.require_admission(
                history.task_snapshot(submission.handle) or assignment
            )
        except ValueError:
            if continuation is None or submission.tool != "connected_data_continue":
                raise
            cleanup_only = True
        workspace = app.state.workspaces.get(session.workspace_id)
        if workspace is None or workspace.root_path != submission.workspace:
            raise PermissionError("Execution workspace changed after acceptance")
        policy_context = submission
        if continuation is not None:
            policy_context = SubmissionContext.model_validate(
                history.read_content(continuation.original_submission)
            )
            if (
                submission.tool != "connected_data_continue"
                or policy_context.tool != "connected_data_download"
                or policy_context.owner != submission.owner
                or policy_context.workspace != submission.workspace
            ):
                raise PermissionError(
                    "Provider continuation differs from original download custody"
                )
        public_name = "shell_bash" if policy_context.tool == "bash" else policy_context.tool
        declared_read = (
            submission.backend.owner == "conversation"
            and submission.backend.server == "clio-builtins"
            and submission.attribution.get("read_only") is True
        )
        # A read the gate fast-allowed (a plain shell listing, say) is not under the plan
        # lock; a person's own deny policy still holds for it, as it does at the gate.
        action = (
            "allow"
            if declared_read or cleanup_only
            else _policy_action_for_tool(
                app,
                session_id=session.id,
                session=session,
                tool_name=public_name,
                args=policy_context.arguments,
                mode=authorization_mode(
                    public_name,
                    policy_context.arguments,
                    session_mode=session.mode,
                    human_action=submission.attribution.get("human_action") is True,
                ),
            )
        )
        if action == "deny":
            raise PermissionError("Execution permission was revoked")
        # Grants the person adds meanwhile (another card's "allow for this session")
        # cannot narrow this call; only a posture change or a removed rule can.
        current_permissions = permission_snapshot(app, session.id)
        if action != "allow" and not permissions_only_widened(
            submission.permissions, current_permissions
        ):
            raise PermissionError("Execution permissions changed; obtain new approval")

    async def cancel_owner(task: TaskSnapshot, caller: TaskCaller) -> dict[str, Any]:
        if task.kind in {"Session", "Subagent"}:
            return await app.state.conversations.cancel_task(caller, task)
        current = TaskAccess(history, caller).require(task.handle, "control")
        if current.kind == "Question":
            settled = await history.io.run(
                app.state.questions.cancel, current.handle, caller=caller
            )
            return {
                "handle": settled.handle,
                "cancellation_requested": settled.status == "cancelled",
                "status": settled.status,
                "settlement": settled.settlement,
            }
        if current.kind in {"Shell", "Download", "Indexing", "Code"} or (
            current.backend is not None and current.backend.owner == "native"
        ):
            await ensure_native_tools_ready(app)
            return await app.state.native_tools.cancel(current.handle, caller=caller)
        return await app.state.external_tasks.cancel(current.handle, caller=caller)

    async def cancel_owned(task: TaskSnapshot) -> dict[str, Any]:
        return await cancel_owner(task, TaskCaller(task.owner.session_id, task.owner.human_id))

    async def run_segment(segment: ConversationSegment) -> ConversationOutcome:
        from clio_agent.gact.events import Event
        from clio_agent.gact.native_work import now
        from clio_agent.gact.turn import _run_turn_in_background
        from clio_agent.gact.types import Message, Part

        def continuation_behavior(session_id: str) -> dict[str, Any]:
            from clio_agent.gact.message_contract import continued_behavior  # noqa: PLC0415

            behavior = continued_behavior(app.state.messages.get(session_id, []))
            return {"behavior": behavior} if behavior else {}

        def prepare() -> tuple[Message, str]:
            original = history.read_content(segment.trigger.content)
            message_id = original.get("message_id") if isinstance(original, dict) else None
            existing = next(
                (
                    row
                    for row in app.state.messages.get(segment.session_id, [])
                    if row.id == message_id
                ),
                None,
            )
            model_text = segment.text
            # Native agents consume these through their context compiler. External
            # agents receive only the prompt, not the harness wake or the mailbox.
            manager = getattr(app.state, "external_agents", None)
            if manager is not None and manager.is_external_session(segment.session_id):
                if segment.trigger.kind == "delegation":
                    from clio_agent.gact.assignment_evidence import render_delegation

                    if not segment.trigger.handle or not isinstance(original, dict):
                        raise ValueError("External delegation has no retained assignment")
                    model_text = render_delegation(
                        history, segment.trigger.handle, original, app=app
                    )["text"]
                elif segment.trigger.kind == "peer":
                    if not isinstance(original, dict) or not isinstance(original.get("text"), str):
                        raise ValueError("External peer message has no retained text")
                    model_text = (
                        f"Agent session {segment.trigger.sender_session}:\n{original['text']}"
                    )
            retained_metadata = original.get("metadata") if isinstance(original, dict) else None
            if (
                isinstance(original, dict)
                and isinstance(retained_metadata, dict)
                and retained_metadata.get("mcp_app")
            ):
                retained_text = original.get("model_text", segment.text)
                if not isinstance(retained_text, str):
                    raise ValueError("Retained MCP App context must be text")
                model_text = retained_text
            if (
                segment.trigger.kind in {"human", "composer"}
                and isinstance(original, dict)
                and original.get("message")
            ):
                recovered = Message.model_validate(original["message"])
                if recovered.session_id != segment.session_id or recovered.role != "user":
                    raise ValueError("Retained human input belongs to another session or role")
                from clio_agent.gact.messaging import queued_user_input
                from clio_agent.gact.session_store import project_accepted_mail_messages

                if manager is not None and manager.is_external_session(segment.session_id):
                    # An agent outside CLIO reads this text alone, attachments and all.
                    model_text = queued_user_input(app, segment.session_id, original).get("text")
                else:  # the turn adds what the message has attached, once, as it starts
                    model_text = original.get("model_text", original.get("text"))
                if not isinstance(model_text, str):
                    raise ValueError("Retained human model text must be a string")
                project_accepted_mail_messages(app, history, segment.session_id, (segment.trigger,))
                return recovered, model_text
            if segment.trigger.kind in {"human", "composer"} and existing is not None:
                return existing, model_text
            if segment.trigger.kind in {"human", "composer"}:
                if not isinstance(original, str):
                    raise ValueError("The retained typed human message is unavailable")
                stamp = now()
                return (
                    Message(
                        id=segment.trigger.id,
                        turn_id=segment.turn_id,
                        session_id=segment.session_id,
                        role="user",
                        created_at=stamp,
                        updated_at=stamp,
                        parts=[Part(type="text", text=original)],
                    ),
                    model_text,
                )
            stamp = now()
            assignment_details = (
                AssignmentDetails.model_validate(history.read_content(segment.assignment.details))
                if segment.assignment.details is not None
                else AssignmentDetails()
            )
            producer_metadata: dict[str, Any] = {}
            if isinstance(original, dict) and segment.trigger.kind in {
                "approval",
                "hook",
                "goal",
                "loop",
                "schedule",
            }:
                raw_metadata = original.get("metadata", {})
                if not isinstance(raw_metadata, dict):
                    raise ValueError("Trusted continuation metadata is malformed")
                producer_metadata = raw_metadata
            resumed = original.get("resumes_turn") if isinstance(original, dict) else None
            if segment.trigger.kind == "control" and isinstance(resumed, str) and resumed:
                # A restart's recovery continues the interrupted turn (CC-O1).
                producer_metadata = {RESUMES_TURN: resumed}
            source = (
                original.get("source", segment.trigger.kind)
                if isinstance(original, dict)
                else segment.trigger.kind
            )
            if not isinstance(source, str):
                raise ValueError("Retained continuation source must be text")
            return (
                Message(
                    id=segment.turn_id,
                    turn_id=segment.turn_id,
                    session_id=segment.session_id,
                    role="system",
                    created_at=stamp,
                    updated_at=stamp,
                    parts=[
                        Part(
                            id=segment.turn_id + ":continuation",
                            type="injection",
                            source=source,
                            text=segment.text,
                        )
                    ],
                    metadata={
                        "system_injection": True,
                        "assignment_handle": segment.assignment.handle,
                        "parent_turn_id": assignment_details.parent_turn_id,
                        **continuation_behavior(segment.session_id),
                        **producer_metadata,
                    },
                ),
                model_text,
            )

        message, model_text = await history.io.run(prepare)
        app.state.cancel_flags.discard(segment.session_id)
        stopped = app.state.turn_runner.stop_requested(segment.session_id)
        updated = (  # a turn stopped before it began only settles: it never reads as running
            None
            if stopped
            else await history.io.run(session_store.update, segment.session_id, status="running")
        )
        if updated is not None:
            app.state.bus.publish(
                Event(
                    type="session.status_changed",
                    session_id=segment.session_id,
                    payload={
                        "session_id": segment.session_id,
                        "status": updated.status,
                        "updated_at": updated.updated_at,
                    },
                )
            )
        segment.began.set()
        ext_mgr = getattr(app.state, "external_agents", None)
        if ext_mgr is not None and ext_mgr.is_external_session(segment.session_id):
            return await ext_mgr.run_segment(segment, message, model_text)
        outcome = await _run_turn_in_background(app, segment.session_id, model_text, message)
        return (
            outcome
            if isinstance(outcome, ConversationOutcome)
            else ConversationOutcome({}, disposition="yield")
        )

    def gate(sid: str) -> str | None:
        if app.state.agent is None:
            return "agent_not_ready"
        session = session_store.get(sid)
        return (
            "session_unavailable"
            if session is None
            else session.metadata.get("execution_blocked_reason")
        )

    conversations = Conversations(
        app, history, recovery, run_segment, cancel_owned, partial(prepare_child_session, app), gate
    )
    app.state.conversations = conversations

    def request_refresh(task: TaskSnapshot) -> None:
        if task.backend is None or task.backend.owner not in {"native", "external_mcp"}:
            return
        native_owner = task.backend.owner == "native"

        async def refresh() -> None:
            if native_owner:
                await ensure_native_tools_ready(app)
            owner = app.state.native_tools if native_owner else app.state.external_tasks
            await owner.restore((task.handle,))

        recovery.defer("task-refresh:" + task.handle, refresh)

    app.state.task_operations = TaskOperations(
        history, cancel_owner, refresh_owner=request_refresh, app=app
    )

    def task_changed(task: TaskSnapshot) -> None:
        from clio_agent.gact.events import Event

        if task.kind in {"Session", "Subagent"} and (
            task.terminal_at is not None or task.activity == "yielded"
        ):
            session = session_store.get(task.owner.session_id)
            parent_id = (
                session.metadata.get("spotter_parent_session") if session is not None else None
            )
            if parent_id:
                from clio_agent.gact.spotter_clearance import signal_clearance

                conversations.runner.run_when_released(
                    task.owner.session_id, lambda: signal_clearance(app, str(parent_id))
                )
        recipients = {task.owner.session_id}
        parent = task.owner.parent_handle
        seen: set[str] = set()
        while parent is not None and parent not in seen:
            seen.add(parent)
            ancestor = history.task_snapshot(parent)
            if ancestor is None:
                break
            recipients.add(ancestor.owner.session_id)
            parent = ancestor.owner.parent_handle
        for subscription in history.subscriptions(task.handle):
            caller = subscription_caller(history, subscription)
            if caller is None:
                continue
            access = TaskAccess(history, caller)
            if subscription.enabled and {"read", "observe"} <= access.rights(task):
                recipients.add(subscription.recipient_session)
        for sid in recipients:
            # A refresh hint contains no output or description. API reads authorize again.
            app.state.bus.publish(
                Event(
                    type="task.updated",
                    session_id=sid,
                    payload={
                        "handle": task.handle,
                        "kind": task.kind,
                        "revision": history.revision,
                        "owner_session_id": task.owner.session_id,
                        **(
                            {"invocation_id": task.invocation_id}
                            if task.backend is not None
                            and task.backend.owner in {"native", "external_mcp"}
                            else {}
                        ),
                    },
                )
            )

    history.observation_committed = task_changed
    stack = AsyncExitStack()
    app.state.task_resource_stack = stack
    native_ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    native_stop = asyncio.Event()
    app.state.native_tools_ready = native_ready
    app.state.native_tools_stop = native_stop

    async def _run_native_tools() -> tuple[BaseException, ...]:
        def _build() -> tuple[Any, Any]:
            from clio_agent.gact.builtin_boundary import BuiltinBoundary  # noqa: PLC0415
            from clio_agent.gact.lazy_routes import ensure_group_mounted  # noqa: PLC0415
            from clio_agent.gact.native_storage import register_native_storage  # noqa: PLC0415
            from clio_agent.gact.native_tools import NativeTools  # noqa: PLC0415

            ensure_group_mounted(app, "connected_storage")
            native = NativeTools(
                history, authorize, recovery, admission=conversations.require_admission
            )
            register_native_storage(
                native.roots["storage"],
                native.work["storage"],
                app,
                native=native,
            )
            return native, BuiltinBoundary(app, authorize)

        # Own entry and exit in the same task so anyio/ContextVar tokens reset in the
        # context that created them.
        native_stack = AsyncExitStack()
        try:

            async def _enter() -> None:
                native, boundary = await asyncio.to_thread(_build)
                app.state.native_tools = await native_stack.enter_async_context(native)
                app.state.builtin_boundary = await native_stack.enter_async_context(boundary)

            await boot_timing.timed(app, "native_tools", _enter())
        except asyncio.CancelledError:
            with suppress(BaseException):
                await native_stack.aclose()
            if not native_ready.done():
                native_ready.cancel()
            raise
        except BaseException as error:
            cleanup_errors: list[BaseException] = []
            try:
                await native_stack.aclose()
            except BaseException as cleanup_error:
                cleanup_errors.append(cleanup_error)
            failure: BaseException = (
                BaseExceptionGroup("Native tools startup failed", [error, *cleanup_errors])
                if cleanup_errors
                else error
            )
            if not native_ready.done():
                native_ready.set_exception(failure)
                native_ready.exception()
            return (failure,)
        if not native_ready.done():
            native_ready.set_result(None)
        await native_stop.wait()
        try:
            await native_stack.aclose()
        except BaseException as error:
            logger.exception("Task runtime resource close failed method=aclose")
            return (error,)
        return ()

    _abort_if_stopping(stopping)
    native_tools_task = asyncio.create_task(_run_native_tools(), name="clio-native-tools")
    app.state.native_tools_task = native_tools_task
    if not getattr(app.state, "server_boot", False):
        await asyncio.shield(native_ready)
    _abort_if_stopping(stopping)
    # Native and external work left open is reattached per conversation by the
    # obligations lane (conversation_recovery.restore_session), not at startup.
    conversations.start()
    if not history.requires_recovery:
        # Work left open at the last stop is an obligation: only the conversations that
        # hold some wait, and it resumes in the background once startup is done.
        obligations = Obligations(conversations)
        await boot_timing.timed(app, "obligations_held", obligations.hold())
        _abort_if_stopping(stopping)
        app.state.obligations = obligations

        async def _run_obligations() -> None:
            try:
                if getattr(app.state, "server_boot", False):
                    await obligations.wait_for_slot()
                await boot_timing.timed(app, "obligations", obligations.run())
            except BaseException as error:
                obligations.abort(error)
                raise

        app.state.obligations_task = asyncio.create_task(
            _run_obligations(), name="clio-obligations"
        )
    app.state.science_log_reads = set()


async def close(
    app: Any, *, defer_external_subprocesses: bool = False
) -> tuple[BaseException, ...]:
    """Retire effects first; return independent cleanup errors for final lifespan reporting."""
    chat_core_mount_task = getattr(app.state, "chat_core_mount_task", None)
    if chat_core_mount_task is not None and not chat_core_mount_task.done():
        chat_core_mount_task.cancel()
    conversations = getattr(app.state, "conversations", None)
    if conversations is not None:
        conversations.close_admission()
    science_log_reads = getattr(app.state, "science_log_reads", None)
    app.state.science_log_reads = None
    obligations_task = getattr(app.state, "obligations_task", None)
    if obligations_task is not None and not obligations_task.done():
        obligations_task.cancel()
        await asyncio.wait({obligations_task})
    native_ready = getattr(app.state, "native_tools_ready", None)
    native_tools_task = getattr(app.state, "native_tools_task", None)
    if (
        native_tools_task is not None
        and not native_tools_task.done()
        and (native_ready is None or not native_ready.done())
    ):
        native_tools_task.cancel()
        await asyncio.wait({native_tools_task})
    native = getattr(app.state, "native_tools", None)
    if native is not None:
        await native.request_shutdown()
    if conversations is not None:
        await conversations.shutdown()
    # Science-log views also read workspace files, so they run concurrently
    # off the Core writer but must finish before its stores are released.
    for settled in tuple(science_log_reads or ()):
        await settled.wait()
    # A cancelled HTTP request can still be minting a report or retiring its
    # writer after the model turn drained. Both need the live stores below.
    for attempt in tuple(getattr(app.state, "study_report_writes", {}).values()):
        await attempt.settled.wait()
    if conversations is not None:
        await conversations.drain_controls()
    errors: list[BaseException] = []
    if native is not None:
        errors.extend(await native.settle_shutdown())
    from clio_agent.gact import code_task_reporting  # noqa: PLC0415
    from clio_agent.gact.artifacts.version_pacing import flush_pending  # noqa: PLC0415

    # A file version a background script's registration deferred is recorded, not lost,
    # a script's queued notifies are sent, and an open stream's rows are written as its
    # last version. Each runs even when another failed; their errors are reported.
    streams = getattr(app.state, "streams", None)
    for name, retire in (
        ("deferred_versions", flush_pending),
        ("queued_notifies", partial(code_task_reporting.flush_all, app)),
        ("streams", streams.close if streams is not None else None),
    ):
        if retire is not None:
            try:
                await asyncio.to_thread(retire)
            except BaseException as error:
                logger.exception("Task runtime retirement failed step=%s", name)
                errors.append(error)
    question_events = getattr(app.state, "question_events", None)
    native_stop = getattr(app.state, "native_tools_stop", None)
    stack = getattr(app.state, "task_resource_stack", None)
    external = getattr(app.state, "external_tasks", None)
    recovery = getattr(app.state, "task_recovery", None)
    if question_events is not None:
        try:
            await question_events.close()
        except BaseException as error:
            logger.exception("Task runtime resource close failed method=close")
            errors.append(error)
    if native_stop is not None:
        native_stop.set()
    if native_tools_task is not None:
        try:
            native_errors = await native_tools_task
            if isinstance(native_errors, tuple):
                errors.extend(native_errors)
        except asyncio.CancelledError:
            pass
        except BaseException as error:
            logger.exception("Task runtime resource close failed method=native_tools")
            errors.append(error)
    for resource, method in (
        (getattr(app.state, "external_agents", None), "aclose"),
        (stack, "aclose"),
    ):
        if resource is not None:
            try:
                await getattr(resource, method)()
            except BaseException as error:
                logger.exception("Task runtime resource close failed method=%s", method)
                errors.append(error)
    if external is not None:
        try:
            await external.close(defer_subprocess_retirement=defer_external_subprocesses)
        except BaseException as error:
            logger.exception("Task runtime resource close failed method=close")
            errors.append(error)
    if recovery is not None:
        try:
            await recovery.drain()
        except BaseException as error:
            logger.exception("Task runtime resource close failed method=drain")
            errors.append(error)
    history = getattr(app.state, "task_history", None)
    if history is not None:
        history.observation_committed = None
        try:
            await history.io.close()
        except BaseException as error:
            logger.exception("Task runtime Core I/O retirement failed")
            errors.append(error)
    return tuple(errors)
