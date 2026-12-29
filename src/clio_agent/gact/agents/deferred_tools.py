"""Which of an agent's tools are deferred, and the prompt entry that names them.

A deferred tool stays callable (it is in the agent's tools, under ``_clio_unlisted``)
but its schema is left out of the tool list sent each step. The composed prompt
carries one entry per deferred owner (MCP server or plugin): its description, what an
MCP server says about itself (its ``instructions``, bounded), and the names of its
deferred tools, so the agent always knows the tool exists and what it reaches, and
``search_tools`` returns the schemas (:mod:`clio_agent.gact.search_tools`). Listed MCP
servers that send instructions get a short section of their own, and ``search_tools``
matches a server's tools by the words of its instructions as well as their own
(:mod:`clio_agent.gact.tool_catalog`). The module is built each turn, so the prompt
carries the instructions of the server's latest connection.

What is deferred:

- a tool or server whose plugin declares ``defer`` (``native_tool(name, defer=True)``,
  ``tool(defer=True)``, or ``defer`` / ``servers.<name>.defer`` in the plugin's
  ``ai.iowarp.clio`` extension);
- an MCP server whose plugin says nothing, when its schemas exceed the smaller of
  ``tools.defer_share`` of the model's context window and ``tools.defer_tokens``;
- a native or Python tool whose plugin says nothing, when ``tools.defer_builtins`` is
  on (the default). Across 464 evaluation sessions 54 of the 67 listed tools, 77% of
  the listing's characters, were never called (2026-11); a plugin keeps a tool listed
  by declaring ``defer=False``, and ``tools.never_defer`` (the core loop) is always
  listed.

Nothing is deferred when the agent cannot call ``search_tools`` (an allowlist without
it): the tools are listed in full and the trace records ``tools_deferral_unavailable``.
A tool loaded with ``search_tools`` joins the tool list when an applied plugin change
rebuilds the prompt after it was loaded (``metadata["loaded_tools"]``); a compaction
keeps the cached tool list, so it does not list them. An engine that calls only the
tools it is sent (native function calling: codex, LiteLLM) lists every loaded tool from
the step after the search instead (:mod:`clio_agent.gact.search_tools`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from clio_agent import conf
from clio_agent.gact.tool_catalog import CatalogEntry, ToolCatalog
from clio_agent.tools.mcp_server_instructions import instructions_excerpt, instructions_for

__all__ = [
    "FOUND_WITH_SEARCH",
    "LISTED",
    "SEARCH_TOOLS",
    "TOOLS_DEFERRAL_UNAVAILABLE",
    "TOOLS_SERVER_PLACED",
    "Disclosure",
    "apply_disclosure",
    "joined_entry",
    "never_defer",
    "place_server",
    "placement_sentence",
    "plugin_descriptions",
    "plan_disclosure",
    "running_placement",
    "server_deferred",
    "sync_deferred_catalog",
    "with_joined_entry",
]

SEARCH_TOOLS = "search_tools"
#: Typed trace reason: deferral was declared but the agent cannot call search_tools.
TOOLS_DEFERRAL_UNAVAILABLE = "tools_deferral_unavailable"
#: The default ``tools.never_defer``: the core loop, never deferred whatever a plugin
#: declares. An entry ending in ``*`` names a prefix.
_NEVER_DEFER: Sequence[str] = (
    SEARCH_TOOLS,
    "ask_user",
    "load_skill",
    "submit",
    "run_python",
    "run_code",
    "wait_tasks",
    "spawn_agent_task",
    "spawn_agents_parallel",
    "write_todos",
    "plan_enter",
    "plan_update",
    "plan_exit",
    "fs_*",
    "shell_*",
    # The memory injection points at these by name whenever memory is on (the only
    # time they exist); deferred, the model called memory_read blind (X2, path= for name=)
    # and skipped explicit saves when the user asked to remember something.
    "memory_search",
    "memory_read",
    "create_memory",
    # Present only in a workflow editor's call, whose input names them; deferred, every
    # editor spent its first step loading them and one then lost the task (2026-11-19).
    "workflow_add_step",
    "workflow_cancel_step",
)
#: Built-in tool groups named like servers (``fs_read_file``), for ``run_code``'s stubs.
_BUILTIN_SERVERS = frozenset({"fs", "shell", "web", "literature"})


@dataclass(frozen=True)
class Disclosure:
    """An agent's deferred tools, their catalog and the prompt entry naming them."""

    deferred: frozenset[str] = frozenset()
    catalog: ToolCatalog = field(default_factory=lambda: ToolCatalog(owner_text=instructions_for))
    entry: str = ""
    #: Of ``deferred``, the ones no rule defers: only a note keeps them out of the tool list.
    note_only: frozenset[str] = frozenset()
    #: MCP servers deferred whole: a tool they add later is deferred too.
    deferred_servers: frozenset[str] = frozenset()


