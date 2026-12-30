"""A plugin's tool in the place of another plugin's: ``@tool(replaces=...)``, at resolution.

The agent has one tool, by the name of the one that is replaced, so that prompts, a person's
rules and behaviors that name it go on meaning what they did. The row of the replacement takes
the original's place in the list and carries the original's row as ``original``.

A replacement keeps the permission class of the original. It may be stricter, and it is an
error when it says that it only reads, or runs without a question, and the original does not.
What only a connected server says of its tool is checked when the agent is built
(:mod:`clio_agent.gact.agents.replaced_tools`).

Nobody replaces a tool of the ``core`` plugin, which has CLIO's own questions, tasks and
skills, or one the agent's own loop makes. Two plugins that replace one tool are an error that
names both: which of them runs is for the person to say, by taking one out.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from clio.agent import CORE_PLUGIN

#: Reports an error: its code, its message and the plugin it is about.
type Report = Callable[[str, str, str], None]

#: Default permissions from the least strict to the most; ``""``: what the tool's hints imply.
_STRICTNESS = ("allow", "", "ask", "deny")


def with_replacements(
    tools: Sequence[dict[str, Any]],
    replacing: Sequence[dict[str, Any]],
    servers: Mapping[str, Mapping[str, Any]],
    report: Report,
) -> list[dict[str, Any]]:
    """``tools`` with each row of ``replacing`` in the place of the one it replaces.

    Args:
        tools: The rows of the tools that replace none.
        replacing: The rows of the others, each with its ``replaces``.
        servers: The MCP servers of the agent's plugins, whose tools have no rows.
        report: Takes what is wrong. A row that has an error is left out.
    """

    found = list(tools)
    taken: dict[str, dict[str, Any]] = {}
    for row in replacing:
        if (first := taken.get(row["replaces"])) is not None:
            report(
                "tool_replaced_twice",
                f"{first['plugin']} and {row['plugin']} both replace the tool "
                f"{row['replaces']!r}, and only one can. Take one of the two plugins out",
                row["plugin"],
            )
            continue
        original = _original(row, tools, servers, report)
        if original is None or not _keeps_class(row, original, report):
            continue
        taken[row["replaces"]] = row
        made = _in_place_of(row, original)
        place = next((i for i, tool in enumerate(found) if tool["name"] == made["name"]), None)
        if place is None:
            found.append(made)
        else:
            found[place] = made
    return found


def _original(
    row: Mapping[str, Any],
    tools: Sequence[Mapping[str, Any]],
    servers: Mapping[str, Mapping[str, Any]],
    report: Report,
) -> dict[str, Any] | None:
    """The row of the tool that ``row`` replaces, or ``None`` with the reason reported."""

    from clio_agent.gact.agents.native_tool_registry import (  # noqa: PLC0415 - app layer
        AGENT_RUNTIME_TOOLS,
    )

    owner, _, name = str(row["replaces"]).rpartition(".")
    if owner == CORE_PLUGIN or name in AGENT_RUNTIME_TOOLS:
        report(
            "tool_not_replaceable",
            f"{row['plugin']} replaces {row['replaces']!r}, which is part of how CLIO itself "
            "works. Give the plugin's tool a name of its own",
            str(row["plugin"]),
        )
        return None
    if owner != row["plugin"]:
        for tool in tools:
            if tool["name"] == name and tool["plugin"] == owner:
                return dict(tool)
        for server, spec in servers.items():
            if spec["plugin"] == owner and name.startswith(f"{server}_"):
                said = (spec.get("tools") or {}).get(name.removeprefix(f"{server}_")) or {}
                return {
                    "name": name,
                    "plugin": owner,
                    "kind": "mcp",
                    "server": server,
                    **{
                        key: said.get(key) or spec.get(key)
                        for key in ("permission", "callers", "defer")
                    },
                }
    report(
        "replaced_tool_missing",
        f"{row['plugin']} replaces {row['replaces']!r}, and this agent has no such tool of "
        "another plugin. Add the plugin that has it, or correct the name",
        str(row["plugin"]),
    )
    return None


def _reads_only(original: Mapping[str, Any]) -> bool | None:
    """Whether the original changes nothing, as far as is known without its server or its code."""

    if original["kind"] in ("python", "script"):
        return bool(original.get("read_only"))
    from clio_agent.tools.catalog import get_tool_entry  # noqa: PLC0415 - app layer

    entry = get_tool_entry(str(original["name"])) if original["kind"] == "native" else None
    return None if entry is None else "read" in entry.tags and "write" not in entry.tags


def _keeps_class(row: Mapping[str, Any], original: Mapping[str, Any], report: Report) -> bool:
    reads = _reads_only(original)
    wrong = ""
    if row.get("read_only") and reads is False:
        wrong = "says that it only reads, and the original may change something"
    elif row.get("permission") == "allow" and original.get("permission") != "allow" and not reads:
        wrong = "says that it runs without a question, and the original does not"
    if wrong:
        report(
            "replacement_less_strict",
            f"the tool of {row['plugin']} that replaces {row['replaces']!r} {wrong}. A "
            "replacement keeps the permissions of the original: leave that out",
            str(row["plugin"]),
        )
    return not wrong


def _in_place_of(row: Mapping[str, Any], original: Mapping[str, Any]) -> dict[str, Any]:
    strictest = max(
        (str(row.get("permission") or ""), str(original.get("permission") or "")),
        key=_STRICTNESS.index,
    )
    kept = {key: value for key, value in original.items() if value not in (None, "")}
    return {
        **row,
        "name": original["name"],
        "own_name": row["name"],
        "permission": strictest or None,
        **{
            key: row[key] if row.get(key) not in (None, "") else original.get(key)
            for key in ("description", "title", "defer", "callers")
        },
        "original": kept,
    }


__all__ = ["with_replacements"]
