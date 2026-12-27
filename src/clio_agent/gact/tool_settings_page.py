"""The plugin tools page: each tool's permission and I/O, and saving the person's choices.

Reads (``GET /v1/settings/tools``), for one installed plugin (``?ref=``) or one MCP
server by name (``?server=``, for a server no plugin brings):

- each MCP tool's declared ``input_schema`` from the loaded definition, so its
  details can show its inputs (built-in schemas come from the tool catalog);
- its tools, grouped into read-only and write tools by their flags: MCP
  ``readOnlyHint`` / ``destructiveHint`` annotations (from the agent runtime's loaded
  MCP definitions), CLIO's built-in annotations (the tool catalog), a built-in's
  declared ``read_only`` (recorded when an agent was built) and a Python tool's
  ``read_only``; a tool whose flags are not known yet is in the write group, as the
  gate treats it;
- for each tool the plugin's declared defaults, the deployment's ``tools.permissions``
  and ``tools.callers``, the person's saved rules that name it (with their scope), and
  what happens in each approval mode for a direct call and for a call from a
  ``run_code`` script.

Writes (``PUT /v1/settings/tools``): the person's permission is a policy rule in the
existing store (``/v1/policies``, validated by ``_validate_permission_policies``), one
rule per tool for every workspace; their I/O choice is ``tools.callers`` in the user
``config.yaml`` (:mod:`clio_agent.user_config_document`), since no policy concept
exists for it. No new store.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, get_args

from clio_agent import conf
from clio_agent.gact.code_mode.grants import covering_postures
from clio_agent.gact.runtime import tool_permission_layers as layers
from clio_agent.gact.runtime.permission_policies import POLICY_LOCK
from clio_agent.tools.tool_settings import (
    CALLERS,
    CALLERS_BOTH,
    CALLERS_DIRECT,
    PERMISSIONS,
    annotation_permission,
    configured_callers,
    configured_permissions,
)
from clio_agent.user_config_document import (
    USER_CONFIG_LOCK,
    read_document,
    user_config_path,
    write_document,
)

__all__ = [
    "approval_modes",
    "remove_rule",
    "save_tool_settings",
    "server_tools_view",
    "server_tools_view_async",
    "tools_view",
    "tools_view_async",
]

#: Outcome words the page shows (with the mode's name beside them).
RUNS = "runs"
ASKS = "asks"
BLOCKED = "blocked"
REVIEWED = "reviewed"
COVERED = "covered"
UNAVAILABLE = "unavailable"


def approval_modes() -> tuple[str, ...]:
    """The session approval modes, from the session defaults' own type."""
    from clio_agent.gact.session_defaults import SessionDefaults  # noqa: PLC0415

    return tuple(get_args(SessionDefaults.model_fields["approval_mode"].annotation))


def _plugin(app: Any, ref: str) -> Any:
    from clio_agent.connectors.follow import carriers  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    service = plugin_service(app)
    service.ready()
    records = list(service.store.records())
    for record in records:
        if f"{record.marketplace}/{record.id}" == ref:
            return record
    for carrier in carriers(records):
        if f"{carrier.marketplace}/{carrier.id}" == ref:
            return carrier
    raise StoreError("plugin_not_found", f"Plugin {ref!r} is not installed")


def _mcp_definitions(app: Any) -> dict[str, Any]:
    """Cached definitions from the default executor and every resident workspace fleet.

    A conversation mounts its servers in its workspace's executor, not the default
    one, so reading only ``agent.tool_executor`` misses every server a session loaded.
    """

    agent = getattr(app.state, "agent", None)
    executors = [getattr(agent, "tool_executor", None)]
    workspace_state = getattr(agent, "_workspace_state", None)
    if callable(workspace_state):
        lock, workspace_executors, _leases = workspace_state()
        with lock:
            executors.extend(workspace_executors.values())
    merged: dict[str, Any] = {}
    for executor in executors:
        get_definitions = getattr(executor, "get_all_tool_definitions", None)
        definitions = get_definitions() if callable(get_definitions) else {}
        if isinstance(definitions, Mapping):
            for key, definition in definitions.items():
                merged.setdefault(key, definition)
    return merged


def _flags(annotations: Mapping[str, Any] | None) -> tuple[bool, bool]:
    from clio_agent.tools.catalog import annotations_are_read_only  # noqa: PLC0415

    destructive = bool(annotations and annotations.get("destructiveHint") is True)
    return annotations_are_read_only(annotations), destructive