def never_defer() -> tuple[frozenset[str], tuple[str, ...]]:
    """``(names, prefixes)`` never deferred (``tools.never_defer``; ``x_*`` is a prefix)."""
    entries = conf.resolve(
        "tools.never_defer", env="CLIO_TOOLS_NEVER_DEFER", default=_NEVER_DEFER, cast=conf.as_csv
    )
    names = frozenset(entry for entry in entries if not entry.endswith("*"))
    prefixes = tuple(entry[:-1] for entry in entries if entry.endswith("*") and entry[:-1])
    return names, prefixes


#: The trace reason when ``tools.deferral`` is off and every tool is listed.
TOOLS_DEFERRAL_OFF = "tools_deferral_off"


def deferral_enabled() -> bool:
    """Whether tools may be deferred behind ``search_tools`` (``tools.deferral``, default on;
    off lists every tool, for the deferral ablation)."""
    return conf.resolve(
        "tools.deferral", env="CLIO_TOOLS_DEFERRAL", default=True, cast=conf.as_bool
    )


def defer_builtins() -> bool:
    """Whether native and Python tools that declare nothing are deferred
    (``tools.defer_builtins``, default on)."""
    return conf.resolve(
        "tools.defer_builtins", env="CLIO_TOOLS_DEFER_BUILTINS", default=True, cast=conf.as_bool
    )


def _share() -> float:
    return conf.resolve("tools.defer_share", env="CLIO_TOOLS_DEFER_SHARE", default=0.05, cast=float)


def _cap_tokens() -> int:
    return conf.resolve(
        "tools.defer_tokens", env="CLIO_TOOLS_DEFER_TOKENS", default=4000, cast=conf.as_int
    )


def _threshold(context_tokens: int) -> int:
    """The schema size (tokens) above which an MCP server that declares nothing is deferred."""
    threshold = _cap_tokens()
    if context_tokens > 0:
        threshold = min(threshold, int(context_tokens * _share()))
    return threshold


def server_deferred(
    server: Mapping[str, Any], tools: Mapping[str, Any], names: Iterable[str], threshold: int
) -> bool:
    """The one rule for an MCP server, at prompt build and when it joins a running turn:
    its plugin's ``defer`` declaration, else whether its schemas exceed ``threshold``."""
    declared = server.get("defer")
    if declared is None:
        size = sum(len(json.dumps(_schema(tools[n]), default=str)) for n in names) // 4
        declared = size > threshold
    return bool(declared)


def _schema(tool: Any) -> tuple[str, Mapping[str, Any]]:
    from clio_agent.gact.agents.clio_react import _function_tool  # noqa: PLC0415

    spec = _function_tool(tool)
    return str(spec.description or ""), dict(spec.parameters or {})


def _owner(name: str, servers: Mapping[str, Any], plugin_of: Mapping[str, str]) -> str:
    """The tool's MCP server (the longest matching prefix), else its plugin."""
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    return owning_server(name, servers) or plugin_of.get(name, "")


def _agent_servers(
    resolution: Any, person_servers: Mapping[str, Mapping[str, Any]] | None
) -> dict[str, Mapping[str, Any]]:
    """The agent's MCP servers: its plugins' and the person's own."""
    return {**(person_servers or {}), **(getattr(resolution, "mcp_servers", {}) or {})}


