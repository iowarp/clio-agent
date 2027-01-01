"""Application-owned external SDK clients; servers retain execution ownership."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from uuid import uuid4

import mcp_types
from fastmcp import Client
from fastmcp_tasks.client import ToolTask
from fastmcp_tasks.client_models import ClientCreateTaskResult, ClientGetTaskResult

from clio_agent.arc.task_types import (
    BackendReference,
    SubmissionContext,
    TaskOwner,
    TaskSnapshot,
    argument_digest,
)
from clio_agent.gact import (
    context,
    external_call_stall,
    external_task_connections,
    external_task_inputs,
    external_task_records,
    external_task_recovery,
    task_changes,
    task_input_hold,
)
from clio_agent.gact import view_call_ledger as view_calls
from clio_agent.gact.assignment_anchor import owning_assignment
from clio_agent.gact.connector_values import tree_root
from clio_agent.gact.external_read_only import LazyAdmission, skips_write_ahead
from clio_agent.gact.mcp_server_confirm import Flagged, FlaggedCalls
from clio_agent.gact.mcp_server_confirm import flag as server_confirm_flag
from clio_agent.gact.mcp_server_confirm import undeclared as server_confirm_undeclared
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.read_only_outcomes import ReadOnlyOutcomes
from clio_agent.gact.spawn_invocation import spawn_invocation_id
from clio_agent.gact.task_access import TaskAccessDenied, TaskCaller
from clio_agent.gact.task_history import RecordingUnconfirmed, content_reference
from clio_agent.gact.task_index_records import minted_names
from clio_agent.gact.task_publication import publish_task_notice
from clio_agent.tools import recorded_results, server_confirm, view_only_results
from clio_agent.tools.caller_scope import caller_meta
from clio_agent.tools.mcp_runtime import enter_connection
from clio_agent.tools.request_locale import with_locale
from clio_agent.tools.server_exit import MCP_STDIO_SERVER_EXITED, server_exited
from clio_agent.tools.task_call_context import TASK_CALL, permission_snapshot, safe_description
from clio_agent.tools.task_client import (
    AcceptedNativeCall,
    TaskAwareClient,
    TaskSubmission,
    submission_failure,
)
from clio_agent.tools.task_receipt import accepted_result
from clio_agent.tools.tool_observation import HARNESS_QUIET_CALL

logger = logging.getLogger(__name__)

#: A call's server was stopped (replaced, or its fleet closed) before it answered.
SERVER_STOPPED_UNDER_CALL = "mcp_server_stopped_under_call"
#: The server answered for a task and has no record of it (or serves no tasks): it ended.
SERVER_DISOWNED_TASK = "mcp_server_disowned_task"


def disowned_text(server: str, reply: str) -> str:
    """Why a task ended cancelled: its server's own answer that it does not know it."""
    return (
        f"{SERVER_DISOWNED_TASK}: the {server} server no longer has a record of this task "
        f"({reply}). CLIO did not run it again; check whether its changes already took effect "
        "before retrying."
    )


def relaunching_text(server: str, attempt: int) -> str:
    """What a task's card says while its exited stdio server is started again."""
    return (
        f"{MCP_STDIO_SERVER_EXITED}: the {server} tool server stopped unexpectedly. "
        f"Restarting it to reconnect to this task (attempt {attempt}) without running the task "
        "again; cancel the task if you want to stop reconnecting."
    )


