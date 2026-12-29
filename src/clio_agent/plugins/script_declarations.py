"""A script's own tools, hooks and peers, declared as data in its script plugin.

The functions stay in the script, which answers the server's calls to them
(:mod:`clio_agent.gact.script_calls`). What the server needs to know of each is one file::

    ai.iowarp.clio/tools/<name>.json
        {"name", "title", "description", "input_schema", "read_only", "timeout_s",
         "defer", "callers", "permission"}
    ai.iowarp.clio/hooks/<position>-<id>.json
        {"id", "event", "tools", "before", "after", "fail_closed", "offline"}
    ai.iowarp.clio/peers/<id>.json
        {"id", "protocol", "title", "description", "subagent", "profile", "workspace_mode",
         "surfaces", "model_proxy", "mcp_bridge", "client_capabilities"}
        and {"card", "auth", "skills"} for a2a, {"command", "args"} for acp

``input_schema`` is the JSON schema of the arguments object, without ``$ref``: each
argument's schema is offered to the model and checked on its own. ``event`` is one of
:data:`clio.hooks.HOOK_EVENTS`. ``offline`` says what the hook does when the script is not
running: ``refuse`` what it was asked about, or ``skip``. Hooks run in the order of their
files' names, then as ``before`` and ``after`` say. A peer's ``auth`` says that it takes a
token; the value comes with each session (:mod:`clio_agent.gact.session_inputs`). Only a script plugin is read this
way: a marketplace's plugin has no script behind it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from clio.external import PeerWorkspace, card_problem
from clio.hooks import HOOK_EVENTS
from clio.versions import valid_plugin_id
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
#: What a peer says whichever way CLIO talks to it. A launcher is Python the server would
#: import, so a script sends none.
_PEER_KEYS = frozenset(
    {
        "id",
        "protocol",
        "title",
        "description",
        "subagent",
        "profile",
        "workspace_mode",
        "surfaces",
        "model_proxy",
        "mcp_bridge",
        "client_capabilities",
    }
)
_PROTOCOL_KEYS = {"a2a": {"card", "auth", "skills"}, "acp": {"command", "args"}}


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


def _words(row: Mapping[str, Any], key: str) -> list[str]:
    values = row.get(key) or []
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError(f"{key} must be a list of text")
    return values


def peer_record(data: Any) -> dict[str, Any]:
    """The peer a file's ``data`` declares.

    Raises:
        ValueError: It is not what a script sends.
    """

    protocol = str(data.get("protocol") or "") if isinstance(data, Mapping) else ""
    if protocol not in _PROTOCOL_KEYS:
        raise ValueError("protocol must be a2a or acp")
    row = _checked(data, _PEER_KEYS | _PROTOCOL_KEYS[protocol])
    subagent = _checked(row.get("subagent"), frozenset({"id", "description"}))
    for name in (row.get("id"), subagent.get("id")):
        if not isinstance(name, str) or not valid_plugin_id(name) or name == "self":
            raise ValueError(f"{name!r} is not a peer's id or subagent name")
    texts = {
        key: str(row.get(key) or "")
        for key in ("id", "protocol", "title", "description", "profile", "workspace_mode")
    }
    if texts["workspace_mode"] not in {mode.value for mode in PeerWorkspace}:
        raise ValueError(f"workspace_mode must be one of: {', '.join(PeerWorkspace)}")
    capabilities = row.get("client_capabilities") or {}
    if not isinstance(capabilities, dict):
        raise ValueError("client_capabilities must be an object")
    record = {
        **texts,
        "subagent": {"id": subagent["id"], "description": str(subagent.get("description") or "")},
        "surfaces": _words(row, "surfaces"),
        "model_proxy": _flag(row, "model_proxy"),
        "mcp_bridge": _flag(row, "mcp_bridge"),
        "client_capabilities": capabilities,
    }
    if protocol == "a2a":
        auth = _flag(row, "auth")
        if problem := card_problem(row.get("card"), with_token=auth):
            raise ValueError(f"card {problem}")
        return {**record, "card": row["card"], "auth": auth, "skills": _words(row, "skills")}
    if not isinstance(row.get("command"), str) or not row["command"].strip():
        raise ValueError("command must name a program")
    return {**record, "command": row["command"], "args": _words(row, "args")}


def read_script_declarations(
    clio_dir: Path, plugin: str
) -> tuple[
    tuple[ToolRecord, ...], tuple[HookRecord, ...], tuple[dict[str, Any], ...], list[Diagnostic]
]:
    """Every tool, hook and peer a script plugin declares, and what is wrong with the others."""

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
    peers = read("peers", peer_record)
    if len({row["id"] for row in peers}) != len(peers):
        message = "two peers have the same id"
        diagnostics.append(Diagnostic("error", "script_declaration_invalid", message, plugin))
    return tools, hooks, peers, diagnostics


__all__ = [
    "OWN_EVENTS",
    "TOOL_NAME",
    "hook_record",
    "peer_record",
    "read_script_declarations",
    "tool_record",
]