def plan_disclosure(
    resolution: Any,
    tools: Mapping[str, Any],
    *,
    context_tokens: int = 0,
    loaded: frozenset[str] = frozenset(),
    person_servers: Mapping[str, Mapping[str, Any]] | None = None,
    noted: frozenset[str] = frozenset(),
) -> Disclosure:
    """Plan the deferred split for an agent whose final tools are ``tools``.

    ``person_servers`` are the person's own servers the agent took, as plugin-server
    rows (:mod:`clio_agent.gact.agents.person_servers`). ``noted`` are tools a plugin
    change applied as a note brought. No request lists them until the prompt is rebuilt, so
    each is behind ``search_tools`` whatever its size or declaration: a provider with native
    function calling accepts a call to a listed tool only. The note introduces them, so the
    entry of the cached prompt leaves them out.
    """
    if not deferral_enabled():
        from clio_agent.runtime import trace  # noqa: PLC0415

        trace.event("TOOLS", "%s listed=%d", TOOLS_DEFERRAL_OFF, len(tools))
        return Disclosure()
    servers = _agent_servers(resolution, person_servers)
    rows = {row["name"]: row for row in getattr(resolution, "tools", []) or []}
    plugin_of = {name: str(row.get("plugin") or "") for name, row in rows.items()}
    threshold = _threshold(context_tokens)
    by_owner: dict[str, list[str]] = {}
    for name in tools:
        by_owner.setdefault(_owner(name, servers, plugin_of), []).append(name)
    deferred: set[str] = set()
    deferred_servers: set[str] = set()
    for owner, names in by_owner.items():
        server = servers.get(owner)
        if server is not None:
            from clio_agent.tools import mcp_prepare  # noqa: PLC0415

            if mcp_prepare.is_preparing(owner) or server_deferred(server, tools, names, threshold):
                deferred.update(names)
                deferred_servers.add(owner)
            continue
        by_default = defer_builtins()
        for name in names:
            declared = rows.get(name, {}).get("defer")
            if declared is True or (declared is None and by_default):
                deferred.add(name)
    never, never_prefixes = never_defer()
    deferred = {
        name
        for name in deferred - loaded - {SEARCH_TOOLS}  # the loader is never behind itself
        if name not in never and not name.startswith(never_prefixes)
    }
    note_only = {n for n in noted if n in tools and n not in loaded} - deferred - {SEARCH_TOOLS}
    deferred |= note_only
    # Their server's later tools, and those of one that is joining, go the same way.
    deferred_servers |= {
        owner for name in note_only if (owner := _owner(name, servers, plugin_of)) in servers
    }
    if not deferred:
        return Disclosure()
    if SEARCH_TOOLS not in tools:
        from clio_agent.runtime import trace  # noqa: PLC0415

        trace.event("TOOLS", "%s deferred=%d", TOOLS_DEFERRAL_UNAVAILABLE, len(deferred))
        return Disclosure()
    catalog = ToolCatalog(
        (
            CatalogEntry(name, _owner(name, servers, plugin_of), *_schema(tools[name]))
            for name in deferred
        ),
        owner_text=instructions_for,
    )
    return Disclosure(
        frozenset(deferred),
        catalog,
        _entry(catalog, servers, plugin_descriptions(resolution), noted),
        note_only=frozenset(note_only),
        deferred_servers=frozenset(deferred_servers),
    )


def _instructions_lines(owner: str, *, deferred: bool) -> list[str]:
    """The server's own instructions as indented prompt lines, saying when shortened.

    ``search_tools`` returns a deferred server's full instructions with its tools
    (:func:`clio_agent.gact.search_tools.search_result`).
    """
    text, shortened = instructions_excerpt(owner)
    if not text:
        return []
    lines = ["  It says about itself:", *("    " + line for line in text.splitlines())]
    if shortened:
        lines.append(
            "    (Shortened: its full instructions come with its tools from search_tools.)"
            if deferred
            else "    (Shortened.)"
        )
    return lines