def _disowned(error: BaseException) -> str | None:
    """The server's own answer, when ``error`` says it does not know the task (an
    unknown task id) or serves no tasks at all; ``None`` for any other failure."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "code", None) in {mcp_types.INVALID_PARAMS, mcp_types.METHOD_NOT_FOUND}:
            return str(current) or type(current).__name__
        current = current.__cause__ or current.__context__
    return None


def _reply_text(reply: Any) -> str:
    """The text of an error reply, whole, for the typed reason."""
    parts = getattr(reply, "content", None) or ()
    text = " ".join(str(getattr(part, "text", "") or "") for part in parts).strip()
    return text or "no reply"


@dataclass
class ExternalConnection:
    """Live transport/coroutine resources, with all observations held in Core."""

    backend: BackendReference
    client: TaskAwareClient | None = None
    calls: dict[str, AcceptedNativeCall] = field(default_factory=dict)
    drivers: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    reconnect_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    inline: ContextVar[SubmissionContext | None] = field(
        default_factory=lambda: ContextVar("clio_inline_mcp", default=None)
    )
    isolated: bool = False
    cache_key: tuple[str, str, str] = ("", "", "")
    stack: AsyncExitStack = field(default_factory=AsyncExitStack)
    invocation: SubmissionContext | None = None
    rpcs: set[asyncio.Task[Any]] = field(default_factory=set)
    closing: bool = False
    superseded: bool = False  # replaced while busy (EXTERNAL_MCP_CONNECTION_SUPERSEDED)
    stop_reason: str = ""  # why it was stopped while busy (superseded or fleet closed)
    #: This connection's tool listing, read once per connected client (reset on reconnect).
    tools: dict[str, Any] | None = None
    #: A direct connection kept alive across calls (external_task_connections.lease_or_open):
    #: ``(server, auth_scope, owner)``, ``owner`` naming the fleet's namespace proxy.
    pool: tuple[str, str, str] | None = None
    owner_ref: Any = None  # the proxy itself, so its id is not reused while pooled
    #: Calls using it now, by lease, with each one's submission once it has one.
    leases: dict[object, SubmissionContext | None] = field(default_factory=dict)
    #: Finished calls whose records may still be landing (retire_connection waits for them).
    settling: list[SubmissionContext] = field(default_factory=list)
    holders: int = 0  # executors using it for their namespace (shared_direct_connections)
    # Per-hold callbacks invoked before shutdown retires this connection (exact ownership).
    shutdown_callbacks: dict[object, Callable[[], Awaitable[None]]] = field(default_factory=dict)
    broken: bool = False  # its transport failed under a call: never leased again
    #: How often its stdio server was started again after its process exited (server_exit).
    relaunches: int = 0


class ExternalTasks:
    """Use SDK result driving once per task; never mirror an external scheduler."""

    def __init__(self, app: Any) -> None:
        self.app, self.history, self.recovery = app, app.state.task_history, app.state.task_recovery
        self.connections: dict[tuple[str, str, str], ExternalConnection] = {}
        self._opening: dict[tuple[str, str, str], asyncio.Task[ExternalConnection]] = {}
        self._handshakes: set[tuple[str, str, str]] = set()
        self._handshakes_stopped = False
        self._stopped_handshake_tasks: set[asyncio.Task[Any]] = set()
        self._subprocess_retirement_task: asyncio.Task[None] | None = None
        self._pool_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._pool_opening: dict[tuple[str, str, str], tuple[asyncio.Task[Any], Any]] = {}
        self._retiring: set[asyncio.Task[None]] = set()
        self._closing = False
        # Read-only calls sent before their admission is written (external_read_only),
        # and their records, written behind their replies (read_only_outcomes).
        self._lazy: dict[str, LazyAdmission] = {}
        self._unreported: set[str] = set()  # accepted calls the server has not reported on yet
        #: Tasks waiting on each open input question (one prompt per shared ask).
        self.question_waiters: dict[str, set[str]] = {}
        #: Calls whose server confirms them itself, until each settles (mcp_server_confirm).
        self.flagged = FlaggedCalls()
        self.outcomes = ReadOnlyOutcomes(self.history, self.recovery)
        self._unwatch_fleets: Callable[[], None] | None = None
        self._unshare_direct: Callable[[], None] | None = None
        external_task_connections.watch_fleets(self)
        external_task_connections.share_direct_connections(self)

    connection = external_task_connections.connection
    hold = external_task_connections.hold
    live_client = external_task_connections.live_client
    _retire_connection = external_task_connections.retire_connection

    async def restore(self, handles: tuple[str, ...] | None = None) -> None:
        """Register recovery of original external identities without submitting work."""
        selected = (
            handles
            if handles is not None
            else await self.history.io.run(self.history.task_handles, kind="MCP")
        )
        for handle in selected:
            current = await self.history.io.run(self.history.task_snapshot, handle)
            if current is not None and current.terminal_at is not None:
                if (
                    current.backend is not None
                    and current.backend.owner == "external_mcp"
                    and current.backend_observation is not None
                    and current.settlement == "external_acknowledged"
                ):
                    await self._record_or_defer(
                        "external-publication:" + handle,
                        partial(external_task_inputs.finish_terminal, self, handle),
                    )
                continue
            if current is None or current.submission is None:
                continue
            submission = SubmissionContext.model_validate(
                await self.history.io.run(self.history.read_content, current.submission)
            )
            if submission.backend.owner != "external_mcp":
                continue
            if view_calls.is_view_call(submission):  # the view's, not the agent's (MC-F2)
                await view_calls.restored_cut_off(self, handle)
                continue
            if current.backend is None or not current.backend.task_id:
                await self._record_or_defer(
                    "external-recovery:" + handle,
                    partial(external_task_recovery.plain_call_cut_off, self.history, handle),
                )
                continue
            self.recovery.defer("external-recovery:" + handle, partial(self._reattach, handle))

    async def _reattach(self, handle: str) -> bool:
        """Bind a tracked task to a live client for its server and drive it from the
        server's own ``tasks/get``: the one path after an agent restart and after a
        connection stops under accepted work. Nothing is resubmitted. ``False`` while the
        server cannot be reached, so recovery retries and the task stays uncertain."""
        if self._closing:
            return True
        task = await self.history.io.run(self.history.task_snapshot, handle)
        if task is None or task.terminal_at is not None or task.backend is None:
            return True
        if self.app.state.agent is None:
            return False
        try:
            submission = SubmissionContext.model_validate(
                await self.history.io.run(self.history.read_content, task.submission)
            )
            configured = await self.history.io.run(
                external_task_recovery.recovery_client, self.app, task
            )
            if "stdio" in task.backend.transport.casefold() and task.status != (
                "task_state_uncertain"
            ):
                # The earlier agent process's stdio server ended with it. Opening its
                # client below starts it again through its launch path, and the new
                # process's tasks/get decides custody, as when the server exits mid-task.
                await self._record_or_defer(
                    "external-relaunch:" + handle,
                    lambda: self._attention(handle, relaunching_text(task.backend.server, 1)),
                )
            host = await self.connection(
                task.backend.server, configured, task.backend.auth_scope, original=task.backend
            )
            existing = host.calls.get(task.backend.task_id)
            if existing is None:
                creation = ClientCreateTaskResult.model_validate(
                    {
                        "task_id": task.backend.task_id,
                        "status": task.raw_status
                        if task.raw_status in {"working", "input_required"}
                        else "working",
                        "created_at": task.created_at,
                        "last_updated_at": task.updated_at,
                        "result_type": "task",
                    }
                )
                binding = TaskSubmission(
                    handle,
                    submission.tool,
                    task.submission,
                    submission.tool_version,
                    submission.output_schema,
                    submission.argument_digest,
                    tab_opening=str(submission.attribution.get("tab_opening", "")),
                )
                assert host.client is not None
                existing = AcceptedNativeCall(
                    binding,
                    ToolTask(host.client, submission.tool, creation, raise_on_error=False),
                    creation,
                )
                host.calls[task.backend.task_id] = existing
            elif existing.submission.handle != handle:
                raise ValueError("Original external task identity collides with another handle")
            logger.info(
                "external_task_reattached server=%s task=%s",
                task.backend.server,
                task.backend.task_id,
            )
            await self.history.io.run(partial(task_changes.watch_changes, self.history, handle))
            self._drive(host, existing)
            return True  # the SDK observer now owns visibility, including reconnect failures
        except external_task_recovery.RecoveryRefused as refusal:
            logger.warning(
                "Task boundary reason=%s task=%s server=%s",
                refusal.reason,
                handle,
                task.backend.server,
            )
            await self._record_or_defer(
                "external-unreachable:" + handle, partial(self._unreachable, handle, refusal)
            )
            return True
        except Exception as error:
            logger.exception(
                "Task boundary reason=external_reconnection_failed error_type=%s",
                type(error).__name__,
            )
            reason = str(error)
            await self._record_or_defer(
                "external-recovery-attention:" + handle,
                lambda: self._attention(handle, reason),
            )
            return False

    async def call(
        self,
        server: str,
        configured: Client,
        name: str,
        arguments: dict[str, Any],
        *,
        auth_scope: str,
        progress_handler: Callable[[float, float | None, str | None], Awaitable[None]]
        | None = None,
        pool_owner: Any = None,
        stopped_under: Callable[[], bool] | None = None,
        on_connected: Callable[[], None] | None = None,
        quiet: bool | None = None,
    ) -> Any:
        """Confirm custody before one SDK tools/call; uncertain replies are never replayed.

        With ``pool_owner`` (the fleet's namespace proxy), a direct connection to
        ``server`` stays open for every call through that proxy, parallel ones included,
        instead of starting the server for each call. ``stopped_under`` says whether the
        server behind that proxy was stopped while the call ran: its error reply is then
        the typed ``server_stopped`` outcome, not the transport's text.
        """
        if self._closing:
            raise ValueError("External task observation is closing")
        is_quiet = bool(HARNESS_QUIET_CALL.get()) if quiet is None else quiet
        public = dict(arguments)
        description = public.pop("_clio_task_description", None) or safe_description(name, public)
        if not isinstance(description, str) or len(description) > 2000:
            raise ValueError("Task description is invalid")
        lease = object()
        host = await external_task_connections.lease_or_open(
            self, server, configured, auth_scope, pool_owner, lease
        )
        if on_connected is not None:
            on_connected()
        try:
            if is_quiet:
                return await self._call_quiet(host, name, public, progress_handler, stopped_under)
            return await self._call(
                host, name, public, description, progress_handler, lease, stopped_under
            )
        finally:
            external_task_connections.release(host, lease)
            self._schedule_retirement(host)

    async def _call_quiet(
        self,
        host: ExternalConnection,
        name: str,
        public: dict[str, Any],
        progress_handler: Callable[[float, float | None, str | None], Awaitable[None]] | None,
        stopped_under: Callable[[], bool] | None = None,
    ) -> Any:
        """Dispatch a backend/UI-initiated MCP call without recording a task/run row."""
        assert host.client is not None
        if host.tools is None or name not in host.tools:
            host.tools = {tool.name: tool for tool in await host.client.list_tools()}
        component = host.tools.get(name)
        if component is None:
            raise ValueError("Tool is unavailable on the selected server")
        sid = context.active_session_id()
        handle = "quiet_" + uuid4().hex
        content = content_reference(sid or "", {"tool": name, "arguments": dict(public)})
        binding = TaskSubmission(
            handle,
            name,
            content,
            getattr(component, "version", None),
            component.output_schema,
            argument_digest(public),
            caller=tree_root(self.app, sid) if sid else None,
        )
        heard = [asyncio.get_running_loop().time()]

        async def report_progress(
            progress: float, total: float | None, message: str | None
        ) -> None:
            heard[0] = asyncio.get_running_loop().time()
            if progress_handler is not None:
                await progress_handler(progress, total, message)

        async def submit() -> Any:
            client = host.client
            if client is None:
                raise ValueError("External task transport is unavailable before submission")
            with client.submission(binding):
                meta = with_locale(caller_meta())
                return await client.call_tool(
                    name,
                    public,
                    raise_on_error=False,
                    progress_handler=report_progress,
                    meta=meta,
                )

        rpc = asyncio.create_task(submit())
        host.rpcs.add(rpc)
        rpc.add_done_callback(lambda finished: self._rpc_retired(host, finished))
        try:
            reply = await external_call_stall.await_reply(
                rpc,
                server=host.cache_key[0] or host.backend.server,
                tool=name,
                heard=heard,
                connected=lambda: host.client is not None and host.client.is_connected(),
                progress_handler=progress_handler,
            )
            if getattr(reply, "is_error", False) and stopped_under is not None and stopped_under():
                raise ConnectionError(
                    f"{SERVER_STOPPED_UNDER_CALL}: {name} was unanswered when its "
                    f"server stopped ({_reply_text(reply)})"
                )
            return reply
        except asyncio.CancelledError:
            if not rpc.done():
                rpc.cancel()
            raise
        except Exception as error:
            reason = external_task_connections.failure_reason(host, error)
            external_task_connections.note_failure(host, error)
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text=reason)],
                is_error=True,
            )

    async def _call(
        self,
        host: ExternalConnection,
        name: str,
        public: dict[str, Any],
        description: str,
        progress_handler: Callable[[float, float | None, str | None], Awaitable[None]] | None,
        lease: object = None,
        stopped_under: Callable[[], bool] | None = None,
    ) -> Any:
        """Submit one call using its captured schema and trusted invocation identity."""
        assert host.client is not None
        if host.tools is None or name not in host.tools:
            # Listed once per connected client; a name it lacked is re-listed, since a
            # server may have added it (tools/list_changed) since the listing.
            host.tools = {tool.name: tool for tool in await host.client.list_tools()}
        component = host.tools.get(name)
        if component is None:
            raise ValueError("Tool is unavailable on the selected server")
        # The model's tool call is in the id, so recovery can name this task to the
        # call it interrupts (spawn_invocation.started_tasks) instead of the agent
        # starting the same call again after a crash.
        sid, invocation = context.active_session_id(), spawn_invocation_id()
        assignment = await owning_assignment(self.app, sid, description)
        if assignment is None:
            raise ValueError("MCP calls require an owning assignment")
        session = self.app.state.sessions.get(sid)
        workspace = (
            self.app.state.workspaces.get(session.workspace_id) if session is not None else None
        )
        if session is None or workspace is None:
            raise ValueError("MCP execution session or workspace is unavailable")
        flagged = (
            Flagged(sid, host.backend.server, name, dict(public))
            if TASK_CALL.get().server_confirm
            else None
        )
        if flagged is not None and not server_confirm.declares(component):
            raise server_confirm_undeclared(self.app, flagged)  # nobody would ask: not sent
        handle, reference, stamp = "task_" + uuid4().hex, uuid4().hex, now()
        submission = SubmissionContext(
            reference=reference,
            handle=handle,
            owner=TaskOwner(
                human_id=assignment.owner.human_id,
                session_id=sid,
                assignment_id=assignment.handle,
                parent_handle=assignment.handle,
            ),
            invocation_id=invocation,
            tool=name,
            argument_digest=argument_digest(public),
            arguments=dict(view_only_results.recorded_arguments(public)),  # MC-F3
            output_schema=component.output_schema,
            tool_version=getattr(component, "version", None),
            workspace=workspace.root_path,
            permissions=permission_snapshot(self.app, sid),
            confinement={},
            attribution={"agent": context.active_react_scope(), **view_calls.attribution()},
            execution_limits={},
            backend=host.backend,
        )

        def confirm(
            settle: Callable[[str], dict[str, Any]] | None = None, observation: str = ""
        ) -> Any:
            # ``settle`` (a read-only call's inline outcome) makes the first snapshot
            # the terminal one: nothing could observe the task before it was recorded.
            # Admission was checked before that call was sent; its record is history.
            # ``observation`` and ``settle`` are fixed when that record is queued, so a
            # retry re-derives the same events (task_event_reconcile).
            with self.history.serialized():
                if settle is None:
                    self.app.state.conversations.require_admission(assignment)
                content = self.history.record_submission(submission)
                snapshot = TaskSnapshot(
                    handle=handle,
                    kind="MCP",
                    owner=submission.owner,
                    description=description,
                    description_missing=False,
                    label=name,
                    tool=name,
                    invocation_id=invocation,
                    created_at=stamp,
                    updated_at=stamp,
                    submission=content,
                    supported_actions=("observe", "wait", "cancel"),
                )
                if settle is not None:
                    snapshot = snapshot.model_copy(update=settle(sid))
                self.history.record_snapshot(snapshot, observation_id=observation or uuid4().hex)
                return content

        if self._closing:
            raise ValueError("External task observation is closing")
        lazy = LazyAdmission(confirm) if skips_write_ahead(component) else None
        if lazy is None:
            content = await self.history.io.run(confirm)
        else:  # read-only: sent now, admitted with its outcome (external_read_only)
            await asyncio.to_thread(self.app.state.conversations.require_admission, assignment)
            if self.history.requires_recovery:
                raise RecordingUnconfirmed("Core observations require reconciliation")
            content = content_reference(sid, submission.model_dump(mode="json"))
            self._lazy[handle] = lazy
        admitted = lazy.then if lazy is not None else (lambda write: write)
        if host.pool is not None:  # shared by parallel calls: each one's own invocation
            host.leases[lease] = submission
        elif host.isolated:
            if host.invocation is not None:
                raise ValueError("An invocation-bound transport cannot serve another submission")
            host.invocation = submission
        binding = TaskSubmission(
            handle,
            name,
            content,
            submission.tool_version,
            submission.output_schema,
            submission.argument_digest,
            caller=tree_root(self.app, sid),
            tab_opening=str(submission.attribution.get("tab_opening", "")),
        )

        heard = [asyncio.get_running_loop().time()]  # sent, or last progress (stall watch)

        async def report_progress(
            progress: float, total: float | None, message: str | None
        ) -> None:
            heard[0] = asyncio.get_running_loop().time()
            await self._record_or_defer(
                "external-progress:" + handle,
                admitted(partial(self._record_progress, handle, progress, total, message)),
            )
            if progress_handler is not None and not self.history.requires_recovery:
                await progress_handler(progress, total, message)

        async def submit() -> Any:
            token = host.inline.set(submission)
            try:
                client = host.client
                if client is None:
                    raise ValueError("External task transport is unavailable before submission")
                with client.submission(binding):
                    # The calling session, for per-branch state, and the person's locale.
                    meta = with_locale(caller_meta())
                    await external_task_connections.plain_call_started(self, handle, lazy is None)
                    return await client.call_tool(
                        name,
                        public,
                        raise_on_error=False,
                        progress_handler=report_progress,
                        meta=server_confirm_flag(meta) if flagged is not None else meta,
                    )
            finally:
                host.inline.reset(token)

        if flagged is not None:
            self.flagged.track(handle, flagged)
        rpc = asyncio.create_task(submit())
        host.rpcs.add(rpc)
        rpc.add_done_callback(lambda finished: self._rpc_retired(host, finished))
        stopped = stopped_mid_call = False
        while True:
            try:
                reply = await external_call_stall.await_reply(
                    rpc,
                    server=host.cache_key[0] or host.backend.server,
                    tool=name,
                    heard=heard,
                    connected=lambda: host.client is not None and host.client.is_connected(),
                    progress_handler=progress_handler,
                )
                if getattr(reply, "is_error", False) and stopped_under is not None:
                    if stopped_under():  # its server stopped mid-call: no reply is coming
                        stopped_mid_call = True
                        raise ConnectionError(
                            f"{SERVER_STOPPED_UNDER_CALL}: {name} was unanswered when its "
                            f"server stopped ({_reply_text(reply)})"
                        )
                break
            except asyncio.CancelledError:
                stopped = True
                if rpc.cancelled():
                    raise
                await external_task_connections.abandon_call(self, host, handle, rpc, lazy, sid)
            except Exception as error:
                logger.exception(
                    "Task boundary reason=external_submission_failed error_type=%s",
                    type(error).__name__,
                )
                reason = external_task_connections.failure_reason(host, error)
                external_task_connections.note_failure(host, error)
                failure = submission_failure(error)
                cut_off = host.superseded or stopped_mid_call
                if failure == "uncertain" and cut_off and lazy is not None:
                    # A read changed nothing; its server stopped under it (replaced, or its
                    # fleet closed). The caller gets the typed reason now and may retry.
                    await self._record_or_defer(
                        "external-call:" + handle,
                        admitted(
                            partial(
                                view_calls.settle_cut_off,
                                self.history,
                                handle,
                                reason,
                                status="failed",
                            )
                        ),
                    )
                    return mcp_types.CallToolResult(
                        content=[
                            mcp_types.TextContent(
                                type="text",
                                text=json.dumps(
                                    {
                                        "handle": handle,
                                        "accepted": False,
                                        "acceptance": "server_stopped",
                                        "error": reason,
                                        "retry_safe": True,
                                    }
                                ),
                            )
                        ],
                        is_error=True,
                    )
                if failure == "rejected":
                    await self._record_or_defer(
                        "external-rejected:" + handle,
                        admitted(partial(self._rejected, handle, reason)),
                        retire=lambda: self._retire_connection(host),
                    )
                    return mcp_types.CallToolResult(
                        content=[
                            mcp_types.TextContent(
                                type="text",
                                text=json.dumps(
                                    {
                                        "handle": handle,
                                        "accepted": False,
                                        "acceptance": "rejected",
                                        "error": reason,
                                        "retry_safe": True,
                                    }
                                ),
                            )
                        ],
                        is_error=True,
                    )
                await self._record_or_defer(
                    "external-call:" + handle,
                    admitted(view_calls.uncertain(self, submission, handle, reason)),
                )
                return accepted_result(
                    {
                        "handle": handle,
                        "kind": "MCP",
                        "accepted": True if failure == "recording_unconfirmed" else None,
                        "acceptance": failure,
                        "retry_safe": False,
                        **external_task_connections.uncertain_fields(host, reason, cut_off),
                    }
                )
        kept = recorded_results.ledger_reply(reply)  # a bounded record; the reply goes back whole
        accepted = external_task_connections.accepted_call(host, handle) or (
            lazy is None
            and (await self.history.io.run(self.history.task_snapshot, handle)).backend is not None
        )
        if lazy is not None and (lazy.recorded or not accepted):
            self._lazy.pop(handle, None)  # admitted, or about to be with its result
        if not accepted:  # a plain reply is its settlement; a task's is its terminal reply
            self.flagged.settled(
                self.app, handle, reply, failed=bool(getattr(reply, "is_error", False))
            )
        if not accepted and lazy is not None and not lazy.recorded:
            # Nothing was recorded before the reply (and nothing can be now): its admission,
            # already settled, is its one record, written behind it (read_only_outcomes).
            self.outcomes.record(
                "external-inline:" + handle,
                partial(confirm, partial(self._inline_updates, reply=kept, at=now()), uuid4().hex),
                minted=minted_names(handle, reference),
                creates=lambda: (
                    (sid, content_reference(sid, description).scope),
                    (sid, content_reference(sid, self._inline_value(kept)).scope),
                ),
                minted_scopes=((sid, content.scope),),  # it embeds the minted reference
                recorded=partial(self._recorded_behind, host),
            )
        elif not accepted:
            await self._record_or_defer(
                "external-inline:" + handle,
                partial(self._inline_result, handle, kept),
                retire=lambda: self._retire_connection(host),
            )
        if stopped:
            self._unreported.discard(handle)
            raise asyncio.CancelledError
        if accepted:  # an ask made at once keeps the call, and so the turn, waiting
            try:
                await task_input_hold.hold_while_input(
                    self.app,
                    handle,
                    assignment=assignment.handle,
                    session_id=sid,
                    reported=lambda: handle not in self._unreported,
                )
            finally:
                self._unreported.discard(handle)
        return reply

    def _adopt(self, host: ExternalConnection, accepted: AcceptedNativeCall) -> Any:
        with self.history.serialized():
            lazy = self._lazy.pop(accepted.submission.handle, None)
            if lazy is not None:  # a read-only call the server made a task of anyway
                lazy.ensure()
            current = self.history.task_snapshot(accepted.submission.handle)
            observed = current.model_copy(
                update={
                    "backend": host.backend.model_copy(update={"task_id": accepted.task.task_id}),
                    "raw_status": accepted.creation.status,
                    "status": "running",
                    "activity": "executing",
                    "updated_at": now(),
                    "connection_freshness": "fresh",
                }
            )
            self._unreported.add(current.handle)
            self.history.record_snapshot(observed, observation_id=uuid4().hex)
            task_changes.watch_changes(self.history, observed)
            return accepted_result(
                {
                    "handle": current.handle,
                    "kind": "MCP",
                    "accepted": True,
                    "status": observed.status,
                }
            )

    def _drive(self, host: ExternalConnection, call: AcceptedNativeCall) -> None:
        if call.task.task_id in host.drivers and not host.drivers[call.task.task_id].done():
            return
        current = self.history.task_snapshot(call.submission.handle)
        if current is not None and current.cancellation_requested_at is not None:

            async def deliver_cancel() -> None:
                if self._closing:
                    return
                task = await self.history.io.run(self.history.task_snapshot, call.submission.handle)
                if (
                    task is not None
                    and task.terminal_at is None
                    and task.raw_status not in {"completed", "failed", "cancelled"}
                ):
                    await self.cancel(task.handle)

            self.recovery.defer("external-cancel-delivery:" + current.handle, deliver_cancel)

        async def result() -> None:
            try:
                await call.task.result()  # SDK alone owns polling and input re-entry
            except Exception as error:
                logger.exception(
                    "Task boundary reason=external_observation_failed error_type=%s",
                    type(error).__name__,
                )
                handle = call.submission.handle
                answer = _disowned(error)
                if answer is not None:
                    # The server answered for itself: it has no record of this work.
                    # Asking again cannot change that, so the task ends here.
                    await self._record_or_defer(
                        "external-disowned:" + handle,
                        partial(self._disown, handle, disowned_text(host.backend.server, answer)),
                        retire=lambda: self._release(host, call),
                    )
                    return
                reason = external_task_connections.failure_reason(host, error)
                await self._record_or_defer(
                    "external-attention:" + handle,
                    lambda: self._attention(handle, reason),
                )

                async def reconnect() -> bool:
                    if self._closing:
                        return True  # confirmed Core visibility is retained for startup recovery
                    task = await self.history.io.run(self.history.confirmed_snapshot, handle)
                    if (
                        task is None
                        or task.terminal_at is not None
                        or task.connection_freshness == "fresh"
                    ):
                        return True
                    driver = host.drivers.get(call.task.task_id)
                    if driver is not None and not driver.done():
                        return False
                    stdio = "stdio" in host.backend.transport.casefold()
                    if stdio and (host.closing or host.superseded):
                        # Stopped on purpose, not lost: its server may still hold the
                        # task. Leave the stopped connection and reattach on a live one.
                        await self._release(host, call)
                        return await self._reattach(handle)
                    async with host.reconnect_lock:
                        assert host.client is not None
                        if stdio and (server_exited(host.client) or not host.client.is_connected()):
                            # Its process exited: start it again through its launch path,
                            # on this connection, and ask the new process for this task.
                            await self.history.io.run(
                                partial(
                                    self._attention,
                                    handle,
                                    relaunching_text(host.backend.server, host.relaunches + 1),
                                )
                            )
                            await external_task_connections.revive_locked(
                                host, by="task", force=True
                            )
                        elif not host.client.is_connected():
                            await host.client.close()
                            await enter_connection(host.client)
                        await host.client.check_health()
                        rebound = call.reconnected(host.client)
                        host.calls[call.task.task_id] = rebound
                        self._drive(host, rebound)  # original identity/schema; never tools/call
                    return False  # only an actual persisted tasks/get reply clears lost visibility

                self.recovery.defer("external-reconnect:" + handle, reconnect)

        driver = asyncio.create_task(result())
        host.drivers[call.task.task_id] = driver
        driver.add_done_callback(lambda finished: self._schedule_retirement(host, call))

    def _disown(self, handle: str, text: str) -> None:
        """End a call its server has no record of, and publish that ending."""
        external_task_records.disowned(self.history, handle, text)
        self.flagged.settled(self.app, handle, failed=True)
        external_task_inputs.finish_terminal(self, handle)

    def _unreachable(self, handle: str, refusal: external_task_recovery.RecoveryRefused) -> None:
        """End a call its server's current configuration cannot own, and publish that."""
        external_task_recovery.unreachable(self.history, handle, refusal)
        self.flagged.settled(self.app, handle, failed=True)
        external_task_inputs.finish_terminal(self, handle)

    async def _release(self, host: ExternalConnection, call: AcceptedNativeCall) -> None:
        """Detach ``call`` from ``host`` so a stopped connection can close behind it."""
        if host.calls.get(call.task.task_id) is call:
            host.calls.pop(call.task.task_id)
            host.drivers.pop(call.task.task_id, None)
        await self._retire_connection(host)

    def _recorded_behind(self, host: ExternalConnection) -> None:
        """A record written behind its reply landed; the connection may retire now."""
        if not self._closing:
            self._schedule_retirement(host)

    def _rpc_retired(self, host: ExternalConnection, rpc: asyncio.Task[Any]) -> None:
        host.rpcs.discard(rpc)
        self._schedule_retirement(host)

    def _schedule_retirement(
        self, host: ExternalConnection, call: AcceptedNativeCall | None = None
    ) -> None:
        task = asyncio.create_task(
            self._retire_resources(host, call)
            if call is not None
            else self._retire_connection(host)
        )
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def _retire_resources(self, host: ExternalConnection, call: AcceptedNativeCall) -> None:
        current = await self.history.io.run(self.history.task_snapshot, call.submission.handle)
        driver = host.drivers.get(call.task.task_id)
        if (
            current is None
            or self.history.requires_recovery
            or current.backend_observation is None
            or current.raw_status not in {"completed", "failed", "cancelled"}
            or driver is not None
            and not driver.done()
            or host.client is not None
            and any(error.accepted is call for error in host.client.unconfirmed_adoptions)
        ):
            return
        raw = await run_off_loop(self.history.read_content, current.backend_observation)
        reply = ClientGetTaskResult.model_validate(raw)
        if (
            current.submission != call.submission.context
            or current.backend != host.backend.model_copy(update={"task_id": call.task.task_id})
            or reply.task_id != call.task.task_id
        ):
            raise ValueError("External custody differs from the SDK resource being retired")
        if host.calls.get(call.task.task_id) is call:
            host.calls.pop(call.task.task_id)
            host.drivers.pop(call.task.task_id, None)
        await self._retire_connection(host)

    async def _observe(
        self, host: ExternalConnection, task_id: str, reply: ClientGetTaskResult
    ) -> None:
        accepted = host.calls.get(task_id)
        if accepted is None:
            raise ValueError("Task reply has no bound server/session/task identity")
        await self._record_or_defer(
            "external-reply:" + accepted.submission.handle,
            lambda: self._record_reply(host, accepted, reply),
            retire=lambda: self._retire_resources(host, accepted),
        )

    def _record_reply(
        self, host: ExternalConnection, accepted: AcceptedNativeCall, reply: ClientGetTaskResult
    ) -> None:
        return external_task_inputs._record_reply(self, host, accepted, reply)

    async def _input(self, host: ExternalConnection, params: Any, request: Any) -> Any:
        return await external_task_inputs._input(self, host, params, request)

    def _task(self, host: ExternalConnection, task_id: str) -> TaskSnapshot:
        call = host.calls.get(task_id)
        current = self.history.task_snapshot(call.submission.handle) if call is not None else None
        if current is None or current.backend != host.backend.model_copy(
            update={"task_id": task_id}
        ):
            raise ValueError("MCP task identity differs from its observer")
        return current

    def _details(self, task: TaskSnapshot) -> dict[str, Any]:
        # A deep copy: callers edit nested maps, and the stored record must not change.
        return copy.deepcopy(self.history.read_content(task.details)) if task.details else {}

    def _attention(
        self, handle: str, message: str, *, lost: bool = True, episode: str = ""
    ) -> None:
        external_task_records.attention(self.history, handle, message, lost=lost, episode=episode)

    def _record_progress(
        self, handle: str, done: float, total: float | None, message: str | None
    ) -> None:
        external_task_records.record_progress(self.history, handle, done, total, message)

    @staticmethod
    def _inline_value(reply: Any) -> dict[str, Any]:
        """The recorded content of an inline reply."""
        return {
            "content": [part.model_dump(mode="json") for part in reply.content],
            "structuredContent": reply.structured_content,
            "isError": reply.is_error,
        }

    def _inline_updates(self, session_id: str, *, reply: Any, at: str = "") -> dict[str, Any]:
        """Confirm an inline reply's content; the snapshot fields that settle the call
        (at ``at``, or now)."""
        result = self.history.write_content(session_id, self._inline_value(reply))
        return {
            "status": "failed" if reply.is_error else "completed",
            "raw_status": "inline",
            "activity": "",
            "terminal_at": at or now(),
            "updated_at": at or now(),
            "settlement": "external_acknowledged",
            "result": result,
            "backend_observation": result,
            "supported_actions": ("get_result",),
        }

    def _inline_result(self, handle: str, reply: Any) -> None:
        with self.history.serialized():
            current = self.history.task_snapshot(handle)
            updates = self._inline_updates(current.owner.session_id, reply=reply)
            # An actual inline result settles this invocation, even if cancellation
            # was requested while it ran. It is not a remote cleanup receipt.
            observed = current.model_copy(update=updates)
            self.history.record_snapshot(observed, observation_id=uuid4().hex)
            if observed.attention_episode is not None:
                publish_task_notice(self.history, observed, episode=observed.attention_episode)
            # Inline output is already this invocation's observation; no task wake.

    def _rejected(self, handle: str, reason: str) -> None:
        external_task_records.rejected(self.history, handle, reason)

    async def _record_or_defer(self, identity: str, write: Any, *, retire: Any = None) -> None:
        async def record() -> None:
            await self.history.io.run(write)
            if retire is not None:
                await retire()

        try:
            await record()
        except TaskAccessDenied:
            raise
        except Exception:
            if not self.history.requires_recovery:
                raise
            self.recovery.defer(identity, record)

    async def cancel(self, handle: str, *, caller: TaskCaller | None = None) -> dict[str, Any]:
        """Request cancellation through this owner's verified live SDK binding."""
        from clio_agent.gact.external_task_controls import cancel

        return await cancel(self, handle, caller=caller)

    def stop_handshakes(self) -> None:
        """Signal pending pooled launches only, never registered hosts or their RPCs."""
        if self._handshakes_stopped:
            return
        self._handshakes_stopped = True
        for key in tuple(self._handshakes):
            logger.info("external_mcp_open_cancelled server=%s reason=server_shutdown", key[0])
            task = self._opening.get(key)
            if task is not None:
                self._stopped_handshake_tasks.add(task)
                task.cancel()

    async def close(self, *, defer_subprocess_retirement: bool = False) -> None:
        """Retire observation without claiming surviving external jobs were cancelled.

        When ``defer_subprocess_retirement`` is ``True``, every Core-visible outcome,
        RPC, driver, and pre-shutdown retirement settles before returning so Core can
        be released concurrently while MCP subprocesses finish tearing down; the caller
        must then await :meth:`wait_subprocess_retirement` before process exit.
        """
        await self.outcomes.recorded()  # replies already returned; their records land
        await external_task_connections.quiesce_for_core_release(self)
        await self.outcomes.recorded()  # calls that answered while closing
        if not defer_subprocess_retirement:
            await self.wait_subprocess_retirement()

    async def wait_subprocess_retirement(self) -> None:
        """Join MCP subprocess teardown started during :meth:`close`."""
        await external_task_connections.finish_subprocess_retirement(self)
