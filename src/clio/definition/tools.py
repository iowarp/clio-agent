"""``tools``: functions the agent can call (:func:`clio.tool`).

A script's function runs in the script, with its objects, connections and credentials. The
server gets a declaration of each: its name, what it says it does and the schema of its
arguments (:mod:`clio_agent.plugins.script_declarations`). A plugin may claim a tool of CLIO
itself too (:func:`clio.native_tool`). A subclass has its parent's tools too; one
with the name of a parent's replaces it.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

from clio._rules import TOOL_NAME
from clio.definition import BOTH, Owner, Sink, declared, owner_of, refuse
from clio.definition._lists import a_list, at, counted, function_at, wrong
from clio.errors import PluginProblem
from clio.host import host_parameter
from clio.tool_schema import SignatureError, input_schema
from clio.tools import NativeToolRef, ToolSpec

ATTRIBUTES = {"tools": "functions the agent can call (`@tool`)"}
APPLIES_TO = BOTH
HOLDS = (ToolSpec, NativeToolRef)


def check(owner: type, name: str, value: Any) -> None:
    """Each entry is a ``@tool`` function with arguments an agent can fill in."""

    where = f"{owner.__name__}.{name}"
    of_plugin = owner_of(owner) is Owner.plugin
    seen: set[str] = set()
    for entry in a_list(owner, name, value, "@tool functions"):
        if not isinstance(entry, ToolSpec) and not (of_plugin and isinstance(entry, NativeToolRef)):
            raise wrong(owner, name, entry, _advice(entry))
        if not TOOL_NAME.fullmatch(entry.name):
            raise refuse(
                owner,
                f"{where}: {entry.name!r} is not a name for a tool. Use letters, digits, _ and "
                "-, at most 64: @tool(name=...)",
            )
        if entry.name in seen:
            raise refuse(owner, f"{where} has two tools named {entry.name!r}")
        seen.add(entry.name)
        if isinstance(entry, NativeToolRef):
            continue
        try:
            input_schema(entry.function)
        except SignatureError as exc:
            raise refuse(owner, f"{where}: tool {entry.name!r}: {exc}") from exc
        if not of_plugin and (needs := _needs_plugin(entry)):
            raise refuse(
                owner,
                f"{where}: {entry.name!r} {needs}, which a tool on an agent class cannot.",
                fix="List it on a Plugin class.",
            )


def content(owner: type, sink: Sink) -> None:
    """Each tool as data; its function stays here."""

    for tool in _all(owner).values():
        if isinstance(tool, NativeToolRef):
            raise refuse(
                owner,
                f"{owner.__name__}.tools has {tool.name!r}, a tool of CLIO itself, which a script "
                "cannot bring.",
                problem=PluginProblem.part_needs_installing,
                fix="Install the plugin, and name it in the agent's plugins.",
            )
        row = {
            "name": tool.name,
            "title": tool.title,
            "description": inspect.cleandoc(tool.description),
            "input_schema": input_schema(tool.function),
            "read_only": bool(tool.read_only),
            "timeout_s": tool.timeout,
            "defer": bool(tool.defer),
            "callers": tool.callers,
            "permission": tool.permission,
            **({"replaces": tool.replaces} if tool.replaces else {}),
        }
        sink.add(f"ai.iowarp.clio/tools/{tool.name}.json", json.dumps(row, indent=2))


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each tool: whether it only reads, and how it may be called."""

    parts = []
    for tool in _all(owner).values():
        row = {
            "kind": "tool",
            "name": tool.name,
            "title": tool.title,
            "defer": tool.defer,
            "callers": str(tool.callers) if tool.callers else None,
            "permission": str(tool.permission) if tool.permission else None,
        }
        if isinstance(tool, NativeToolRef):
            parts.append({**row, "native": True, **at(owner, tool._place)})
            continue
        parts.append(
            {
                **row,
                "description": inspect.cleandoc(tool.description),
                "read_only": tool.read_only,
                "timeout_s": tool.timeout,
                "replaces": tool.replaces,
                **function_at(owner, tool.function),
            }
        )
    return {"parts": parts}


def describe(owner: type) -> str:
    """For the banner: these run with the script's rights."""

    text = counted(_tools(owner), "tool")
    return f"{text} (run in this script, not sandboxed)" if text else ""


def _needs_plugin(tool: ToolSpec) -> str:
    """What ``tool`` does that only a plugin's can."""

    if tool.replaces:
        return f"replaces {tool.replaces}"
    return "asks for PluginHost" if host_parameter(tool.function) else ""


def _tools(owner: type) -> dict[str, ToolSpec]:
    """The functions among them: all that a script's agent has."""

    return {name: tool for name, tool in _all(owner).items() if isinstance(tool, ToolSpec)}


def _all(owner: type) -> dict[str, ToolSpec | NativeToolRef]:
    found: dict[str, ToolSpec | NativeToolRef] = {}
    for _klass, entries in declared(owner, "tools"):
        found |= {entry.name: entry for entry in entries}
    return found


def _advice(entry: Any) -> str:
    if isinstance(entry, NativeToolRef):
        return "which is a tool of CLIO itself: name the plugin that brings it in plugins"
    if callable(entry):
        return "which is not a tool yet: put @tool above the function"
    return "which is not a tool: write a function with @tool above it"
