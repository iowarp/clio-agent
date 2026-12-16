"""A CLIO tool called from a Code thread, as the engine expects a tool call to behave."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

from clio_agent.gact.acp import fx_adapter
from clio_agent.tools.task_receipt import AcceptedTaskResult
from clio_agent.tools.tool_path_contract import MACHINE_LOCAL, declared_paths

logger = logging.getLogger(__name__)
_WAIT_SLICE_S = 2.0


def in_worktree(
    name: str, arguments: Mapping[str, Any], tool: Any, worktree: str, server_cwd: str
) -> dict[str, Any]:
    """Return ``arguments`` with each worktree-relative path resolved against ``worktree``."""
    if not worktree:
        return dict(arguments)
    root, server = Path(worktree), Path(server_cwd) if server_cwd else None
    root_resolved, declared, out = root.resolve(), declared_paths(tool, name), dict(arguments)

    def exists(base: Path, val: str) -> bool:
        try:
            return (base / val).exists()
        except (OSError, ValueError):
            return False

    for arg, value in arguments.items():
        if not (
            isinstance(value, str)
            and value.strip()
            and "\n" not in value
            and "://" not in value
            and not Path(value).expanduser().is_absolute()
        ):
            continue
        spec = declared.get(arg)
        moved = (
            spec.for_call(arguments).machine == MACHINE_LOCAL
            if spec is not None
            else (server is not None and server != root and exists(root, value))
        )
        if not moved:
            continue
        candidate = (root / value).resolve()
        if not candidate.is_relative_to(root_resolved):
            logger.warning(
                "fleet path reason=fleet_path_escapes_worktree tool=%s arg=%s", name, arg
            )
            raise PermissionError(
                f"fleet_path_escapes_worktree: {value!r} resolves outside the thread worktree"
            )
        if spec is None and server is not None and exists(server, value):
            continue
        out[arg] = str(candidate)
        logger.info(
            "fleet path reason=fleet_relative_path_resolved tool=%s arg=%s declared=%s",
            name,
            arg,
            spec is not None,
        )
    return out


def task_handle(raw: Any) -> str:
    return (
        str((raw.structured_content or {}).get("handle") or "")
        if isinstance(raw, AcceptedTaskResult)
        else ""
    )


async def wait_for_engine(
    app: Any,
    caller: Any,
    handle: str,
    stop: Event | None,
    *,
    slice_s: float | None = None,
    check_turn: bool = True,
) -> bool:
    """Wait within fx's MCP deadline; cancel the task if the owning turn stops."""
    step = _WAIT_SLICE_S if slice_s is None else slice_s
    operations = app.state.task_operations
    deadline = time.monotonic() + fx_adapter.mcp_wait_budget_s()
    while (remaining := deadline - time.monotonic()) > 0:
        if not (await operations.wait(caller, handle, "all", min(step, remaining))).get(
            "timed_out"
        ):
            return True
        events = getattr(app.state, "cancel_events", None) or {}
        if stop is not None and (
            stop.is_set() or (check_turn and events.get(caller.session_id) is not stop)
        ):
            logger.info("fleet task reason=fleet_task_stopped_with_turn handle=%s", handle)
            await operations.cancel(caller, handle)
            raise asyncio.CancelledError
    logger.warning("fleet task reason=fleet_task_outlived_engine_wait handle=%s", handle)
    return False


def withdraw_mail(history: Any, session_id: str, handle: str) -> None:
    with history.serialized():
        for item in history.pending_mail(session_id):
            if item.handle == handle:
                history.withdraw_mail(session_id, item.id)


async def settled(app: Any, session_id: str, handle: str) -> Any:
    """Wait for task ``handle`` to settle and return its MCP ``CallToolResult``."""
    from mcp_types import CallToolResult, TextContent  # noqa: PLC0415

    operations, history = app.state.task_operations, app.state.task_history
    caller = replace(app.state.conversations.caller(session_id), human_action=True)
    await wait_for_engine(
        app, caller, handle, (getattr(app.state, "cancel_events", None) or {}).get(session_id)
    )
    value = await history.io.run(operations.result, caller, handle)
    await history.io.run(withdraw_mail, history, session_id, handle)
    text = TextContent(type="text", text=json.dumps(value, default=str))
    return CallToolResult(
        content=[text], structured_content=value, is_error=value.get("status") != "completed"
    )
