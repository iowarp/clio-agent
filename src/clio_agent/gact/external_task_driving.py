"""Drive an accepted external call's SDK result, and retire its resources once settled.

Split out of :mod:`clio_agent.gact.external_tasks`, which binds these as its methods so its
callers and tests reach the same names.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING

import mcp_types
from fastmcp_tasks.client_models import ClientGetTaskResult

from clio_agent.gact import external_task_connections
from clio_agent.tools.mcp_runtime import enter_connection
from clio_agent.tools.server_exit import MCP_STDIO_SERVER_EXITED, server_exited
from clio_agent.tools.task_client import AcceptedNativeCall

if TYPE_CHECKING:
    from clio_agent.gact.external_tasks import ExternalConnection, ExternalTasks

logger = logging.getLogger(__name__)

#: The server answered for a task and has no record of it (or serves no tasks): it ended.
SERVER_DISOWNED_TASK = "mcp_server_disowned_task"


def disowned_text(server: str, reply: str) -> str:
    """Why a task ended cancelled: its server's own answer that it does not know it."""
    return (
        f"{SERVER_DISOWNED_TASK}: the {server} server has no record of this work. It "
        f"answered: {reply}. Nothing was resubmitted; inspect its effects before "
        "deliberately retrying."
    )


def relaunching_text(server: str, attempt: int) -> str:
    """What a task's card says while its exited stdio server is started again."""
    return (
        f"{MCP_STDIO_SERVER_EXITED}: the {server} server's process exited. Starting it again "
        f"to reattach this work (attempt {attempt}); nothing was resubmitted. Retries continue "
        "until the server answers for it; cancel the task to stop them."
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


def drive(tasks: ExternalTasks, host: ExternalConnection, call: AcceptedNativeCall) -> None:
    if call.task.task_id in host.drivers and not host.drivers[call.task.task_id].done():
        return
    current = tasks.history.task_snapshot(call.submission.handle)
    if current is not None and current.cancellation_requested_at is not None:

        async def deliver_cancel() -> None:
            if tasks._closing:
                return
            task = await tasks.history.io.run(tasks.history.task_snapshot, call.submission.handle)
            if (
                task is not None
                and task.terminal_at is None
                and task.raw_status not in {"completed", "failed", "cancelled"}
            ):
                await tasks.cancel(task.handle)

        tasks.recovery.defer("external-cancel-delivery:" + current.handle, deliver_cancel)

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
                await tasks._record_or_defer(
                    "external-disowned:" + handle,
                    partial(tasks._disown, handle, disowned_text(host.backend.server, answer)),
                    retire=lambda: tasks._release(host, call),
                )
                return
            reason = external_task_connections.failure_reason(host, error)
            await tasks._record_or_defer(
                "external-attention:" + handle,
                lambda: tasks._attention(handle, reason),
            )

            async def reconnect() -> bool:
                if tasks._closing:
                    return True  # confirmed Core visibility is retained for startup recovery
                task = await tasks.history.io.run(tasks.history.task_snapshot, handle)
                if task is not None and (
                    task.terminal_at is not None or task.connection_freshness == "fresh"
                ):
                    return True
                driver = host.drivers.get(call.task.task_id)
                if driver is not None and not driver.done():
                    return False
                stdio = "stdio" in host.backend.transport.casefold()
                if stdio and (host.closing or host.superseded):
                    # Stopped on purpose, not lost: its server may still hold the
                    # task. Leave the stopped connection and reattach on a live one.
                    await tasks._release(host, call)
                    return await tasks._reattach(handle)
                async with host.reconnect_lock:
                    assert host.client is not None
                    if stdio and (server_exited(host.client) or not host.client.is_connected()):
                        # Its process exited: start it again through its launch path,
                        # on this connection, and ask the new process for this task.
                        await tasks.history.io.run(
                            partial(
                                tasks._attention,
                                handle,
                                relaunching_text(host.backend.server, host.relaunches + 1),
                            )
                        )
                        await external_task_connections.revive_locked(host, by="task", force=True)
                    elif not host.client.is_connected():
                        await host.client.close()
                        await enter_connection(host.client)
                    await host.client.check_health()
                    rebound = call.reconnected(host.client)
                    host.calls[call.task.task_id] = rebound
                    tasks._drive(host, rebound)  # original identity/schema; never tools/call
                return False  # only an actual persisted tasks/get reply clears lost visibility

            tasks.recovery.defer("external-reconnect:" + handle, reconnect)

    driver = asyncio.create_task(result())
    host.drivers[call.task.task_id] = driver
    driver.add_done_callback(lambda finished: tasks._schedule_retirement(host, call))


async def retire_resources(
    tasks: ExternalTasks, host: ExternalConnection, call: AcceptedNativeCall
) -> None:
    current = await tasks.history.io.run(tasks.history.task_snapshot, call.submission.handle)
    driver = host.drivers.get(call.task.task_id)
    if (
        current is None
        or tasks.history.requires_recovery
        or current.backend_observation is None
        or current.raw_status not in {"completed", "failed", "cancelled"}
        or driver is not None
        and not driver.done()
        or host.client is not None
        and any(error.accepted is call for error in host.client.unconfirmed_adoptions)
    ):
        return
    raw = await tasks.history.io.run(tasks.history.read_content, current.backend_observation)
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
    await tasks._retire_connection(host)
