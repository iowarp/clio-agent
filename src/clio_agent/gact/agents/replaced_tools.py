"""A plugin's tool in the place of another plugin's, in the agent that is built.

The resolution decided which tool replaces which (:mod:`clio_agent.plugins.replacing`). Here
the original is taken out of the agent's tools and the replacement put in, by the same name:

* the permission gate asks about the replacement what it would ask about the original, with the
  original's hints. It counts as read-only only when both say so;
* ``host.tools.original(arguments)`` runs the :class:`OriginalTool`. With the arguments of the
  judged call it is the same call, and nobody is asked again. With others it is judged from the
  start: hooks, rules, folders and the person see what would run.

The original's run has a row of its own under the replacement's, since it is what did the work.
"""

from __future__ import annotations

import contextvars
import inspect
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio_agent.gact import context as _ctx
from clio_agent.gact.agents import toolset_inventory
from clio_agent.gact.agents.plugin_tools import built
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution

#: Typed reason: the tool a plugin's replaces is not there now, so neither is the plugin's.
REPLACED_TOOL_UNAVAILABLE = "replaced_tool_unavailable"
#: Typed reason: the replacement says that it only reads and the original's server does not, so
#: its calls are judged as those of a tool that may change something.
REPLACEMENT_READ_ONLY_IGNORED = "replacement_read_only_ignored"


def replacing_rows(resolution: Resolution) -> dict[str, dict[str, Any]]:
    """The rows of the tools that replace another, by the name both have."""

    return {str(row["name"]): row for row in resolution.tools if row.get("original")}


def with_replacements(
    tools: Sequence[Any], resolution: Resolution, sources: dict[str, str], agent_id: str
) -> list[Any]:
    """``tools`` as the agent gets them: each replaced one gives its place to the plugin's."""

    found = {str(tool.name): tool for tool in tools}
    missing = []
    for name, row in replacing_rows(resolution).items():
        if row["original"]["kind"] in ("python", "script"):
            if (before := built(row["original"], resolution)) is not None:
                found[name] = before
        if name not in found:
            missing.append(name)
            continue
        # Without its replacement a tool is not offered: that may be there to guard it.
        if (instead := replacement(row, found[name], resolution)) is None:
            del found[name]
            continue
        found[name] = instead
        toolset_inventory.register_tool_source(sources, name, f"plugin:{row['plugin']}")
    if missing:
        toolset_inventory.record_tools_unavailable_degraded(
            _ctx.active_app(),
            agent_id,
            missing,
            mount_failures=dict.fromkeys(missing, REPLACED_TOOL_UNAVAILABLE),
        )
    return list(found.values())


def refreshed(resolution: Resolution) -> Callable[[list[Any]], list[Any]]:
    """What a server's tools go through when they reach an agent that is already running."""

    rows = replacing_rows(resolution)

    def replaced(tools: list[Any]) -> list[Any]:
        given = (
            replacement(rows[tool.name], tool, resolution) if tool.name in rows else tool
            for tool in tools
        )
        return [tool for tool in given if tool is not None]

    return replaced


