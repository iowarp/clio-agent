"""Each of an agent's tools' I/O (``callers``) and default permission (owner module).

The vocabulary and the configured values live in :mod:`clio_agent.tools.tool_settings`;
this module reads the declarations of the agent's resolved plugins and applies the
result to a built agent program, once its tools are final
(:func:`clio_agent.gact.agents.deferred_tools.apply_disclosure`).

Where a value comes from, highest first:

- ``callers``: the session's own ``tools.callers``
  (:mod:`clio_agent.gact.session_settings`); the configuration's; the plugin's
  declaration (a ``tool``/``native_tool`` row, else ``servers.<name>.tools.<tool>``, else
  ``servers.<name>``); the built-in's own declaration where it is constructed; ``both``.
- default permission: a ``deny`` in the configuration's ``tools.permissions``; the
  session's own ``tools.permissions``; the configuration's; the plugin's declaration, the
  same way; else none, and the tool's annotations and the approval mode decide (the
  gate's layers, :mod:`clio_agent.gact.runtime.tool_permission_layers`).

Applying the settings to a program:

- a tool whose default permission is ``deny``, or that a person's rule names exactly
  and denies, is **blocked**: removed from the program (so from the tool list, the
  deferred catalog and the ``run_code`` stubs), with the typed reason
  ``tool_permission_deny`` in the trace; a call to it by name is refused with that
  reason. Rules with a wildcard deny at the gate instead, call by call.
- a ``code`` tool leaves the tool list and the deferred catalog; it is a kernel stub
  and a line in the ``run_code`` index, and a direct call is refused. Without
  ``run_code`` it falls back to ``direct`` with the typed reason
  ``tool_callers_code_unavailable``; so it does, per session, while ``run_code`` cannot
  run there (plan mode on a host without an enforced write fence,
  ``code_plan_mode_unconfined``): it is listed and may be called directly
  (:func:`unlisted_tools`, :func:`call_refusal`).
- a ``direct`` tool has no stub; a script calling it gets the typed refusal.
- a session that says who may call every tool (``*``) also leaves ``submit`` out of the
  tool list when the agent's answer is plain text: a reply without a call is the answer.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.gact import session_settings
from clio_agent.hooks.turn_start import left_out
from clio_agent.tools.tool_settings import (
    CALLERS_ATTR,
    CALLERS_BOTH,
    CALLERS_CODE,
    CALLERS_DIRECT,
    RUN_CODE_TOOL,
    configured_callers,
    configured_permissions,
)

__all__ = [
    "TOOL_CALLERS_CODE_UNAVAILABLE",
    "TOOL_LEFT_OUT",
    "TOOL_PERMISSION_DENY",
    "TOOL_SETTING_UNMATCHED",
    "Declared",
    "apply_tool_settings",
    "call_refusal",
    "declared_callers",
    "declared_permission",
    "plugin_declaration",
    "reapply_tool_settings",
    "unlisted_tools",
]

logger = logging.getLogger(__name__)

#: Typed reason: ``code`` tools are offered directly because the agent has no ``run_code``.
TOOL_CALLERS_CODE_UNAVAILABLE = "tool_callers_code_unavailable"
#: Typed reason: a tool is blocked by its default permission or a person's rule.
TOOL_PERMISSION_DENY = "tool_permission_deny"
#: Typed reason: a ``turn_start`` hook left the tool out of the turn.
TOOL_LEFT_OUT = "tool_left_out"
#: Typed reason: the session's settings name a tool this agent does not have, so that
#: entry changed nothing here.
TOOL_SETTING_UNMATCHED = "tool_setting_unmatched"


@dataclass(frozen=True)
class Declared:
    """One setting's value and where it came from (``session``, ``configuration``, ``plugin``,
    ``built-in``, ``annotations`` or ``default``)."""

    value: str
    source: str


def _server_for(name: str, servers: Mapping[str, Any]) -> tuple[str, str]:
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    server = owning_server(name, servers)
    return (server, name[len(server) + 1 :]) if server else ("", "")


def plugin_declaration(resolution: Any, name: str, setting: str) -> str | None:
    """The plugin's declared ``callers`` or ``permission`` for ``name``, if any."""
    for row in getattr(resolution, "tools", []) or []:
        if row.get("name") == name:
            return row.get(setting)
    servers: Mapping[str, Mapping[str, Any]] = getattr(resolution, "mcp_servers", {}) or {}
    server, bare = _server_for(name, servers)
    if not server:
        return None
    row = servers[server] or {}
    entry = (row.get("tools") or {}).get(bare) or {}
    return entry.get(setting) or row.get(setting)


