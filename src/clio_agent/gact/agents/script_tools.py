"""A script's own tools, as the agent gets them (``tools = [...]`` on an ``Agent`` class).

The script plugin declares each tool as data
(:mod:`clio_agent.plugins.script_declarations`). Here it becomes a tool like a plugin's
Python tool, whose call runs in the script (:mod:`clio_agent.gact.script_calls`). A call
that gets no value is a failed call the agent reads, with one of these reasons:

- ``script_tools_offline``: the script is not running (any more);
- ``script_tool_failed``: the function raised, with the exception's text;
- ``tool_timeout``: it passed its ``timeout``.

A tool that is not ``read_only`` acts outside CLIO's records, so its calls pass the whole
permission gate as an MCP tool's do: the approval mode, plan mode, a person's rules, the
run's ``tool_policy`` and the ``tool_call`` hooks.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from clio_agent.gact import context as _ctx
from clio_agent.gact.agents.script_tool_reading import returned
from clio_agent.gact.script_calls import (
    ScriptCallStopped,
    ScriptCallTimeout,
    ScriptOffline,
    script_calls,
)
from clio_agent.tools.declared_timeouts import timed_out
from clio_agent.tools.result_errors import ToolFailure

SCRIPT_TOOLS_OFFLINE = "script_tools_offline"
SCRIPT_TOOL_FAILED = "script_tool_failed"
#: What the script gets on top of a tool's timeout to say itself that it passed.
_TIMEOUT_MARGIN_S = 5.0


def script_tool(row: Mapping[str, Any]) -> Any:
    """The tool a resolution's ``row`` of kind ``script`` declares."""

    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        OUTSIDE_ATTR,
        PRESENTER_ATTR,
        plugin_tool,
    )

    name, read_only = str(row["name"]), bool(row.get("read_only"))
    schema = dict(row["input_schema"])
    properties = dict(schema.get("properties") or {})
    required = set(schema.get("required") or ())
    #: Optional with a default the schema does not state: left out when not given.
    unstated = {
        key for key, spec in properties.items() if key not in required and "default" not in spec
    }

    def call(**arguments: Any) -> Any:
        given = {
            key: value
            for key, value in arguments.items()
            if value is not None or key not in unstated
        }
        return _run(name, given, timeout_s=row.get("timeout_s"), read_only=read_only)

    call.__name__ = name
    call.__doc__ = str(row.get("description") or "")
    call.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter(
                key,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if key in required else spec.get("default"),
            )
            for key, spec in properties.items()
        ]
    )
    setattr(call, OUTSIDE_ATTR, not read_only)
    setattr(call, PRESENTER_ATTR, returned)
    return plugin_tool(
        call,
        name=name,
        desc=call.__doc__ or None,
        read_only=read_only,
        title=str(row.get("title") or ""),
        args=properties,
    )


def _run(
    name: str, arguments: Mapping[str, Any], *, timeout_s: float | None, read_only: bool
) -> Any:
    from clio_agent.gact.agents.clio_react import _turn_cancelled  # noqa: PLC0415
    from clio_agent.gact.code_task_context import question_cancel_token  # noqa: PLC0415

    app = _ctx.active_app()
    session_id = _ctx.active_session_id() or _ctx.active_tool_session_id() or ""
    if app is None or not session_id:
        return _offline(name, started=False)
    try:
        answer = script_calls(app).call(
            session_id,
            "tool",
            name,
            {"arguments": dict(arguments)},
            timeout_s=None if timeout_s is None else timeout_s + _TIMEOUT_MARGIN_S,
            stopped=question_cancel_token(app, session_id),
        )
    except ScriptOffline as gone:
        return _offline(name, started=gone.started)
    except ScriptCallTimeout:
        return ToolFailure(timed_out(name, timeout_s or 0, stopped=False, retry_safe=read_only))
    except ScriptCallStopped:
        raise _turn_cancelled() from None
    if answer.error is None:
        return answer.value
    error = dict(answer.error)
    if error.get("reason") == "timeout":
        return ToolFailure(
            timed_out(
                name, timeout_s or 0, stopped=bool(error.get("stopped")), retry_safe=read_only
            )
        )
    kind = f"{error['type']}: " if error.get("type") else ""
    return ToolFailure(
        {
            "error": SCRIPT_TOOL_FAILED,
            "tool": name,
            "reason": str(error.get("reason") or "raised"),
            "message": f"{kind}{error.get('message') or 'no message'}",
        }
    )


def _offline(name: str, *, started: bool) -> ToolFailure:
    message = (
        f"{name} runs in the script that started this conversation, and that script is not "
        "running any more. "
    )
    message += (
        "It stopped while the call ran, so the call may have taken effect."
        if started
        else "The call was not made. Go on without this tool."
    )
    return ToolFailure(
        {"error": SCRIPT_TOOLS_OFFLINE, "tool": name, "started": started, "message": message}
    )


__all__ = ["SCRIPT_TOOLS_OFFLINE", "SCRIPT_TOOL_FAILED", "script_tool"]