def replacement(row: Mapping[str, Any], original: Any, resolution: Resolution) -> Any | None:
    """The plugin's tool of ``row``, in the place of the built tool ``original``; ``None`` when
    its plugin's process does not give it (:func:`~.plugin_tools.built`)."""

    from clio_agent.gact.agents.dspy_native_tool import ClioNativeTool  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        GATE_CONTEXT_ATTR,
        OUTSIDE_ATTR,
        READ_ONLY_ATTR,
        declared_read_only,
        instrument_tools,
    )
    from clio_agent.tools.catalog import (  # noqa: PLC0415
        _BUILTIN_ANNOTATIONS,
        annotations_are_read_only,
    )
    from clio_agent.tools.mcp_dspy_tools import EXECUTOR_ATTR  # noqa: PLC0415

    name = str(row["name"])
    native = isinstance(original, ClioNativeTool)
    executor = None if native else getattr(original.func, EXECUTOR_ATTR, None)
    said: dict[str, Any] = executor.gate_context(name) if executor is not None else {}
    hints = said.get("annotations") or _BUILTIN_ANNOTATIONS.get(name) or {}
    reads = declared_read_only(original) if native else annotations_are_read_only(hints)
    read_only = bool(row.get("read_only")) and reads
    if row.get("read_only") and not reads:
        trace.event("TOOLS", "%s tool=%s by=%s", REPLACEMENT_READ_ONLY_IGNORED, name, row["plugin"])
    inner = next(iter(instrument_tools([original])), None) if native else original
    tool = built(
        {**row, "read_only": read_only},
        resolution,
        original=None if inner is None else OriginalTool(inner),
    )
    if tool is None:
        return None
    by = {"plugin": str(row["plugin"]), "tool": str(row["own_name"]), "read_only": read_only}
    whole = not native or bool(getattr(original.func, OUTSIDE_ATTR, False))

    def context() -> dict[str, Any]:
        """What the gate is told of the call beside what it is told of any plugin's tool."""

        if executor is not None:
            executor.bind_paths(name)
        return {
            **{key: value for key, value in said.items() if key != "input_schema"},
            "annotations": {**hints, "readOnlyHint": read_only},
            "replacement": by,
            "whole_gate": whole,
        }

    setattr(tool.func, READ_ONLY_ATTR, read_only)
    setattr(tool.func, OUTSIDE_ATTR, whole)
    setattr(tool.func, GATE_CONTEXT_ATTR, context)
    return tool


class OriginalTool:
    """The tool a plugin's replaces, for ``host.tools.original``."""

    def __init__(self, tool: Any) -> None:
        self._tool, self._name = tool, str(tool.name)

    def __call__(self, **arguments: Any) -> Any:
        """Run it. A refusal is a ``PermissionError``."""

        # In a context of its own: the call it runs inside goes on afterwards.
        return contextvars.copy_context().run(self._run, arguments)

    def _run(self, arguments: dict[str, Any]) -> Any:
        from clio_agent.gact.artifacts.observer_bridge import (  # noqa: PLC0415
            MODEL_CALL_SLOT,
            current_call_id,
        )
        from clio_agent.gact.call_hooks import judged_arguments, own_call  # noqa: PLC0415
        from clio_agent.gact.runtime.tool_permission_layers import (  # noqa: PLC0415
            native_gate,
            person_answered,
        )
        from clio_agent.gact.tool_call_nesting import PARENT_CALL_ID  # noqa: PLC0415
        from clio_agent.tools import tool_hooks  # noqa: PLC0415
        from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415
        from clio_agent.tools.tool_observation import call_identity_scope  # noqa: PLC0415

        PARENT_CALL_ID.set(current_call_id())
        model_call = (MODEL_CALL_SLOT.get() or {}).get("model_call_id")
        MODEL_CALL_SLOT.set({"model_call_id": model_call} if model_call else {})
        tool_hooks.PART_OF_A_CALL.set(True)
        judged = judged_arguments(self._name)
        with call_identity_scope():
            if judged is not None and _given(arguments) == _given(judged):
                return self._call(arguments)
            with (
                own_call(),
                person_answered(""),
                native_gate(self._tool, self._name, arguments) as decision,
            ):
                if decision != "allow":
                    raise PermissionError(decision.message)
                final = arguments if decision.arguments is None else decision.arguments
                if decision.answered:
                    observer = current_tool_runtime().tool_observer
                    tool_hooks.hook_answer(observer, self._name, final, decision.result)
                    return decision.result
                return self._call(final)

    def _call(self, arguments: Mapping[str, Any]) -> Any:
        from clio_agent.runtime.fresh_loop import run_in_new_loop  # noqa: PLC0415

        if inspect.iscoroutinefunction(getattr(self._tool, "func", None)):
            return run_in_new_loop(self._tool.acall(**arguments))
        return self._tool(**arguments)


def _given(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """``arguments`` without those that say nothing: ``null`` is an argument not given."""

    return {key: value for key, value in arguments.items() if value is not None}


__all__ = [
    "REPLACED_TOOL_UNAVAILABLE",
    "REPLACEMENT_READ_ONLY_IGNORED",
    "OriginalTool",
    "refreshed",
    "replacement",
    "replacing_rows",
    "with_replacements",
]