@lru_cache(maxsize=1)
def _native_tool_facts() -> dict[str, dict[str, Any]]:
    """Declared flags, callers and description for every CLIO native tool, before any agent runs."""
    from clio_agent.gact.agents.native_tool_registry import (  # noqa: PLC0415
        NATIVE_TOOL_NAMES,
        build_native_tools,
    )
    from clio_agent.gact.agents.skill_runtime import (  # noqa: PLC0415
        build_load_skill_tool,
        build_spawn_skill_task_tool,
    )
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        BOOKKEEPING_ATTR,
        READ_ONLY_ATTR,
        callable_title,
    )
    from clio_agent.gact.agents.variant_drafts import build_draft_alternatives_tool  # noqa: PLC0415
    from clio_agent.gact.science_log.report import build_write_study_report_tool  # noqa: PLC0415
    from clio_agent.gact.spawn_tools import build_spawn_runtime_tools  # noqa: PLC0415
    from clio_agent.tools.tool_settings import CALLERS_ATTR, SELF_GATED_ATTR  # noqa: PLC0415

    # Duck-typed stand-ins: the page lists tool descriptions, it never runs them.
    dummy: Any = SimpleNamespace(id="clio", mcp_servers=(), tools=(), skills=(), plugins=())
    dummy_skill_runtime: Any = SimpleNamespace(resolved={})
    available, _, _ = build_native_tools(
        dummy,
        NATIVE_TOOL_NAMES,
        {},
        supports_vision=True,
        supports_pdf=True,
        a2ui_catalogs=True,
        describe_all=True,
    )
    runtime_tools = [
        build_load_skill_tool(dummy, dummy_skill_runtime),
        build_spawn_skill_task_tool(dummy, dummy_skill_runtime),
        build_draft_alternatives_tool(),
        build_write_study_report_tool(),
        *build_spawn_runtime_tools(None, dummy),
    ]
    for tool in runtime_tools:
        name = getattr(tool, "name", "")
        if name and name not in available:
            available[name] = tool

    facts: dict[str, dict[str, Any]] = {}
    for name, tool in available.items():
        func = getattr(tool, "func", None)
        if func is None or not hasattr(func, READ_ONLY_ATTR):
            continue
        facts[name] = {
            "title": callable_title(tool),
            "read_only": bool(getattr(func, READ_ONLY_ATTR, False)),
            "bookkeeping": bool(getattr(func, BOOKKEEPING_ATTR, False)),
            "self_gated": bool(getattr(func, SELF_GATED_ATTR, False)),
            "callers": str(getattr(func, CALLERS_ATTR, "") or ""),
            "description": str(getattr(tool, "desc", "") or ""),
        }
    return facts


