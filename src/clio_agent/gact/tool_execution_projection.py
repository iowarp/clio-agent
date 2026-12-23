"""Read views joining a submission invocation to its own durable execution task.

The transcript keeps the original RPC observation. Execution status and result
come from Core's task owner, without consuming its mail or changing model input.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from fastmcp_tasks.client import _inlined_call_tool_result
from fastmcp_tasks.client_models import ClientGetTaskResult
from pydantic import ValidationError

from clio_agent.arc.task_types import TaskSnapshot
from clio_agent.gact.evidence import _bounded_tool_call_result
from clio_agent.gact.mcp_apps import call_tool_result_to_observer
from clio_agent.gact.protocol.v3.tool_reference import bound_input, tool_reference
from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.tool_result_presentation import media_content, project_presentation
from clio_agent.tools.result_errors import structured_tool_result_error
from clio_agent.tools.task_envelope import settled_tool_result
from clio_agent.tools.task_receipt import accepted_result
from clio_agent.tools.tool_presentation import present_mcp_result

logger = logging.getLogger(__name__)

#: Tools whose calls run a script. The script's own tool calls are recorded under the
#: script call's invocation id (so they nest under it), which makes them claim that
#: invocation too; none of them is the script call's execution, so these calls are never
#: joined to a task. A background script's own task is reached through its receipt.
_SCRIPT_TOOLS = frozenset({"run_python", "run_code"})

_STATES = {
    "accepted": "pending",
    "queued": "pending",
    "running": "running",
    "working": "running",
    "active": "running",
    "input_required": "pending",
    "paused": "pending",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "unknown",
    "task_state_uncertain": "unknown",
    "unknown": "unknown",
}

#: Terminal statuses an owner reports in a tasks/get reply. Any other terminal status
#: (``interrupted``) is CLIO's own record of lost custody, so no reply exists to decode.
_REPLY_STATUSES = frozenset({"completed", "failed", "cancelled"})

_BOUNDED_PREVIEW_KEYS = frozenset(
    {
        "clio_structured_content_bounded",
        "reason",
        "original_bytes",
        "limit_bytes",
        "whole_value_in",
        "keys",
    }
)


def unwrap_call_tool_result(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Decode an MCP ``CallToolResult`` mapping into observer shape, or ``None``."""
    if "content" in raw:
        return call_tool_result_to_observer(_inlined_call_tool_result(dict(raw)))
    if "structuredContent" in raw or "structured_content" in raw:
        structured = raw.get("structuredContent", raw.get("structured_content"))
        return {
            "content": list(raw.get("content") or []),
            "structuredContent": structured,
            "isError": bool(raw.get("isError", raw.get("is_error", False))),
        }
    return None


def decode_task_observer_result(history: TaskHistory, task: TaskSnapshot) -> dict[str, Any] | None:
    """Decode the pinned standard MCP reply into observer shape, or ``None`` when empty."""
    if task.result is None:
        raise ValueError("The execution ended without a recorded result")
    reply = ClientGetTaskResult.model_validate(history.read_content(task.result))
    if (
        task.backend is None
        or reply.task_id != task.backend.task_id
        or reply.status not in _REPLY_STATUSES
        or (reply.result is None and reply.status != task.status)
    ):
        raise ValueError("The recorded result does not match this terminal execution")
    if reply.result is None:
        return None
    return unwrap_call_tool_result(reply.result)


