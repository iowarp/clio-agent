"""One call of an agent's tool from the server's own code: judged, run, and heard by its hooks.

The agent's loop and a script's dispatcher do the same for theirs, each with what it needs of
its own around the call. A flow's ``ctx.tool`` calls come here.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.runtime.tool_permission_layers import hooked_here, native_gate
from clio_agent.runtime.fresh_loop import run_in_new_loop
from clio_agent.tools import tool_hooks
from clio_agent.tools.result_errors import FailedObservation, declared_failure, observed_value
from clio_agent.tools.tool_observation import call_identity_scope


def call_gated(
    tool: Any,
    name: str,
    arguments: Mapping[str, Any],
    *,
    passes: tuple[type[Exception], ...] = (),
) -> Any:
    """Call ``tool`` through the permission gate and its hooks. It may wait for the person.

    Args:
        tool: The tool, as the agent has it.
        name: Its name.
        arguments: The call's.
        passes: Exceptions that are no result of the tool, which no hook hears of.

    Returns:
        The tool's value, or what a hook put in its place: a ``FailedObservation`` when the call
        counts as failed.

    Raises:
        PermissionError: It was refused.
    """

    from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415 - import cycle

    with call_identity_scope(), native_gate(tool, name, arguments) as decision:
        if decision != "allow":
            raise PermissionError(decision.message)
        final = dict(arguments if decision.arguments is None else decision.arguments)
        runtime = current_tool_runtime()
        try:
            if decision.answered:
                tool_hooks.hook_answer(runtime.tool_observer, name, final, decision.result)
                value = decision.result
            elif inspect.iscoroutinefunction(getattr(tool, "func", None)):
                value = run_in_new_loop(tool.acall(**final))
            else:
                value = tool(**final)
        except passes:
            raise
        except Exception as error:
            if not hooked_here(tool, name):
                raise  # an MCP tool's own call path heard them
            made = tool_hooks.raised_result(runtime.post_tool, name, final, error)
            if made is None:
                raise
            return _read(made)
        if not hooked_here(tool, name):
            return value
        made = tool_hooks.native_observation(
            name,
            final,
            observed_value(value),
            is_error=declared_failure(value),
            synthetic=decision.answered,
        )
        return _read(made) if made.altered else value


def _read(made: tool_hooks.HookedResult) -> Any:
    return FailedObservation(tool_hooks.as_text(made.read())) if made.failed else made.read()


__all__ = ["call_gated"]
