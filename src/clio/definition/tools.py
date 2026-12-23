"""``tools``: functions of the script the agent can call (:func:`clio.tool`).

The function runs in the script, with its objects, connections and credentials. The server
gets a declaration of each: its name, what it says it does and the schema of its arguments
(:mod:`clio_agent.plugins.script_declarations`). A subclass has its parent's tools too; one
with the name of a parent's replaces it.
"""

from __future__ import annotations

import inspect
import json
from typing import TYPE_CHECKING, Any

from clio.definition import declared
from clio.tool_schema import SignatureError, input_schema
from clio.tools import NativeToolRef, ToolSpec

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"tools": "functions of the script the agent can call"}


def check(cls: type, name: str, value: Any) -> None:
    """Each entry is a ``@tool`` function with arguments an agent can fill in."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.script_declarations import TOOL_NAME  # noqa: PLC0415 - lazy

    where = f"{cls.__name__}.{name}"
    if not isinstance(value, list | tuple):
        raise AgentDefinitionError(f"{where} must be a list of @tool functions; got {value!r}")
    seen: set[str] = set()
    for entry in value:
        if not isinstance(entry, ToolSpec):
            raise AgentDefinitionError(f"{where} holds {entry!r}, {_advice(entry)}")
        if not TOOL_NAME.fullmatch(entry.name):
            raise AgentDefinitionError(
                f"{where}: {entry.name!r} is not a name for a tool. Use letters, digits, _ and "
                "-, at most 64: @tool(name=...)"
            )
        if entry.name in seen:
            raise AgentDefinitionError(f"{where} has two tools named {entry.name!r}")
        seen.add(entry.name)
        try:
            input_schema(entry.function)
        except SignatureError as exc:
            raise AgentDefinitionError(f"{where}: tool {entry.name!r}: {exc}") from exc


def content(cls: type, plugin: ScriptPlugin) -> None:
    """Each tool as data; its function stays here."""

    for tool in _tools(cls).values():
        row = {
            "name": tool.name,
            "title": tool.title,
            "description": inspect.cleandoc(tool.description),
            "input_schema": input_schema(tool.function),
            "read_only": tool.read_only,
            "timeout_s": tool.timeout,
            "defer": bool(tool.defer),
            "callers": tool.callers,
            "permission": tool.permission,
        }
        plugin.add(f"ai.iowarp.clio/tools/{tool.name}.json", json.dumps(row, indent=2))


def describe(cls: type) -> str:
    """For the banner: these run with the script's rights."""

    count = len(_tools(cls))
    if not count:
        return ""
    return f"{count} tool{'s' if count != 1 else ''} (run in this script, not sandboxed)"


def _tools(cls: type) -> dict[str, ToolSpec]:
    found: dict[str, ToolSpec] = {}
    for _klass, entries in declared(cls, "tools"):
        found |= {entry.name: entry for entry in entries}
    return found


def _advice(entry: Any) -> str:
    if isinstance(entry, NativeToolRef):
        return "which is a tool of CLIO itself: name the plugin that brings it in plugins"
    if callable(entry):
        return "which is not a tool yet: put @tool above the function"
    return "which is not a tool: write a function with @tool above it"