def _entry(
    catalog: ToolCatalog,
    servers: Mapping[str, Mapping[str, Any]],
    plugin_text: Mapping[str, str],
    noted: frozenset[str] = frozenset(),
) -> str:
    shown = {
        owner: names
        for owner, entries in catalog.by_owner().items()
        if (names := [entry.name for entry in entries if entry.name not in noted])
    }
    if not shown:
        return ""
    lines = [
        "## Tools you load when needed",
        "",
        "These tools are available but not in your tool list. Load the ones you need with "
        "search_tools, by exact names (`select:name_a,name_b`) or by keywords (a server's "
        "own instructions are searched too); a loaded tool can be called from your next step.",
        "",
    ]
    for owner, names in shown.items():
        lines += _server_lines(owner, names, servers, plugin_text)
    return "\n".join(lines)


def _server_lines(
    owner: str,
    names: Sequence[str],
    servers: Mapping[str, Mapping[str, Any]],
    plugin_text: Mapping[str, str],
) -> list[str]:
    """One deferred server in "Tools you load when needed": its name and description,
    every tool name, then what it says about itself. Also what an offer's result says
    of a deferred server that joined the running turn (:func:`joined_entry`)."""
    server = servers.get(owner) or {}
    # The plugin's description of the server, else its plugin's description; what
    # the server says about itself when it connects (MCP instructions) follows.
    about = str(server.get("description") or "") or plugin_text.get(
        str(server.get("plugin") or owner), ""
    )
    lines = [f"- {owner}: {about}".rstrip(": ") if about else f"- {owner}"]
    lines.append("  " + ", ".join(names))
    return lines + _instructions_lines(owner, deferred=True)


def plugin_descriptions(resolution: Any) -> dict[str, str]:
    """Each plugin's description by id, from a session's resolution (or ``None``)."""
    return {
        str(row.get("id") or ""): str(row.get("description") or "")
        for row in getattr(resolution, "plugins", []) or []
    }


def _listed_entry(
    tools: Mapping[str, Any], servers: Mapping[str, Any], deferred_servers: frozenset[str]
) -> str:
    """What each MCP server whose tools are listed says about itself (its instructions)."""
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    owners = {owning_server(name, servers) for name in tools} - deferred_servers - {""}
    blocks = []
    for owner in sorted(owners):
        if lines := _instructions_lines(owner, deferred=False):
            blocks += [f"- {owner}", *lines]
    if not blocks:
        return ""
    return "\n".join(
        [
            "## What your MCP servers say about themselves",
            "",
            "Each of these servers sent these instructions when it connected; its tools are "
            "in your tool list.",
            "",
            *blocks,
        ]
    )


