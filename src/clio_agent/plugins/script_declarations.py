"""A script's own tools and hooks, declared as data in its script plugin.

The functions stay in the script, which answers the server's calls to them
(:mod:`clio_agent.gact.script_calls`). What the server needs to know of each is one file::

    ai.iowarp.clio/tools/<name>.json
        {"name", "title", "description", "input_schema", "read_only", "timeout_s",
         "defer", "callers", "permission"}
    ai.iowarp.clio/hooks/<position>-<id>.json
        {"id", "event", "tools", "before", "after", "fail_closed", "offline"}

``input_schema`` is the JSON schema of the arguments object, without ``$ref``: each
argument's schema is offered to the model and checked on its own. ``event`` is one of
:data:`clio.hooks.HOOK_EVENTS`. ``offline`` says what the hook does when the script is not
running: ``refuse`` what it was asked about, or ``skip``. Hooks run in the order of their
files' names, then as ``before`` and ``after`` say. Only a script plugin is read this
way: a marketplace's plugin has no script behind it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from clio.hooks import HOOK_EVENTS
from clio_agent.plugins.records import Diagnostic, HookRecord, ToolRecord
from clio_agent.tools.declared_timeouts import check_timeout
from clio_agent.tools.tool_settings import check_callers, check_permission

#: What every model provider takes as a tool's name.
TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
OFFLINE = ("refuse", "skip")
#: Events of a session's own life. The script makes and ends the session itself, before
#: and after anything here could call it.
OWN_EVENTS = frozenset({"session_start", "session_end"})

_TOOL_KEYS = frozenset(
    {
        "name",
        "title",
        "description",
        "input_schema",
        "read_only",
        "timeout_s",
        "defer",
        "callers",
        "permission",
    }
)
_HOOK_KEYS = frozenset({"id", "event", "tools", "before", "after", "fail_closed", "offline"})


def _checked(data: Any, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ValueError("it must hold an object")
    if unknown := sorted(set(data) - keys):
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    return dict(data)


def _flag(row: Mapping[str, Any], key: str) -> bool:
    value = row.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def tool_record(data: Any) -> ToolRecord:
    """The tool a file's ``data`` declares.

    Raises:
        ValueError: It is not what a script sends.
    """

    row = _checked(data, _TOOL_KEYS)
    name = str(row.get("name") or "")
    if not TOOL_NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a tool name: letters, digits, _ and -, at most 64")
    schema = row.get("input_schema")
    if (
        not isinstance(schema, dict)
        or schema.get("type") != "object"
        or not isinstance(schema.get("properties", {}), dict)
    ):
        raise ValueError("input_schema must be the JSON schema of an object")
    if '"$ref"' in json.dumps(schema):
        raise ValueError("input_schema must hold no $ref")
    check_callers(row.get("callers"), f"tool {name!r}")
    check_permission(row.get("permission"), f"tool {name!r}")
    return ToolRecord(
        name=name,
        kind="script",
        description=str(row.get("description") or ""),
        title=str(row.get("title") or ""),
        read_only=_flag(row, "read_only"),
        # Listed unless the script says otherwise: it named the tool for this very agent.
        defer=_flag(row, "defer"),
        callers=row.get("callers"),
        permission=row.get("permission"),
        input_schema=schema,
        timeout_s=check_timeout(row.get("timeout_s"), f"tool {name!r}: timeout_s"),
    )


def hook_record(data: Any, plugin: str) -> HookRecord:
    """The hook a file's ``data`` declares; its id is qualified with ``plugin``.

    Raises:
        ValueError: It is not what a script sends.
    """

    row = _checked(data, _HOOK_KEYS)
    own, event = str(row.get("id") or ""), str(row.get("event") or "")
    if not own:
        raise ValueError("a hook has an id")
    if event not in HOOK_EVENTS or event in OWN_EVENTS:
        raise ValueError(f"{event!r} is not an event a script's hook can have")
    if row.get("offline") not in OFFLINE:
        raise ValueError(f"offline must be one of: {', '.join(OFFLINE)}")
    tools = str(row.get("tools") or "")
    try:
        re.compile(tools)
    except re.error as exc:
        raise ValueError(f"tools is not a regular expression: {exc}") from exc
    return HookRecord(
        id=f"{plugin}.{own}",
        event=HOOK_EVENTS[event],
        kind="script",
        tools=tools,
        before=_qualified(row, "before", plugin),
        after=_qualified(row, "after", plugin),
        fail_closed=_flag(row, "fail_closed"),
        offline=str(row["offline"]),
    )


def _qualified(row: Mapping[str, Any], key: str, plugin: str) -> tuple[str, ...]:
    names = row.get(key) or []
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError(f"{key} must be a list of hook ids")
    return tuple(name if "." in name else f"{plugin}.{name}" for name in names)


def read_script_declarations(
    clio_dir: Path, plugin: str
) -> tuple[tuple[ToolRecord, ...], tuple[HookRecord, ...], list[Diagnostic]]:
    """Every tool and hook a script plugin declares, and what is wrong with the others."""

    diagnostics: list[Diagnostic] = []

    def read[T](folder: str, build: Callable[[Any], T]) -> tuple[T, ...]:
        found = []
        for path in sorted((clio_dir / folder).glob("*.json")):
            try:
                found.append(build(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError) as exc:
                message = f"{folder}/{path.name}: {exc}"
                diagnostics.append(
                    Diagnostic("error", "script_declaration_invalid", message, plugin)
                )
        return tuple(found)

    tools = read("tools", tool_record)
    hooks = read("hooks", lambda data: hook_record(data, plugin))
    return tools, hooks, diagnostics


__all__ = ["OWN_EVENTS", "TOOL_NAME", "hook_record", "read_script_declarations", "tool_record"]
