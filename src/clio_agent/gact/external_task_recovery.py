"""Whether a recorded external task can be reattached under its server's current
configuration, and the terminal record when it cannot.

A refusal is a verdict about configuration, not a transient failure: recovery records it
once, in the app's own words, and does not retry it.
"""

from __future__ import annotations

from functools import partial
from typing import Any
from uuid import uuid4

from fastmcp import Client

from clio_agent.arc.task_types import TaskProgress, TaskSnapshot
from clio_agent.gact.native_work import now
from clio_agent.gact.task_interruption_messages import (
    external_cut_off_message,
    is_legacy_jargon_notice,
    read_submission_arguments,
)
from clio_agent.runtime import net_refusals
from clio_agent.tools import task_scope

_UNCHANGED = (
    "CLIO did not run or cancel it again; it may still be running on that server. "
    "Check the server before retrying."
)


class RecoveryRefused(ValueError):
    """The server's current configuration cannot own a task's work."""

    def __init__(self, reason: str, text: str) -> None:
        super().__init__(f"{text}. {_UNCHANGED}")
        self.reason = reason


def recovery_client(app: Any, task: TaskSnapshot) -> Client:
    """Open the conversation's current client for the task's server, refusing one that is
    not the same server identity (:mod:`clio_agent.tools.task_scope`) or transport."""
    from clio_agent.gact.agents.tool_executor_resolution import (
        resolve_active_base_agent_tool_executor,
    )
    from clio_agent.gact.mcp_connection_observability import emit_downgrade_events_for_executor

    assert task.backend is not None
    session_id = task.owner.session_id
    executor = resolve_active_base_agent_tool_executor(
        app.state.agent,
        app=app,
        session_id=session_id,
        emit_downgrade=partial(emit_downgrade_events_for_executor, app, session_id),
    )
    inner = getattr(executor, "_async_executor", executor)
    server = task.backend.server
    spec = getattr(executor, "_clio_namespace_specs", {}).get(server)
    factory = getattr(inner, "_clio_namespace_direct_factories", {}).get(server)
    if spec is None:
        raise RecoveryRefused(
            "mcp_server_not_configured",
            f"The {server} server is no longer configured for this conversation, so CLIO "
            "cannot reattach this work",
        )
    if task.backend.auth_scope not in task_scope.recorded_scopes(server, spec):
        raise RecoveryRefused(
            "mcp_server_identity_changed",
            f"The {server} server is now declared for a different plugin, connector, address "
            "or account than this work was started under, so CLIO did not reattach it",
        )
    if factory is None:
        raise RecoveryRefused(
            "mcp_server_no_direct_client",
            f"CLIO has no direct connection to the {server} server, so it cannot reattach "
            "this work",
        )
    client = factory()
    transport = type(client.transport).__name__
    if transport != task.backend.transport:
        raise RecoveryRefused(
            "mcp_server_transport_changed",
            f"The {server} server now connects over {transport} instead of "
            f"{task.backend.transport}, so CLIO did not reattach this work",
        )
    return client


ACCEPTANCE_UNKNOWN = (
    "This tool call stopped when CLIO restarted before the server replied. "
    "CLIO did not run it again; check whether its changes already took effect before retrying."
)


def plain_call_cut_off(history: Any, handle: str) -> None:
    """End a plain (task-less) call that was in flight when CLIO stopped.

    Without a server task id nothing can be asked again after a restart, so its record
    cannot change: it ends ``interrupted`` with ``settlement: unknown`` and keeps its
    text, and opens no attention episode at the next start.
    """
    with history.serialized():
        current = history.task_snapshot(handle)
        if current is None or current.terminal_at is not None:
            return
        kept = (
            current.status == "task_state_uncertain"
            and bool(current.progress.message)
            and not is_legacy_jargon_notice(current.progress.message)
        )
        args = read_submission_arguments(history, current)
        stamp = now()
        history.record_snapshot(
            current.model_copy(
                update={
                    "status": "interrupted",
                    "activity": "",
                    "settlement": "unknown",
                    "attention_episode": None,
                    "terminal_at": stamp,
                    "updated_at": stamp,
                    "progress": TaskProgress(
                        message=current.progress.message
                        if kept
                        else external_cut_off_message(current, args)
                    ),
                    "supported_actions": (),
                }
            ),
            observation_id=uuid4().hex,
        )


def unreachable(history: Any, handle: str, refusal: RecoveryRefused) -> None:
    """End CLIO's observation of a call its server's configuration cannot own. Its effects
    are unknown, as for a native task whose runtime is gone."""
    text = str(refusal)
    with history.serialized():
        current = history.task_snapshot(handle)
        if current is None or current.terminal_at is not None:
            return
        result = history.write_content(
            current.owner.session_id,
            {
                "error": refusal.reason,
                "effects": "uncertain",
                "message": text,
                "resubmitted": False,
                "backend": current.backend.model_dump(mode="json") if current.backend else None,
            },
        )
        stamp = now()
        history.record_snapshot(
            current.model_copy(
                update={
                    "status": "interrupted",
                    "activity": "",
                    "connection_freshness": "lost",
                    "settlement": "unknown",
                    "attention_episode": None,
                    "terminal_at": stamp,
                    "updated_at": stamp,
                    "result": result,
                    "progress": TaskProgress(message=text),
                    "supported_actions": ("get_result",),
                }
            ),
            observation_id=uuid4().hex,
        )
    net_refusals.settled(handle)