def _tool_rows(
    app: Any,
    record: Any,
    extra_definitions: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """``name``, ``kind``, ``server``, flags and description for the plugin's tools."""
    from clio_agent.gact.agents.tool_instrumentation import sanitize_tool_title  # noqa: PLC0415
    from clio_agent.gact.routes.catalog_runtime_tools import runtime_tool_value  # noqa: PLC0415
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415
    from clio_agent.gact.tool_settings_discovery import (  # noqa: PLC0415
        builtin_gateway_definitions,
    )
    from clio_agent.tools.builtin_annotations import BUILTIN_TOOL_TITLES  # noqa: PLC0415
    from clio_agent.tools.catalog import (  # noqa: PLC0415
        _BUILTIN_ANNOTATIONS,
        normalize_mcp_annotations,
    )

    facts = per_app_dict("tool_facts", app=app)
    native_facts = _native_tool_facts()
    rows: list[dict[str, Any]] = []
    for tool in record.tools:
        fact = facts.get(tool.name) or native_facts.get(tool.name)
        native_fact = native_facts.get(tool.name)
        row = {
            "name": tool.name,
            "title": str(
                sanitize_tool_title(tool.title)
                or BUILTIN_TOOL_TITLES.get(tool.name)
                or (fact.get("title") if fact else "")
                or (native_fact.get("title") if native_fact else "")
                or ""
            ),
            "kind": tool.kind,
            "server": "",
            "description": tool.description,
        }
        if tool.name in _BUILTIN_ANNOTATIONS:
            read_only, destructive = _flags(_BUILTIN_ANNOTATIONS[tool.name])
            row.update(read_only=read_only, destructive=destructive, flags_known=True)
            if fact:
                if fact["callers"]:
                    row["own_callers"] = fact["callers"]
                if not row["description"] and fact["description"]:
                    row["description"] = fact["description"]
        elif tool.kind == "python":
            row.update(read_only=tool.read_only, destructive=False, flags_known=True)
        elif fact is not None:
            row.update(
                read_only=fact["read_only"],
                destructive=False,
                flags_known=True,
                self_gated=fact["self_gated"],
                own_callers=fact["callers"],
                description=fact["description"],
            )
        else:
            row.update(read_only=False, destructive=False, flags_known=False)
        rows.append(row)
    definitions = _mcp_definitions(app)
    for key, definition in builtin_gateway_definitions().items():
        definitions.setdefault(key, definition)
    if extra_definitions:
        for key, definition in extra_definitions.items():
            definitions.setdefault(key, definition)
    for server in sorted(record.mcp_servers):
        found = False
        for key, definition in sorted(definitions.items()):
            name = str(runtime_tool_value(definition, "name") or key)
            if not name.startswith(f"{server}_"):
                continue
            found = True
            annotations = normalize_mcp_annotations(definition)
            read_only, destructive = _flags(annotations)
            hints_declared = bool(
                annotations and ("readOnlyHint" in annotations or "destructiveHint" in annotations)
            )
            schema = runtime_tool_value(definition, "input_schema", "inputSchema")
            rows.append(
                {
                    "name": name,
                    "title": str(
                        BUILTIN_TOOL_TITLES.get(name)
                        or runtime_tool_value(definition, "title")
                        or (annotations.get("title") if isinstance(annotations, Mapping) else "")
                        or ""
                    ),
                    "kind": "mcp",
                    "server": server,
                    "description": str(runtime_tool_value(definition, "description") or ""),
                    "input_schema": dict(schema) if isinstance(schema, Mapping) else {},
                    "read_only": read_only,
                    "destructive": destructive,
                    "flags_known": hints_declared,
                    "_annotations": annotations,
                }
            )
        if not found:
            rows.append({"name": f"{server}_*", "kind": "mcp_pending", "server": server})
    return rows


def _person_rules(app: Any, name: str) -> list[dict[str, Any]]:
    """The person's saved rules that name ``name`` exactly, with their scope in words."""
    rules = []
    for policy in getattr(app.state, "permission_policies", []) or []:
        if not isinstance(policy, Mapping) or policy.get("tool_name_pattern") != name:
            continue
        scope = str(policy.get("scope") or "")
        scope_id = str(policy.get("scope_id") or "")
        rules.append(
            {
                "scope": scope,
                "scope_id": scope_id,
                "where": "everywhere" if not scope_id else scope,
                "action": str(policy.get("action") or ""),
                "path_pattern": str(policy.get("path_pattern") or ""),
            }
        )
    return rules


def _everywhere_rule(rules: Iterable[Mapping[str, Any]]) -> str:
    for rule in rules:
        if rule["where"] == "everywhere" and not rule["path_pattern"]:
            return (
                "ask"
                if rule["action"] == "ask"
                else "deny"
                if rule["action"] == "deny"
                else "allow"
            )
    return ""


def _outcome(row: Mapping[str, Any], rule: str, default: str, mode: str, script: bool) -> str:
    """What happens to a call of the tool in ``mode`` (direct, or from a script)."""
    layered = layers.decide(rule, default, approval_mode=mode)
    if layered.action == "deny":
        return BLOCKED
    if script and row["callers"] == CALLERS_DIRECT:
        return UNAVAILABLE
    if not script and row["callers"] == "code":
        return UNAVAILABLE  # only in scripts (offered directly when an agent lacks run_code)
    if layered.action:
        return {"deny": BLOCKED, "allow": RUNS, "ask": ASKS}[layered.action]
    if row.get("read_only"):
        return RUNS
    from clio_agent.tools.catalog import _BUILTIN_ANNOTATIONS  # noqa: PLC0415

    if (
        row["kind"] in ("native", "python")
        and not row.get("self_gated")
        and row["name"] not in _BUILTIN_ANNOTATIONS
    ):
        return RUNS  # CLIO's own and plugins' Python tools act without the mode's question
    from clio_agent.gact.permission_gate import default_decision  # noqa: PLC0415

    context = (
        {"kind": "external_mcp", "annotations": row["_annotations"]}
        if row.get("_annotations")
        else None
    )
    if default_decision(mode, "tool", row["name"], {}, context) == "allow":
        return RUNS
    if script and mode in covering_postures():
        return COVERED
    return REVIEWED if mode == "ai-review" else ASKS


def _server_defs_slice(defs: Mapping[str, Any], server: str) -> dict[str, Any]:
    from clio_agent.gact.routes.catalog_runtime_tools import runtime_tool_value  # noqa: PLC0415

    prefix = f"{server}_"
    out: dict[str, Any] = {}
    for key, definition in defs.items():
        name = str(runtime_tool_value(definition, "name") or key)
        if name.startswith(prefix):
            out[name] = definition
    return out


def tools_view(app: Any, ref: str) -> dict[str, Any]:
    """The tools page for the installed plugin ``ref`` (``marketplace/plugin``)."""
    from clio_agent.gact.tool_settings_discovery import (  # noqa: PLC0415
        builtin_gateway_definitions,
        describe_manifest_diff,
        load_plugin_tools_manifest,
    )

    record = _plugin(app, ref)
    live_defs = _mcp_definitions(app)
    gateway_defs = builtin_gateway_definitions()
    extra: dict[str, Any] = {}
    manifest_diffs: dict[str, str] = {}
    for server in sorted(record.mcp_servers):
        manifest_defs, plugin_version = load_plugin_tools_manifest(record, server)
        if not manifest_defs:
            continue
        server_live = _server_defs_slice(live_defs, server) or _server_defs_slice(
            gateway_defs, server
        )
        if server_live:
            diff = describe_manifest_diff(
                server, manifest_defs, server_live, plugin_version=plugin_version
            )
            if diff:
                manifest_diffs[server] = diff
        else:
            extra.update(manifest_defs)
    return _view(
        app,
        ref,
        record,
        extra_definitions=extra or None,
        server_manifest_diffs=manifest_diffs or None,
    )


def server_tools_view(app: Any, server: str) -> dict[str, Any]:
    """The same page for one MCP server by name, whoever configured it.

    A server the person or a workspace configured belongs to no plugin, so it has no
    plugin defaults: its tools' permission and I/O come from their MCP annotations, the
    deployment and the person's own choices. Until a conversation has loaded the server
    its name is in ``servers_not_loaded``.
    """
    if not server.strip():
        raise ValueError("server must name an MCP server")
    record = SimpleNamespace(tools=(), mcp_servers=(server,), disclosure={})
    return _view(app, server, record)


async def _discover_missing_servers(
    app: Any,
    record: Any,
    *,
    refresh: bool = False,
    probe_cold: bool = True,
) -> tuple[dict[str, Any], dict[str, str], dict[str, dict[str, str]], dict[str, str]]:
    import asyncio  # noqa: PLC0415

    from clio_agent.gact.tool_settings_discovery import (  # noqa: PLC0415
        builtin_gateway_definitions,
        describe_manifest_diff,
        discover_server_tools_detailed,
        load_plugin_tools_manifest,
    )

    gateway_defs = builtin_gateway_definitions()
    live_defs = _mcp_definitions(app)

    manifests: dict[str, tuple[dict[str, dict[str, Any]], str]] = {}
    to_probe: list[str] = []
    manifest_diffs: dict[str, str] = {}

    for server in sorted(record.mcp_servers):
        manifest_defs, plugin_version = await asyncio.to_thread(
            load_plugin_tools_manifest, record, server
        )
        if manifest_defs:
            manifests[server] = (manifest_defs, plugin_version)

        gw_slice = _server_defs_slice(gateway_defs, server)
        if gw_slice:
            if manifest_defs:
                diff = describe_manifest_diff(
                    server, manifest_defs, gw_slice, plugin_version=plugin_version
                )
                if diff:
                    manifest_diffs[server] = diff
            continue
        live_slice = _server_defs_slice(live_defs, server)
        if not refresh and live_slice:
            if manifest_defs:
                diff = describe_manifest_diff(
                    server, manifest_defs, live_slice, plugin_version=plugin_version
                )
                if diff:
                    manifest_diffs[server] = diff
            continue
        to_probe.append(server)

    if not to_probe:
        return {}, {}, {}, manifest_diffs

    results = await asyncio.gather(
        *(
            discover_server_tools_detailed(
                app, s, record=record, refresh=refresh, probe_cold=probe_cold
            )
            for s in to_probe
        ),
        return_exceptions=True,
    )
    extra: dict[str, Any] = {}
    errors: dict[str, str] = {}
    error_details: dict[str, dict[str, str]] = {}
    for server, outcome in zip(to_probe, results, strict=True):
        if isinstance(outcome, BaseException):
            msg = str(outcome) or "Could not load tools from this server."
            errors[server] = msg
            error_details[server] = {
                "message": msg,
                "code": type(outcome).__name__,
                "detail": msg,
            }
            continue
        found_defs, err, err_detail = outcome
        manifest_entry = manifests.get(server)
        if found_defs:
            extra.update(found_defs)
            if manifest_entry:
                diff = describe_manifest_diff(
                    server, manifest_entry[0], found_defs, plugin_version=manifest_entry[1]
                )
                if diff:
                    manifest_diffs[server] = diff
        elif err:
            errors[server] = err
            error_details[server] = (
                dict(err_detail)
                if isinstance(err_detail, Mapping)
                else {"message": err, "code": "", "detail": err}
            )
        elif manifest_entry:
            # Server has not started yet and has no error: show the plugin's shipped tools.json.
            extra.update(manifest_entry[0])
    return extra, errors, error_details, manifest_diffs


async def tools_view_async(app: Any, ref: str, *, refresh: bool = False) -> dict[str, Any]:
    """Async tools page for installed plugin ``ref``, probing/caching its MCP servers."""
    import asyncio  # noqa: PLC0415

    record = await asyncio.to_thread(_plugin, app, ref)
    probe_cold = refresh or getattr(record, "marketplace", None) == "clio-connectors"
    extra, errors, error_details, manifest_diffs = await _discover_missing_servers(
        app, record, refresh=refresh, probe_cold=probe_cold
    )
    return await asyncio.to_thread(
        _view,
        app,
        ref,
        record,
        extra_definitions=extra,
        server_errors=errors,
        server_error_details=error_details,
        server_manifest_diffs=manifest_diffs,
    )


async def server_tools_view_async(
    app: Any, server: str, *, refresh: bool = False
) -> dict[str, Any]:
    """Async tools page for one MCP server, probing/caching its MCP tools/list."""
    import asyncio  # noqa: PLC0415

    if not server.strip():
        raise ValueError("server must name an MCP server")
    record = SimpleNamespace(tools=(), mcp_servers=(server,), disclosure={})
    extra, errors, error_details, manifest_diffs = await _discover_missing_servers(
        app, record, refresh=refresh, probe_cold=refresh
    )
    return await asyncio.to_thread(
        _view,
        app,
        server,
        record,
        extra_definitions=extra,
        server_errors=errors,
        server_error_details=error_details,
        server_manifest_diffs=manifest_diffs,
    )


def _view(
    app: Any,
    label: str,
    record: Any,
    *,
    extra_definitions: Mapping[str, Any] | None = None,
    server_errors: Mapping[str, str] | None = None,
    server_error_details: Mapping[str, Mapping[str, str]] | None = None,
    server_manifest_diffs: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    disclosure = record.disclosure.get("servers") or {}
    deployment_permissions = configured_permissions()
    deployment_callers = configured_callers()
    errors = dict(server_errors or {})
    error_details = {k: dict(v) for k, v in (server_error_details or {}).items()}
    tools = []
    pending = []
    for row in _tool_rows(app, record, extra_definitions=extra_definitions):
        if row["kind"] == "mcp_pending":
            if row["server"] not in errors:
                pending.append(row["server"])
            continue
        name = row["name"]
        declared_row = next((t for t in record.tools if t.name == name), None)
        server = disclosure.get(row["server"]) or {}
        bare = name[len(row["server"]) + 1 :] if row["server"] else ""
        entry = (server.get("tools") or {}).get(bare) or {}
        plugin_permission = (
            (declared_row.permission if declared_row else None)
            or entry.get("permission")
            or server.get("permission")
        )
        plugin_callers = (
            (declared_row.callers if declared_row else None)
            or entry.get("callers")
            or server.get("callers")
            or row.get("own_callers")
            or CALLERS_BOTH
        )
        rules = _person_rules(app, name)
        default = deployment_permissions.get(name) or plugin_permission or ""
        callers = deployment_callers.get(name) or plugin_callers
        row.update(
            group="read" if row["read_only"] else "write",
            plugin_permission=plugin_permission
            or annotation_permission(row["read_only"], row["destructive"]),
            plugin_permission_source="plugin" if plugin_permission else "annotations",
            configured_permission=deployment_permissions.get(name, ""),
            rules=rules,
            permission=_everywhere_rule(rules),
            plugin_callers=plugin_callers,
            # A built-in's own declaration is read from the tool as built: before an agent
            # has loaded it, ``both`` here may not be its real default.
            plugin_callers_known=bool(
                row.get("flags_known") or row["kind"] != "native" or plugin_callers != CALLERS_BOTH
            ),
            configured_callers=deployment_callers.get(name, ""),
            callers=callers,
        )
        rule = _everywhere_rule(rules)
        row["outcomes"] = {
            mode: {
                "direct": _outcome(row, rule, default, mode, False),
                "script": _outcome(row, rule, default, mode, True),
            }
            for mode in approval_modes()
        }
        row.pop("_annotations", None)
        tools.append(row)
    return {
        "plugin": label,
        "approval_modes": list(approval_modes()),
        "covering_modes": sorted(covering_postures() & set(approval_modes())),
        "tools": tools,
        "servers_not_loaded": pending,
        "server_errors": errors,
        "server_error_details": error_details,
        "server_manifest_diffs": dict(server_manifest_diffs or {}),
    }


def save_tool_settings(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Save the person's permission and/or I/O choice for ``body["tools"]``.

    ``permission``: ``allow``, ``ask``, ``deny`` or ``null`` (remove the person's rule
    for every workspace). ``callers``: ``direct``, ``code``, ``both`` or ``null`` (back to
    the plugin's default). Raises ``ValueError`` on a bad request.
    """
    names = body.get("tools")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        raise ValueError("tools must be a non-empty list of tool names")
    if "permission" in body:
        value = body["permission"]
        if value is not None and value not in PERMISSIONS:
            raise ValueError(f"permission must be one of {', '.join(PERMISSIONS)} or null")
        with POLICY_LOCK:
            _save_rules(app, names, value)
    if "callers" in body:
        value = body["callers"]
        if value is not None and value not in CALLERS:
            raise ValueError(f"callers must be one of {', '.join(CALLERS)} or null")
        _save_callers(names, value)
    if not {"permission", "callers"} & set(body):
        raise ValueError("send permission and/or callers")
    return {"tools": names}


def _everywhere(policy: Mapping[str, Any], name: str) -> bool:
    return (
        policy.get("tool_name_pattern") == name
        and str(policy.get("scope") or "") == "workspace"
        and not policy.get("scope_id")
        and not policy.get("path_pattern")
    )


def _store(app: Any, policies: list[Any]) -> None:
    from clio_agent.gact.runtime.grant_resolver import migrate_priorities  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _flush_permission_policies,
        _validate_permission_policies,
    )

    clean, errors = _validate_permission_policies(policies)
    if errors:
        raise ValueError(f"invalid permission policies: {errors}")
    app.state.permission_policies = migrate_priorities(clean)
    _flush_permission_policies(app)


def _save_rules(app: Any, names: list[str], action: str | None) -> None:
    from clio_agent.gact.runtime.grant_resolver import migrate_priorities  # noqa: PLC0415

    policies = migrate_priorities(list(getattr(app.state, "permission_policies", []) or []))
    policies = [p for p in policies if not any(_everywhere(p, n) for n in names)]
    if action is not None:
        # Above every rule already saved for the tool: the page's choice is the latest one.
        top = max((int(p.get("priority") or 0) for p in policies), default=0)
        for name in names:
            policies.append(
                {
                    "scope": "workspace",
                    "scope_id": "",
                    "kind": "tool",
                    "tool_name_pattern": name,
                    "action": action,
                    "priority": top + 1,
                    "source": "tools_page",
                }
            )
    _store(app, policies)


def remove_rule(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """Remove the person's saved rule(s) for one tool matching scope, id, action and path."""
    name = body.get("tool")
    if not isinstance(name, str) or not name:
        raise ValueError("tool is required")
    keys = ("scope", "scope_id", "action", "path_pattern")
    want = {key: str(body.get(key) or "") for key in keys}
    with POLICY_LOCK:
        policies = list(getattr(app.state, "permission_policies", []) or [])
        kept = [
            p
            for p in policies
            if not (
                isinstance(p, Mapping)
                and p.get("tool_name_pattern") == name
                and all(str(p.get(key) or "") == want[key] for key in keys)
            )
        ]
        if len(kept) == len(policies):
            raise LookupError("No saved rule matches")
        _store(app, kept)
    return {"removed": len(policies) - len(kept)}


def _save_callers(names: list[str], value: str | None) -> None:
    with USER_CONFIG_LOCK:
        path = user_config_path()
        document = read_document(path)
        tools = dict(document.get("tools") or {})
        callers = dict(tools.get("callers") or {})
        for name in names:
            if value is None:
                callers.pop(name, None)
            else:
                callers[name] = value
        tools["callers"] = callers
        document["tools"] = tools
        write_document(path, document)
        conf.reload()
