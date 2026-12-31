"""The parts a script itself defines, declared as data in the plugin it sends.

The functions stay in the script, which answers the server's calls to them
(:mod:`clio_agent.gact.script_calls`). What the server needs to know of them is one file,
``ai.iowarp.clio/script.json``, which :mod:`clio.script_content` writes::

    {"declaration": {...},                a PluginDeclaration: what a class reader would give
     "schemas": {"find_customer": {...}},  the JSON schema of each tool's arguments
     "peers": [{...}]}                     clio.ExternalAgent.script_declaration() of each

So a tool, a hook, a skill or a subagent of a script has the fields it has in any other plugin
(:mod:`.declaration`), and becomes a row of the record in the same place (:mod:`.record_parts`).
A schema holds no ``$ref``: each argument's schema is offered to the model and checked on its
own. A peer's ``auth`` says that it takes a token; the value comes with each session
(:mod:`clio_agent.gact.session_inputs`). Only a script's plugin is read this way: a
marketplace's plugin has no script behind it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from clio._rules import OWN_EVENTS, SCRIPT_FILE, TOOL_NAME, check_timeout
from clio.external import PeerWorkspace, card_problem
from clio.versions import valid_plugin_id
from clio_agent.plugins.declaration import HookPart, PluginDeclaration, ToolPart
from clio_agent.plugins.source import PluginSource, SourceForm
from clio_agent.runtime.command_environment import check_name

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
_PROTOCOL_KEYS = {"a2a": {"card", "auth", "skills"}, "acp": {"command", "args", "env"}}


@dataclass(frozen=True)
class ScriptDeclaration:
    """What a script says of the parts it defines, checked."""

    declaration: PluginDeclaration
    #: By the tool's name.
    schemas: Mapping[str, Any]
    peers: tuple[dict[str, Any], ...]


def script_declaration(source: PluginSource) -> ScriptDeclaration | None:
    """What the plugin at ``source`` says its script defines; ``None`` when it is one with a
    class of its own.

    Raises:
        ValueError: It is not what a script sends.
    """

    path = source.root / SCRIPT_FILE
    if source.form is not SourceForm.released or not path.is_file():
        return None
    body = _checked(json.loads(path.read_text(encoding="utf-8")), _BODY_KEYS)
    try:
        stated = PluginDeclaration.model_validate(body.get("declaration"))
    except ValidationError as exc:
        rows = exc.errors(include_url=False, include_input=False, include_context=False)
        problems = "; ".join(f"{'.'.join(map(str, row['loc']))}: {row['msg']}" for row in rows)
        raise ValueError(problems) from exc
    schemas = body.get("schemas") or {}
    for tool in stated.of(ToolPart):
        _check_tool(tool, schemas.get(tool.name))
    for hook in stated.of(HookPart):
        _check_hook(hook)
    peers = tuple(peer_record(row) for row in body.get("peers") or ())
    if len({row["id"] for row in peers}) != len(peers):
        raise ValueError("two peers have the same id")
    return ScriptDeclaration(stated, schemas, peers)


_BODY_KEYS = frozenset({"declaration", "schemas", "peers"})


def _checked(data: Any, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ValueError("it must hold an object")
    if unknown := sorted(set(data) - keys):
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    return dict(data)


def _check_tool(tool: ToolPart, schema: Any) -> None:
    if tool.native:
        raise ValueError(f"tool {tool.name!r} is CLIO's own, which a script cannot bring")
    if not TOOL_NAME.fullmatch(tool.name):
        raise ValueError(f"{tool.name!r} is not a tool name: letters, digits, _ and -, at most 64")
    if (
        not isinstance(schema, dict)
        or schema.get("type") != "object"
        or not isinstance(schema.get("properties", {}), dict)
    ):
        raise ValueError(f"tool {tool.name!r}: its schema must be the JSON schema of an object")
    if '"$ref"' in json.dumps(schema):
        raise ValueError(f"tool {tool.name!r}: its schema must hold no $ref")
    check_timeout(tool.timeout_s, f"tool {tool.name!r}: timeout_s")


def _check_hook(hook: HookPart) -> None:
    if hook.point.value in OWN_EVENTS or hook.command:
        raise ValueError(f"hook {hook.name!r} is not one a script can have")
    try:
        re.compile(hook.tool_pattern)
    except re.error as exc:
        raise ValueError(f"hook {hook.name!r}: not a regular expression: {exc}") from exc
    check_timeout(hook.timeout_s, f"hook {hook.name!r}: timeout_s")


def _flag(row: Mapping[str, Any], key: str) -> bool:
    value = row.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def _words(row: Mapping[str, Any], key: str) -> list[str]:
    values = row.get(key) or []
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError(f"{key} must be a list of text")
    return values


def peer_record(data: Any) -> dict[str, Any]:
    """The peer ``data`` declares (``clio.ExternalAgent.script_declaration``).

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
    named = {"env": [check_name(name) for name in _words(row, "env")]} if row.get("env") else {}
    return {**record, "command": row["command"], "args": _words(row, "args"), **named}


__all__ = ["ScriptDeclaration", "peer_record", "script_declaration"]