def resolve_call_structured_result(
    app: Any,
    session_id: str,
    call_id: str,
    tool_name: str,
    structured: Any,
    completed_at: str,
) -> tuple[Any, str, str | None]:
    """Resolve a call's structured result across foreground envelopes and ``task_history``.

    Returns ``(resolved_structured, resolved_completed_at, running_handle)``;
    ``running_handle`` is non-``None`` when the backing task has not settled yet.
    """
    reply = settled_tool_result({"structuredContent": structured})
    if reply is not None:
        observed = unwrap_call_tool_result(reply)
        if observed is not None:
            inner_sc = observed.get("structuredContent")
            if isinstance(inner_sc, Mapping):
                return dict(inner_sc), completed_at, None
            if inner_sc is not None:
                return inner_sc, completed_at, None
    if (
        isinstance(structured, Mapping)
        and str(structured.get("handle") or "").startswith("task_")
        and structured.get("pending") is False
        and isinstance(structured.get("result"), Mapping)
        and "result" not in structured["result"]
    ):
        merged_fg: dict[str, Any] = {
            **dict(structured),
            **dict(structured["result"]),
            "handle": str(structured["handle"]),
        }
        return merged_fg, completed_at, None

    history: TaskHistory | None = getattr(getattr(app, "state", None), "task_history", None)
    snapshot: TaskSnapshot | None = None
    if history is not None:
        try:
            snapshot = _owned_task(app, session_id, call_id, tool_name, None)
        except ValueError:
            snapshot = None
        if snapshot is None and isinstance(structured, Mapping):
            handle = str(structured.get("handle") or "")
            if handle and (
                structured.get("pending") is not False
                or structured.get("clio_structured_content_bounded") is True
            ):
                canonical = history.resolve_handle(handle) or handle
                candidate = history.task_snapshot(canonical)
                if candidate is not None and candidate.owner.session_id == session_id:
                    snapshot = candidate
        if snapshot is None and tool_name not in _SCRIPT_TOOLS:
            matched = [
                candidate
                for handle in history.invocation_handles(session_id, {call_id})
                if (candidate := history.task_snapshot(handle)) is not None
                and candidate.owner.session_id == session_id
                and candidate.invocation_id == call_id
                and candidate.backend is not None
                and candidate.backend.owner in {"native", "external_mcp"}
            ]
            if len(matched) == 1:
                snapshot = matched[0]

    if snapshot is not None and history is not None:
        if snapshot.terminal_at is None:
            return structured, completed_at, snapshot.handle
        settled_at = str(snapshot.terminal_at or completed_at)
        if snapshot.result is not None:
            if snapshot.backend is not None and snapshot.backend.owner in {
                "native",
                "external_mcp",
            }:
                try:
                    observed = decode_task_observer_result(history, snapshot)
                except (ValueError, TypeError, ValidationError) as exc:
                    logger.warning(
                        "Failed to decode terminal task observer result for handle=%s call_id=%s: %s",
                        snapshot.handle,
                        call_id,
                        exc,
                    )
                    observed = None
                if observed is not None:
                    inner_sc = observed.get("structuredContent")
                    if isinstance(inner_sc, Mapping):
                        return dict(inner_sc), settled_at, None
                    if inner_sc is not None:
                        return inner_sc, settled_at, None
            else:
                saved = history.read_content(snapshot.result)
                if isinstance(saved, Mapping):
                    saved_result = saved.get("result")
                    if ("task_id" in saved or "taskId" in saved) and isinstance(
                        saved_result, Mapping
                    ):
                        observed = unwrap_call_tool_result(saved_result)
                        if observed is not None and isinstance(
                            observed.get("structuredContent"), Mapping
                        ):
                            return dict(observed["structuredContent"]), settled_at, None
                    is_bounded = (
                        isinstance(structured, Mapping)
                        and structured.get("clio_structured_content_bounded") is True
                    )
                    base = (
                        {k: v for k, v in structured.items() if k not in _BOUNDED_PREVIEW_KEYS}
                        if is_bounded and isinstance(structured, Mapping)
                        else (dict(structured) if isinstance(structured, Mapping) else {})
                    )
                    return {**base, **dict(saved), "handle": snapshot.handle}, settled_at, None
        return structured, settled_at, None

    if isinstance(structured, Mapping):
        handle = str(structured.get("handle") or "")
        if (
            handle.startswith("task_")
            and structured.get("pending") is not False
            and (
                set(structured.keys()) == {"handle"}
                or structured.get("accepted") is True
                or structured.get("pending") is True
                or structured.get("status")
                in {
                    "running",
                    "working",
                    "queued",
                    "accepted",
                    "backgrounded",
                    "moved_to_background",
                }
            )
        ):
            return structured, completed_at, handle

    return structured, completed_at, None