def declared_callers(name: str, tool: Any, resolution: Any) -> Declared:
    """Who may call ``name`` in the session in context, and from which layer."""
    if chosen := session_settings.tool_entry("tools.callers", name):
        return Declared(chosen, "session")
    configured = configured_callers().get(name)
    if configured:
        return Declared(configured, "configuration")
    declared = plugin_declaration(resolution, name, "callers")
    if declared:
        return Declared(declared, "plugin")
    own = getattr(getattr(tool, "func", None), CALLERS_ATTR, None)
    if own:
        return Declared(own, "built-in")
    return Declared(CALLERS_BOTH, "default")


def declared_permission(
    name: str, resolution: Any, *, session_id: str = "", app: Any = None
) -> Declared:
    """``name``'s default permission (``""`` when none is declared), and its layer.

    ``session_id`` (default: the session in context) is whose own settings apply. They
    never lift a ``deny`` of the configuration.
    """
    configured = configured_permissions().get(name)
    if configured != "deny" and (
        own := session_settings.tool_entry(
            "tools.permissions", name, session_id=session_id, app=app
        )
    ):
        return Declared(own, "session")
    if configured:
        return Declared(configured, "configuration")
    declared = plugin_declaration(resolution, name, "permission")
    if declared:
        return Declared(declared, "plugin")
    return Declared("", "annotations")


def _person_denies(name: str) -> bool:
    """Whether a person's rule in this session's scope denies exactly ``name``."""
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.runtime.conversation_rules import rules_for  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import resolve  # noqa: PLC0415

    app, session_id = _ctx.active_app(), _ctx.active_session_id() or ""
    if app is None:
        return False
    policies = [
        row
        for row in rules_for(app, session_id)
        if isinstance(row, Mapping)
        and row.get("tool_name_pattern") == name
        and not row.get("path_pattern")
    ]
    if not policies:
        return False
    session = app.state.sessions.get(session_id) if session_id else None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    action = resolve(
        "tool", name, policies=policies, session_id=session_id, workspace_id=workspace_id
    )
    return action == "deny"


def apply_tool_settings(program: Any, resolution: Any) -> frozenset[str]:
    """Apply the agent's tool settings to ``program``; returns its ``code`` tools.

    Sets ``_clio_blocked`` (name to typed reason), ``_clio_code_only`` and
    ``_clio_direct_only`` on the program and removes blocked tools from its tools.
    """
    from clio_agent.runtime import trace  # noqa: PLC0415

    tools: dict[str, Any] = getattr(program, "tools", {}) or {}
    _remember_facts(tools)  # before blocking: the tools page still shows a blocked tool's flags
    blocked: dict[str, str] = dict(getattr(program, "_clio_blocked", {}) or {})
    _trace_unmatched({*tools, *blocked})
    for name in list(tools):
        if declared_permission(name, resolution).value == "deny" or _person_denies(name):
            blocked[name] = TOOL_PERMISSION_DENY
            tools.pop(name, None)
    if blocked:
        trace.event("TOOLS", "%s tools=%s", TOOL_PERMISSION_DENY, ",".join(sorted(blocked)))
    callers = {name: declared_callers(name, tool, resolution).value for name, tool in tools.items()}
    code_only = frozenset(n for n, c in callers.items() if c == CALLERS_CODE)
    direct_only = frozenset(n for n, c in callers.items() if c == CALLERS_DIRECT)
    if code_only and RUN_CODE_TOOL not in tools:
        trace.event(
            "TOOLS", "%s tools=%s", TOOL_CALLERS_CODE_UNAVAILABLE, ",".join(sorted(code_only))
        )
        logger.info("%s tools=%s", TOOL_CALLERS_CODE_UNAVAILABLE, sorted(code_only))
        object.__setattr__(program, "_clio_callers_fallback", TOOL_CALLERS_CODE_UNAVAILABLE)
        code_only = frozenset()
    object.__setattr__(program, "_clio_blocked", blocked)
    object.__setattr__(program, "_clio_code_only", code_only)
    object.__setattr__(program, "_clio_direct_only", direct_only)
    object.__setattr__(program, "_clio_tool_resolution", resolution)
    if session_settings.covers_every_tool() and _answers_in_text(program):
        unlisted = frozenset(getattr(program, "_clio_unlisted", frozenset()) or frozenset())
        object.__setattr__(program, "_clio_unlisted", unlisted | {"submit"})
    return code_only