def apply_disclosure(
    program: Any,
    resolution: Any,
    *,
    context_tokens: int = 0,
    loaded: frozenset[str] = frozenset(),
    person_servers: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """Defer the program's tools per :func:`plan_disclosure`; return the prompt entry.

    The tools' settings apply first (:mod:`.tool_settings`): blocked tools leave the
    program and ``code`` tools join ``_clio_unlisted`` without a deferred entry.
    The deferred names join ``_clio_unlisted`` (callable, left out of the tool list);
    the catalog and the deferred servers ride on the program for ``search_tools`` and
    live refresh. With nothing deferred, ``search_tools`` itself is left out of the
    list: it would find nothing.
    """
    from clio_agent.gact.agents.tool_settings import apply_tool_settings  # noqa: PLC0415
    from clio_agent.gact.code_mode.tool import finalize_run_code  # noqa: PLC0415

    noted = _names(program, "_clio_unlisted")  # added by a note: not in the cached prompt
    code_only = apply_tool_settings(program, resolution)  # blocked tools leave here
    tools: Mapping[str, Any] = getattr(program, "tools", {}) or {}
    agent_servers = _agent_servers(resolution, person_servers)
    servers = frozenset(agent_servers) | _BUILTIN_SERVERS
    finalize_run_code(program, servers, noted=noted)
    from clio_agent.plugins.kernel_bindings import attach  # noqa: PLC0415

    attach(program, resolution)  # after tool settings: a binding needs its tools script-callable
    # Code-only tools are kernel stubs: never listed, never in the deferred catalog.
    offered = {name: tool for name, tool in tools.items() if name not in code_only}
    disclosure = plan_disclosure(
        resolution,
        offered,
        context_tokens=context_tokens,
        loaded=loaded,
        person_servers=person_servers,
        noted=noted,
    )
    hidden = disclosure.deferred | noted
    listed_entry = _listed_entry(
        {name: tool for name, tool in offered.items() if name not in hidden},
        agent_servers,
        disclosure.deferred_servers,
    )
    unlisted = frozenset(getattr(program, "_clio_unlisted", frozenset())) | code_only
    if not disclosure.deferred and SEARCH_TOOLS in tools:
        unlisted |= {SEARCH_TOOLS}
    object.__setattr__(program, "_clio_unlisted", unlisted | disclosure.deferred)
    object.__setattr__(program, "_clio_deferred_catalog", disclosure.catalog)
    object.__setattr__(program, "_clio_note_only", disclosure.note_only)
    object.__setattr__(program, "_clio_deferred_servers", disclosure.deferred_servers)
    # What a live refresh compares against: a tool here already has its place (listed,
    # deferred or a stub), and the tools this session loaded stay listed (A1).
    object.__setattr__(program, "_clio_disclosed_tools", frozenset(tools))
    object.__setattr__(program, "_clio_loaded_listed", frozenset(loaded))
    object.__setattr__(program, "_clio_owner_servers", servers)
    # What a server that joins the running turn is placed by (:func:`place_server`).
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    object.__setattr__(program, "_clio_defer_threshold", _threshold(context_tokens))
    object.__setattr__(program, "_clio_server_rows", dict(agent_servers))
    object.__setattr__(program, "_clio_plugin_text", plugin_descriptions(resolution))
    owners = {owning_server(name, agent_servers) for name in offered} - {""}
    object.__setattr__(
        program, "_clio_listed_servers", frozenset(owners - disclosure.deferred_servers)
    )
    from clio_agent.gact.mcp_app_tools import attach_app_tools  # noqa: PLC0415

    attach_app_tools(program)  # the session's view tools: deferred, owned by their server
    return "\n\n".join(part for part in (disclosure.entry, listed_entry) if part)


def _names(program: Any, attr: str) -> frozenset[str]:
    return frozenset(getattr(program, attr, ()) or ())


def _defer_names(program: Any, owner: str, names: Iterable[str]) -> list[str]:
    """Put ``names``, tools of the deferred server ``owner`` the program has, behind
    ``search_tools``; returns those placed. A code-only tool, a tool ``tools.never_defer``
    names, or one this session loaded before stays where it is."""
    from clio_agent.gact.mcp_app_tools import APP_TOOL_PREFIX  # noqa: PLC0415

    catalog: ToolCatalog | None = getattr(program, "_clio_deferred_catalog", None)
    tools: Mapping[str, Any] = getattr(program, "tools", {}) or {}
    if catalog is None:
        return []
    keep = _names(program, "_clio_code_only") | _names(program, "_clio_loaded_listed")
    never, never_prefixes = never_defer()
    placed: list[str] = []
    for name in names:
        if name in catalog or name in keep or name in never or name not in tools:
            continue
        if name.startswith(never_prefixes) or name.startswith(APP_TOOL_PREFIX):
            continue
        catalog.add(CatalogEntry(name, owner, *_schema(tools[name])))
        placed.append(name)
    if placed:
        object.__setattr__(
            program, "_clio_unlisted", _names(program, "_clio_unlisted") | frozenset(placed)
        )
    return placed


#: Where a server's tools are in a running turn (:func:`place_server`).
LISTED = "listed"
FOUND_WITH_SEARCH = "search_tools"
#: Traced when an MCP server new to a running turn is placed.
TOOLS_SERVER_PLACED = "tools_joined_server_placed"


def _decide(
    program: Any, server: str, tools: Mapping[str, Any], row: Mapping[str, Any] | None
) -> str:
    """Record where ``server``'s tools go in the running program; see :func:`place_server`."""
    from clio_agent.runtime import trace  # noqa: PLC0415

    if server in _names(program, "_clio_deferred_servers"):
        return FOUND_WITH_SEARCH
    if server in _names(program, "_clio_listed_servers"):
        return LISTED
    rows = dict(getattr(program, "_clio_server_rows", None) or {})
    rows.setdefault(server, dict(row or {}))
    object.__setattr__(program, "_clio_server_rows", rows)
    owners = _names(program, "_clio_owner_servers") | {server}
    object.__setattr__(program, "_clio_owner_servers", owners)
    if not tools:  # placed when its tools arrive (sync_deferred_catalog)
        return LISTED
    recorded = getattr(program, "_clio_defer_threshold", None)
    threshold = int(recorded) if recorded is not None else _threshold(0)
    reason = "rule"
    declared_defer = rows[server].get("defer")
    deferred = (
        True if declared_defer is None else server_deferred(rows[server], tools, tools, threshold)
    )
    if deferred and not deferral_enabled():
        deferred, reason = False, TOOLS_DEFERRAL_OFF
    if deferred and SEARCH_TOOLS not in (getattr(program, "tools", {}) or {}):
        deferred, reason = False, TOOLS_DEFERRAL_UNAVAILABLE
    placement = FOUND_WITH_SEARCH if deferred else LISTED
    trace.event(
        "TOOLS",
        "%s server=%s placement=%s tools=%d threshold=%d declared=%s reason=%s",
        TOOLS_SERVER_PLACED,
        server,
        placement,
        len(tools),
        threshold,
        rows[server].get("defer"),
        reason,
    )
    if not deferred:
        object.__setattr__(
            program, "_clio_listed_servers", _names(program, "_clio_listed_servers") | {server}
        )
        return LISTED
    object.__setattr__(
        program, "_clio_deferred_servers", _names(program, "_clio_deferred_servers") | {server}
    )
    if getattr(program, "_clio_deferred_catalog", None) is None:
        object.__setattr__(
            program, "_clio_deferred_catalog", ToolCatalog(owner_text=instructions_for)
        )
    # Its tools are behind search_tools now, so the loader is listed even when nothing
    # was deferred before.
    object.__setattr__(
        program, "_clio_unlisted", _names(program, "_clio_unlisted") - {SEARCH_TOOLS}
    )
    return FOUND_WITH_SEARCH


def place_server(
    program: Any,
    server: str,
    tools: Mapping[str, Any],
    row: Mapping[str, Any] | None = None,
    plugin_text: Mapping[str, str] | None = None,
) -> str:
    """Where the tools of an MCP server that joins the running turn go: :data:`LISTED`, or
    :data:`FOUND_WITH_SEARCH` (deferred: callable once ``search_tools`` loads them).

    The decision :func:`plan_disclosure` makes at prompt build (:func:`server_deferred`:
    the server's ``defer`` declaration, ``row`` when the build had none, else its
    schemas in ``tools`` against the build's threshold), made once per server and
    recorded beside the build's own: a server the build placed keeps its place. Its
    tools the program has are placed now; the rest when the turn's live refresh brings
    them (:func:`sync_deferred_catalog`). ``plugin_text`` (plugin id: description)
    describes a server whose row has no description (:func:`joined_entry`).
    """
    if plugin_text:
        known = dict(getattr(program, "_clio_plugin_text", None) or {})
        object.__setattr__(program, "_clio_plugin_text", {**plugin_text, **known})
    placement = _decide(program, server, tools, row)
    if placement == FOUND_WITH_SEARCH:
        _defer_names(program, server, tools)
    return placement


def joined_entry(names: Iterable[str]) -> str:
    """What "Tools you load when needed" says (:func:`_server_lines`) of the deferred
    servers whose tools ``names`` joined the running turn; ``""`` when none is deferred.

    For the offer's result only: the system prompt is not rebuilt for a join, so this
    text is how the model learns each server, its description, every tool name and
    what the server says about itself.
    """
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    program = getattr(active_loop(), "agent", None)
    deferred = _names(program, "_clio_deferred_servers")
    # By server, not by the catalog: a join's tools reach the catalog with the turn's
    # live refresh, which may come after the offer's result is written.
    by_owner: dict[str, list[str]] = {}
    for name in sorted(frozenset(names)):
        if owner := owning_server(name, deferred):
            by_owner.setdefault(owner, []).append(name)
    rows: Mapping[str, Mapping[str, Any]] = getattr(program, "_clio_server_rows", None) or {}
    text: Mapping[str, str] = getattr(program, "_clio_plugin_text", None) or {}
    lines: list[str] = []
    for owner in sorted(by_owner):
        lines += _server_lines(owner, by_owner[owner], rows, text)
    return "\n".join(lines)


def running_placement(server: str) -> str:
    """Where the running turn has ``server``'s tools (:func:`place_server`)."""
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415

    program = getattr(active_loop(), "agent", None)
    deferred = server in _names(program, "_clio_deferred_servers")
    return FOUND_WITH_SEARCH if deferred else LISTED


def sync_deferred_catalog(program: Any) -> list[str]:
    """After a live refresh: a deferred server's new tools join the catalog, unlisted.

    Returns the names added, which the plugin-change note names to the model (TD11).

    Only a tool new since the last disclosure or sync is placed: one the agent already
    had keeps its place, so a tool loaded with ``search_tools`` (listed once the prompt
    was rebuilt) is not deferred again when its server refreshes. A new tool that
    ``tools.never_defer`` names, or that this session loaded before, stays listed. An
    MCP server whose first tools arrive now (one that joined the running turn) is
    placed first, by the build's rule (:func:`place_server`).

    A tool a deferred server removed leaves the catalog; the prompt entry keeps naming
    the server's tools as they were until the prompt is rebuilt, and a search says
    which remain.
    """
    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import APP_TOOL_PREFIX, place_app_tools  # noqa: PLC0415

    app_added = place_app_tools(program)  # a view's tools follow its list (MA12)
    tools: Mapping[str, Any] = getattr(program, "tools", {}) or {}
    known: frozenset[str] | None = getattr(program, "_clio_disclosed_tools", None)
    rows: Mapping[str, Any] = getattr(program, "_clio_server_rows", None) or {}
    servers = (
        _names(program, "_clio_owner_servers")
        | _names(program, "_clio_deferred_servers")
        | frozenset(rows)
    )
    by_owner: dict[str, list[str]] = {}
    for name in tools:
        if (known is not None and name in known) or name.startswith(APP_TOOL_PREFIX):
            continue
        if owner := owning_server(name, servers):
            by_owner.setdefault(owner, []).append(name)
    added: list[str] = []
    for owner, names in by_owner.items():
        if owner in rows:
            _decide(program, owner, {name: tools[name] for name in names}, None)
        if owner in _names(program, "_clio_deferred_servers"):
            added += _defer_names(program, owner, names)
    catalog: ToolCatalog | None = getattr(program, "_clio_deferred_catalog", None)
    if catalog is not None:
        for name in [n for n in catalog.names() if n not in tools]:
            catalog.remove(name)
    if known is not None:
        object.__setattr__(program, "_clio_disclosed_tools", frozenset(tools))
    return [*app_added, *added]


def placement_sentence(tools: Sequence[str], deferred: Iterable[str] = ()) -> str:
    """Where joined ``tools`` are, for an offer's result: listed, or (those in
    ``deferred``) found with search_tools; :func:`with_joined_entry` then names the
    deferred ones' servers."""
    deferred = frozenset(deferred)
    listed = [name for name in tools if name not in deferred]
    found = [name for name in tools if name in deferred]
    parts = []
    if listed:
        parts.append(f"its {len(listed)} tools are in your tool list from your next step")
    if found:
        parts.append(
            f"its {len(found)} tools are not in your tool list: load the ones you need with "
            "search_tools from your next step, by exact names (`select:name_a,name_b`) or "
            "keywords, then call them"
        )
    return "; ".join(parts)


def with_joined_entry(message: str, deferred: Iterable[str]) -> str:
    """``message`` (an offer's result), then :func:`joined_entry` for the ``deferred``
    tools that joined the running turn, after a blank line; unchanged when none did."""
    entry = joined_entry(deferred)
    return f"{message}\n\n{entry}" if entry else message