def own_execution_tasks(
    app: Any, session_id: str, invocation_ids: set[str]
) -> dict[str, tuple[TaskSnapshot, ...]]:
    """Authorize exact invocation joins within one session, excluding descendant work.

    The transcript boot can publish ``task_history`` before the task runtime admits its
    human principal; until then no caller exists to authorize, so there are no joins.
    """
    history = getattr(app.state, "task_history", None)
    principal = getattr(app.state, "human_principal", None)
    if history is None or principal is None or not invocation_ids:
        return {}
    caller = TaskCaller(session_id, principal, human_action=True)
    access = TaskAccess(history, caller)
    result: dict[str, tuple[TaskSnapshot, ...]] = {}
    # Indexed by invocation: scanning every session task per call grew with the session
    # (P7, 2026-11-02: 2,000 tasks scanned at each of 2,000 completions).
    for handle in history.invocation_handles(session_id, invocation_ids):
        task = history.task_snapshot(handle)
        if (
            task is None
            or task.owner.session_id != session_id
            or task.invocation_id not in invocation_ids
            or task.backend is None
            or task.backend.owner not in {"native", "external_mcp"}
        ):
            continue
        try:
            access.require(handle, "read")
        except TaskAccessDenied:
            logger.warning(
                "tool_execution_projection skipped_inaccessible_task handle=%s session=%s",
                handle,
                session_id,
            )
            continue
        result[task.invocation_id] = (*result.get(task.invocation_id, ()), task)
    return result