def _answers_in_text(program: Any) -> bool:
    """Whether the agent's answer is plain text, so ending a turn needs no ``submit``."""
    fields = getattr(getattr(program, "signature", None), "output_fields", None)
    return fields is not None and set(fields) == {"answer"}


def _trace_unmatched(known: set[str]) -> None:
    """Record the session's entries for tools the agent lacks: a misspelled name in a
    ``deny`` protects nothing, and only the server's trace can show it."""
    from clio_agent.runtime import trace  # noqa: PLC0415

    for key in ("tools.permissions", "tools.callers"):
        entries = session_settings.session_value(key) or {}
        named = {name for name, entry in entries.items() if entry is not None}
        if missing := sorted(named - known - {session_settings.EVERY_OTHER_TOOL}):
            trace.event("TOOLS", "%s key=%s tools=%s", TOOL_SETTING_UNMATCHED, key, missing)


def call_refusal(program: Any, name: str) -> str:
    """Why the model may not call ``name`` directly (``""`` when it may)."""
    if name in left_out(program):
        return (
            f"{name} is not available in this turn ({TOOL_LEFT_OUT}): a behavior of this "
            "conversation left it out."
        )
    if name in (getattr(program, "_clio_blocked", {}) or {}):
        return (
            f"{name} is blocked by a permission setting ({TOOL_PERMISSION_DENY}); "
            "it cannot be called."
        )
    code_only: frozenset[str] = getattr(program, "_clio_code_only", frozenset()) or frozenset()
    if name in code_only and not _code_unavailable(program):
        return (
            f"{name} can only be called from a run_code script "
            f"(await tools.<group>.<tool>(...)); see the run_code tool's index."
        )
    return ""


def _code_unavailable(program: Any) -> str:
    """Why the active session cannot run scripts now (``""`` when it can, or when the
    program has no ``code`` tools)."""
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.code_mode.tool import run_code_unavailable  # noqa: PLC0415

    if not getattr(program, "_clio_code_only", None):
        return ""
    app, session_id = _ctx.active_app(), _ctx.active_session_id() or ""
    return run_code_unavailable(app, session_id) if app is not None and session_id else ""


def unlisted_tools(program: Any) -> frozenset[str]:
    """The program's tools left out of this step's tool list (``_clio_unlisted``), less
    its ``code`` tools while the session cannot run scripts, which are then offered
    directly (traced ``tool_callers_code_unavailable`` with the reason)."""
    from clio_agent.runtime import trace  # noqa: PLC0415

    unlisted = frozenset(getattr(program, "_clio_unlisted", frozenset()) or frozenset())
    reason = _code_unavailable(program)
    if not reason:
        return unlisted
    code_only = frozenset(getattr(program, "_clio_code_only", frozenset()))
    trace.event(
        "TOOLS",
        "%s reason=%s tools=%s",
        TOOL_CALLERS_CODE_UNAVAILABLE,
        reason,
        ",".join(sorted(code_only)),
    )
    return unlisted - code_only


def reapply_tool_settings(program: Any) -> None:
    """After a live tool refresh: settle the settings of tools a server added."""
    resolution = getattr(program, "_clio_tool_resolution", None)
    if resolution is None:
        return
    code_only = apply_tool_settings(program, resolution)
    unlisted = frozenset(getattr(program, "_clio_unlisted", frozenset()))
    object.__setattr__(program, "_clio_unlisted", unlisted | code_only)


def _remember_facts(tools: Mapping[str, Any]) -> None:
    """What the tools page needs about CLIO's built-ins and plugins' Python tools, from
    the tools as built: read-only, whether it asks the gate itself, its own ``callers``."""
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        BOOKKEEPING_ATTR,
        READ_ONLY_ATTR,
        callable_title,
    )
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415
    from clio_agent.tools.tool_settings import SELF_GATED_ATTR  # noqa: PLC0415

    app = _ctx.active_app()
    if app is None:
        return
    facts = per_app_dict("tool_facts", app=app)
    for name, tool in tools.items():
        func = getattr(tool, "func", None)
        if func is None or not hasattr(func, READ_ONLY_ATTR):
            continue  # MCP and gateway tools: their annotations are read where they live
        facts[name] = {
            "title": callable_title(tool),
            "read_only": bool(getattr(func, READ_ONLY_ATTR, False)),
            "bookkeeping": bool(getattr(func, BOOKKEEPING_ATTR, False)),
            "self_gated": bool(getattr(func, SELF_GATED_ATTR, False)),
            "callers": str(getattr(func, CALLERS_ATTR, "") or ""),
            "description": str(getattr(tool, "desc", "") or ""),
        }