def _result_presentation(
    history: TaskHistory, task: TaskSnapshot, tool: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Decode the pinned standard MCP reply, retaining public fields only."""
    result = decode_task_observer_result(history, task)
    if result is None:
        if task.status == "cancelled":
            return None, _diagnostic(task.progress.message or "Execution cancelled.")
        if task.status == "failed":
            return None, _diagnostic(
                task.progress.message or "The execution failed without returning a tool result.",
                failed=True,
            )
        raise ValueError("The completed execution did not return a tool result")
    assert task.backend is not None
    arguments = tool.get("input")
    args = arguments if isinstance(arguments, Mapping) else {}
    # Task custody retains the server's local tool name. Reconstruct the declared
    # gateway identity rather than guessing result semantics from display labels.
    # A native root (``clio-shell``/``bash``) is CLIO's own placement, not a gateway
    # mount: its declared identity is the invocation's own tool name (``shell_bash``).
    if task.backend.owner == "native" and tool.get("name"):
        name = str(tool["name"])
    else:
        name = f"{task.backend.server}_{task.tool}" if task.backend.server else task.tool
    presentation = present_mcp_result(name, args, result)
    return result, presentation


def _diagnostic(message: str, *, failed: bool = False, uncertain: bool = False) -> dict[str, Any]:
    """The execution's status as a block: an error when it failed, a warning when its
    outcome is uncertain (the row reads Unknown), information otherwise."""
    return {
        "summary": "",
        "blocks": [
            {
                "id": "task-execution-status",
                "type": "text",
                "label": "Execution status",
                "text": message,
                "severity": "error" if failed else "warning" if uncertain else "info",
            }
        ],
    }


def _with_request(tool: Mapping[str, Any], diagnostic: dict[str, Any]) -> dict[str, Any]:
    """The call's own view (its request: a script, a command, a query) with the
    execution's status added, so a problem never hides what was asked."""
    original = tool.get("presentation")
    if not isinstance(original, Mapping) or not original.get("blocks"):
        return diagnostic
    return {
        **{key: value for key, value in original.items() if key != "status"},
        "summary": original.get("summary") or "",
        "blocks": [*original["blocks"], *diagnostic["blocks"]],
    }


def _has_reply(task: TaskSnapshot) -> bool:
    """Whether projecting this execution reads its recorded result."""
    return (
        task.terminal_at is not None and task.result is not None and task.status in _REPLY_STATUSES
    )


def _is_shell_background_handoff(
    tool: Mapping[str, Any], receipt: Mapping[str, Any] | None, task: TaskSnapshot
) -> bool:
    """Whether a shell call finished its turn work by handing off to ``task``."""
    if task.kind != "Shell" or tool.get("state") != "succeeded":
        return False
    args = tool.get("input")
    if isinstance(args, Mapping) and args.get("background") is True:
        return True
    if isinstance(receipt, Mapping) and receipt.get("status") == "moved_to_background":
        return receipt.get("handle") == task.handle
    presentation = tool.get("presentation")
    return (
        "output" not in tool
        and isinstance(presentation, Mapping)
        and presentation.get("summary") == "Moved to the background"
    )


def _project_shell_background_handoff(
    tool: Mapping[str, Any], task: TaskSnapshot
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep a backgrounded shell call's completed handoff view while linking ``task``."""
    args = tool.get("input")
    args_map = args if isinstance(args, Mapping) else {}
    original = tool.get("presentation")
    original_map = dict(original) if isinstance(original, Mapping) else {}
    action = original_map.get("action")
    if "output" in tool and tool.get("output") is not None:
        raw_output = tool["output"]
        envelope = (
            raw_output
            if isinstance(raw_output, Mapping) and "structuredContent" in raw_output
            else {"structuredContent": raw_output}
        )
        projected = present_mcp_result(str(tool.get("name") or "shell_bash"), args_map, envelope)
        if action:
            projected["action"] = action
    elif args_map.get("background") is True and not original_map.get("summary"):
        projected = {
            **({"action": action} if action else {}),
            "summary": "Started in the background",
            "blocks": [
                {
                    "id": "open-task",
                    "type": "link",
                    "target": "task",
                    "uri": task.handle,
                    "label": "Show the task in Work",
                }
            ],
        }
    else:
        projected = original_map
    entity: dict[str, Any] = {
        **tool,
        **({"output": _bounded_tool_call_result(tool["output"])} if "output" in tool else {}),
        "submission": _submission(tool),
        "execution_task": _execution_task(task),
        "presentation": projected,
    }
    return entity, projected


def project_execution(
    history: TaskHistory, tool: Mapping[str, Any], task: TaskSnapshot
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project one authorized operation, keeping its submission RPC separately."""
    output = tool.get("output")
    receipt = output.get("structuredContent", output) if isinstance(output, Mapping) else None
    if isinstance(receipt, Mapping):
        try:
            accepted = accepted_result(dict(receipt)).structured_content
        except ValueError:
            accepted = None
        if accepted is not None and accepted.get("handle") != task.handle:
            mismatch = "The submission receipt and execution record name different tasks."
            view = _with_request(tool, _diagnostic(mismatch, uncertain=True))
            return {
                **tool,
                "state": "unknown",
                "execution_problem": "submission_task_mismatch",
                "error": mismatch,
                "presentation": view,
            }, view
    if _is_shell_background_handoff(tool, receipt if isinstance(receipt, Mapping) else None, task):
        return _project_shell_background_handoff(tool, task)
    state = _STATES[task.status]
    result: Any = None
    error: str | None = None
    if task.status == "completed" and (task.terminal_at is None or task.result is None):
        state, error = "unknown", "The completed task has no recorded terminal result."
    if task.terminal_at is not None and task.result is not None and task.status in _REPLY_STATUSES:
        try:
            result, presentation = _result_presentation(history, task, tool)
        except (ValueError, TypeError, ValidationError) as problem:
            logger.warning(
                "Task outcome unavailable handle=%s reason=task_result_invalid error_type=%s",
                task.handle,
                type(problem).__name__,
            )
            state, error = "unknown", "The recorded execution result could not be decoded."
            presentation = _with_request(tool, _diagnostic(error, uncertain=True))
        else:
            error = structured_tool_result_error(result)
            if error and state == "succeeded":
                state = "failed"
            # A presenter that declared the failure from the reply's own facts (a shell's
            # exit code and output) has explained it; the task's last progress line has not.
            if state == "failed" and not error and presentation.get("status") != "failed":
                error = task.progress.message or "The execution owner reported failure."
                presentation["blocks"].extend(_diagnostic(error, failed=True)["blocks"])
            presentation["status"] = state
    else:
        message = (
            error
            or task.progress.message
            or {
                "input_required": "Waiting for input.",
                "paused": "Execution is paused.",
                "accepted": "",
                "running": "",
                "queued": "Work is queued.",
            }.get(task.status, "Execution is " + task.status.replace("_", " ") + ".")
        )
        if task.cancellation_requested_at and task.terminal_at is None:
            suffix = (" " + message) if message else ""
            message = "Cancellation requested; settlement is not yet confirmed." + suffix
        if message:
            presentation = _with_request(
                tool, _diagnostic(message, failed=state == "failed", uncertain=state == "unknown")
            )
        else:
            presentation = _with_request(tool, {"status": state, "blocks": []})
    original_presentation = tool.get("presentation") or {}
    if original_presentation.get("action") and not presentation.get("action"):
        presentation["action"] = original_presentation["action"]
    # A receipt can have its own blocks. These addresses belong to the execution.
    presentation = {
        **presentation,
        "blocks": [
            {**block, "id": "task-result-" + block["id"]}
            for block in presentation.get("blocks", [])
        ],
    }
    if presentation.get("subject"):
        presentation["subject"] = "task-result-" + presentation["subject"]
    projected_presentation = (
        project_presentation(
            presentation,
            task.owner.session_id,
            str(tool["id"]),
            result_sha256=task.result.sha256,
        )
        if task.result is not None
        else presentation
    )
    for block in (projected_presentation or {}).get("blocks", []):
        if block.get("content_ref") and task.result is not None:
            block["content_ref"]["result_sha256"] = task.result.sha256
    entity = {
        **tool,
        "state": state,
        "output": _bounded_tool_call_result(result),
        "submission": _submission(tool),
        "execution_task": _execution_task(task),
        "presentation": projected_presentation,
    }
    return _with_timing(entity, tool, task, error), presentation


def _submission(tool: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: tool[key]
        for key in ("state", "output", "error", "completed_at", "duration_ms")
        if key in tool
    }


def _execution_task(task: TaskSnapshot) -> dict[str, Any]:
    return {
        "handle": task.handle,
        "status": task.status,
        "activity": task.activity,
        "updated_at": task.updated_at,
        "accepted_at": task.created_at,
        "terminal_at": task.terminal_at,
        "cancellation_requested_at": task.cancellation_requested_at,
        "result_sha256": task.result.sha256 if task.result is not None else None,
    }


def _with_timing(
    entity: dict[str, Any], tool: Mapping[str, Any], task: TaskSnapshot, error: str | None
) -> dict[str, Any]:
    entity.pop("error", None)
    entity.pop("completed_at", None)
    entity.pop("duration_ms", None)
    if error:
        entity["error"] = error
    if task.terminal_at is not None:
        entity["completed_at"] = task.terminal_at
        if started := tool.get("started_at"):
            try:
                entity["duration_ms"] = max(
                    0.0,
                    (
                        datetime.fromisoformat(task.terminal_at)
                        - datetime.fromisoformat(str(started))
                    ).total_seconds()
                    * 1000,
                )
            except (ValueError, TypeError):
                logger.warning(
                    "Execution timing unavailable handle=%s reason=invalid_timestamp", task.handle
                )
    return entity


def _execution_summary(tool: Mapping[str, Any], task: TaskSnapshot) -> dict[str, Any]:
    """A terminal execution's row without reading its result: the state its owner
    recorded. The result (and a failure only the result declares) is in the body."""
    original = tool.get("presentation")
    action = original.get("action") if isinstance(original, Mapping) else None
    entity = {
        **{key: value for key, value in tool.items() if key != "output"},
        "state": _STATES[task.status],
        "submission": _submission(tool),
        "execution_task": _execution_task(task),
        "presentation": {
            **({"action": action} if action else {}),
            "status": _STATES[task.status],
            "summary": "",
            "blocks": [],
        },
    }
    return _with_timing(entity, tool, task, None)


def join_task_executions(
    app: Any,
    session_id: str,
    tools: Sequence[Mapping[str, Any]],
    *,
    message_ids: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Rebuild operation views from the same owned task records on every read.

    ``message_ids`` (tool id to its message) is the list page's form: a terminal
    execution's result is not read; its row names its body by reference instead.
    """
    joinable = {str(tool["id"]) for tool in tools if tool.get("name") not in _SCRIPT_TOOLS}
    matches = own_execution_tasks(app, session_id, joinable)
    result = []
    for tool in tools:
        tasks = matches.get(str(tool["id"]), ()) if str(tool["id"]) in joinable else ()
        if len(tasks) == 1:
            output = tool.get("output")
            receipt = (
                output.get("structuredContent", output) if isinstance(output, Mapping) else None
            )
            if _is_shell_background_handoff(
                tool, receipt if isinstance(receipt, Mapping) else None, tasks[0]
            ):
                entity, _presentation = project_execution(app.state.task_history, tool, tasks[0])
                if message_ids is not None and not entity.get("execution_problem"):
                    entity = tool_reference(entity, message_ids.get(str(tool["id"]), ""))
                result.append(entity)
            elif message_ids is not None and _has_reply(tasks[0]):
                entity = bound_input(_execution_summary(tool, tasks[0]))
                entity["body"] = {
                    **(tool.get("body") or {}),
                    "message_id": message_ids.get(str(tool["id"]), ""),
                }
                result.append(entity)
            else:
                entity, _presentation = project_execution(app.state.task_history, tool, tasks[0])
                result.append(entity)
        elif tasks:
            result.append(
                {
                    **tool,
                    "state": "unknown",
                    "error": "Multiple execution tasks claim this invocation; inspect the task records.",
                    "execution_problem": "ambiguous_execution_custody",
                }
            )
        else:
            result.append(dict(tool))
    return result


def execution_presentation(
    app: Any,
    session_id: str,
    call_id: str,
    name: str,
    arguments: Mapping[str, Any] | None,
    *,
    result_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Resolve task-owned presentation pages through the same authorized join."""
    task = _owned_task(app, session_id, call_id, name, result_sha256)
    if task is None:
        return None
    _entity, presentation = project_execution(
        app.state.task_history,
        {"id": call_id, "name": name, "input": arguments, "state": "unknown"},
        task,
    )
    return presentation


def execution_media(
    app: Any,
    session_id: str,
    call_id: str,
    name: str,
    arguments: Mapping[str, Any] | None,
    block_id: str,
    *,
    result_sha256: str | None = None,
) -> tuple[str, str] | None:
    """``(media type, base64)`` of one media block of a task's recorded result."""
    task = _owned_task(app, session_id, call_id, name, result_sha256)
    if task is None or not _has_reply(task):
        return None
    result, presentation = _result_presentation(
        app.state.task_history,
        task,
        {"id": call_id, "name": name, "input": arguments, "state": "unknown"},
    )
    content = result.get("content") if isinstance(result, Mapping) else None
    return media_content(presentation, content, block_id)


def _owned_task(
    app: Any, session_id: str, call_id: str, name: str, result_sha256: str | None
) -> TaskSnapshot | None:
    if name in _SCRIPT_TOOLS:
        return None
    matches = own_execution_tasks(app, session_id, {call_id}).get(call_id, ())
    if len(matches) != 1:
        return None
    if result_sha256 is not None and (
        matches[0].result is None or matches[0].result.sha256 != result_sha256
    ):
        raise ValueError("The task result changed; reload the result before continuing")
    return matches[0]


def completion_execution(
    app: Any, session_id: str, payload: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Join a live RPC completion to its current execution using recorded call context."""
    call_id = str(payload.get("call_id") or "")
    if str(payload.get("tool") or "") in _SCRIPT_TOOLS:
        return None
    tasks = own_execution_tasks(app, session_id, {call_id}).get(call_id, ())
    if not tasks:
        return None
    rows = getattr(app.state, "tool_call_ledger", {}).get(session_id, ())
    recorded: Mapping[str, Any] = next(
        (row for row in reversed(rows) if row.get("call_id") == call_id), {}
    )
    parts = getattr(app.state, "live_assistant_parts", {}).get(session_id, ())
    call = next(
        (part for part in parts if part.call_id == call_id and part.type == "tool_call"), None
    )
    if call is None:
        call = next(
            (
                part
                for message in app.state.messages.get(session_id, ())
                for part in message.parts
                if part.call_id == call_id and part.type == "tool_call"
            ),
            None,
        )
    metadata = call.metadata if call is not None else {}
    entity = {
        "id": call_id,
        "session_id": session_id,
        "name": str(payload.get("tool") or "Tool"),
        "state": "succeeded" if payload.get("ok") else "failed",
        "input": recorded.get("args", call.input if call is not None else {}),
        "output": payload.get("result"),
        **({"title": payload["tool_title"]} if payload.get("tool_title") else {}),
        **(
            {
                key: payload[key]
                for key in ("completed_at", "duration_ms", "error", "presentation")
                if key in payload
            }
        ),
        **({"started_at": metadata["started_at"]} if metadata.get("started_at") else {}),
    }
    if len(tasks) != 1:
        return {
            **entity,
            "state": "unknown",
            "execution_problem": "ambiguous_execution_custody",
            "error": "Multiple execution tasks claim this invocation.",
        }
    return project_execution(app.state.task_history, entity, tasks[0])[0]
