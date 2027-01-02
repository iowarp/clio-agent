"""Stage 2 resolution: one agent, for one user, at session start.

Given an agent's frozen spec and the installed plugin records:

1. expand packs to the full plugin set;
2. apply the user's delta (additions, then removals);
3. pull in hard requirements; cascade a required plugin's removal to every plugin needing it;
4. check trust, validity, version ranges, collisions and the model
   requirement union;
5. order hooks child to parent, then by ``before``/``after``; a cycle fails;
6. compose the main prompt;
7. return a :class:`Resolution` the session pins.

Every failure is a typed :class:`~clio_agent.plugins.records.Diagnostic`; a
resolution with errors raises :class:`ResolutionError` naming each one.
"""

from __future__ import annotations

import heapq
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from clio.agent import CORE_PLUGIN, AgentSpec
from clio.versions import PluginRef, VersionRangeError
from clio_agent.flows import REACT
from clio_agent.plugins import not_read, peer_names
from clio_agent.plugins.compose import ComposedPrompt, compose
from clio_agent.plugins.kernel_bindings import resolution_rows as kernel_binding_rows
from clio_agent.plugins.model_union import model_union
from clio_agent.plugins.modes import mode_layer, mode_provenance_label
from clio_agent.plugins.records import (
    PRODUCT_MARKETPLACES,
    SCRIPT_MARKETPLACE,
    Diagnostic,
    FragmentRecord,
    PluginRecord,
    SubagentRecord,
    stored_peers,
)
from clio_agent.plugins.replacing import with_replacements
from clio_agent.plugins.resolution_digest import resolution_digest
from clio_agent.plugins.server_rows import server_row
from clio_agent.plugins.server_variables import setting_texts


class ResolutionError(ValueError):
    """Resolution failed; ``diagnostics`` names every error with its plugin."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        self.diagnostics = [row for row in diagnostics if row.severity == "error"]
        super().__init__("; ".join(str(row) for row in self.diagnostics) or "resolution failed")


@dataclass(frozen=True)
class Delta:
    """Plugins a user adds or removes relative to the parent agent."""

    add: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()

    def then(self, other: "Delta") -> "Delta":
        """This delta followed by ``other`` (a later removal wins over an earlier add)."""

        add = [ref for ref in self.add if PluginRef.parse(ref).id not in _ids(other.remove)]
        add += [ref for ref in other.add if PluginRef.parse(ref).id not in _ids(add)]
        remove = [ref for ref in self.remove if PluginRef.parse(ref).id not in _ids(other.add)]
        remove += [ref for ref in other.remove if ref not in remove]
        return Delta(tuple(add), tuple(remove))

    def to_dict(self) -> dict[str, list[str]]:
        return {"add": list(self.add), "remove": list(self.remove)}


NO_DELTA = Delta()


def _ids(refs: Iterable[str]) -> set[str]:
    return {PluginRef.parse(ref).id for ref in refs}


@dataclass
class Catalog:
    """What resolution reads: installed records, trust and the native tool set."""

    records: list[PluginRecord]
    trusted: Callable[[PluginRecord], bool]
    native_tools: frozenset[str]
    default_marketplace: str = ""
    generators: Mapping[str, Callable[["Resolution"], str]] = field(default_factory=dict)
    #: A plugin the agent's script brought, by its id. It is not in ``records``: only a
    #: ``script/<id>`` reference reaches it.
    script_plugin: Callable[[str], PluginRecord | None] = lambda _plugin_id: None
    #: The ids of the plugin classes that script lists. Each stands in for the installed plugin
    #: of its id, wherever that is named.
    stand_ins: frozenset[str] = frozenset()
    #: The installed plugins that are set aside, by marketplace and id, and why: an agent goes
    #: without them (:mod:`clio_agent.plugins.not_read`).
    not_read: Mapping[tuple[str, str], Diagnostic] = field(default_factory=dict)

    def candidates(self, plugin_id: str) -> list[PluginRecord]:
        return [record for record in self.records if record.id == plugin_id]


@dataclass
class Entry:
    record: PluginRecord
    source: str  # core | agent | mode | pack | user | required
    via: str
    depth: int
    order: int


@dataclass
class Resolution:
    """The pinned result of stage 2. Plain data via :meth:`to_dict`."""

    agent: dict[str, Any]
    plugins: list[dict[str, Any]]
    removed: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    mcp_servers: dict[str, dict[str, Any]]
    skills: list[dict[str, Any]]
    hooks: list[dict[str, Any]]
    subagents: list[dict[str, Any]]
    flows: list[dict[str, Any]]
    catalogs: list[dict[str, Any]]
    commands: list[dict[str, Any]]
    prompt: dict[str, Any]
    model: dict[str, Any]
    workflow_state: dict[str, Any] | None
    delta: dict[str, list[str]]
    diagnostics: list[dict[str, Any]]
    digest: str = ""
    kernel_bindings: list[dict[str, Any]] = field(default_factory=list)

    def body(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "plugins": self.plugins,
            "removed": self.removed,
            "tools": self.tools,
            "mcp_servers": self.mcp_servers,
            "skills": self.skills,
            "hooks": self.hooks,
            "subagents": self.subagents,
            "flows": self.flows,
            "catalogs": self.catalogs,
            "commands": self.commands,
            "prompt": self.prompt,
            "model": self.model,
            "workflow_state": self.workflow_state,
            "delta": self.delta,
            "diagnostics": self.diagnostics,
            "kernel_bindings": self.kernel_bindings,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.body(), "digest": self.digest}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Resolution":
        """Read a pinned resolution, one of a ``bare`` agent as what it means now, and one
        whose plugins brought a single peer each with that peer in a list."""

        if (data.get("agent") or {}).get("bare"):
            data = _pinned_bare(data)
        if any("peer" in row for row in data.get("plugins") or ()):
            rows = [
                {**{key: row[key] for key in row if key != "peer"}, "peers": stored_peers(row)}
                if "peer" in row
                else row
                for row in data["plugins"]
            ]
            data = {**data, "plugins": rows}
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})

    @property
    def plugin_ids(self) -> list[str]:
        return [row["id"] for row in self.plugins]

    @property
    def runtimes(self) -> list[str]:
        """The programs its plugins' tools run on, as the plugins state them."""

        return list(dict.fromkeys(name for row in self.plugins for name in row.get("runtimes", ())))

    @property
    def tool_names(self) -> list[str]:
        return [row["name"] for row in self.tools]

    @property
    def prompt_text(self) -> str:
        return str(self.prompt.get("text") or "")


def _pinned_bare(data: Mapping[str, Any]) -> dict[str, Any]:
    """A resolution pinned for a ``bare`` agent (CLIO 0.9.7), as one with no plugins.

    Such an agent resolved to ``core`` and was stripped when it ran. Its conversations
    keep the digest they pinned, and their model keeps seeing only the conversation.
    """

    agent = {key: value for key, value in data["agent"].items() if key != "bare"}
    nothing: dict[str, Any] = {
        key: type(value)()
        for key, value in data.items()
        if isinstance(value, (list, dict)) and key not in ("agent", "model", "delta", "diagnostics")
    }
    return {**data, **nothing, "agent": {**agent, "role": ""}, "workflow_state": None}


class _Builder:
    def __init__(self, catalog: Catalog, home_marketplace: str) -> None:
        self.catalog = catalog
        self.home = home_marketplace
        self.entries: dict[str, Entry] = {}
        self.diagnostics: list[Diagnostic] = []
        self.counter = 0
        #: The ``removed`` rows of the plugins it goes without because they are set aside.
        self.set_aside: dict[str, dict[str, str]] = {}

    def error(self, code: str, message: str, plugin: str = "") -> None:
        self.diagnostics.append(Diagnostic("error", code, message, plugin))

    def leave(self, ref: PluginRef) -> bool:
        """Go without ``ref`` when it is installed and set aside, saying why."""

        for (market, plugin), why in self.catalog.not_read.items():
            if plugin == ref.id and ref.marketplace in ("", market):
                row = not_read.removed_row((market, plugin), why)
                self.set_aside[plugin] = row
                self.diagnostics.append(
                    Diagnostic("warning", row["reason"], row["message"], plugin)
                )
                return True
        return False

    def pick(self, ref: PluginRef, wanted_by: str) -> PluginRecord | None:
        if ref.marketplace == SCRIPT_MARKETPLACE:
            brought = self.catalog.script_plugin(ref.id)
            found = [brought] if brought is not None else []
        else:
            found = self.catalog.candidates(ref.id)
        candidates = [
            r
            for r in found
            if r.kind in ("plugin", "pack")
            and (not ref.marketplace or r.marketplace == ref.marketplace)
        ]
        candidates = [r for r in candidates if (r.marketplace, r.id) not in self.catalog.not_read]
        if not candidates and self.leave(ref):
            return None
        if not candidates:
            self.error(
                "plugin_not_installed",
                f"{str(ref)!r} is not installed (needed by {wanted_by})",
                ref.id,
            )
            return None
        matching: list[PluginRecord] = []
        for record in candidates:
            try:
                if ref.accepts(record.version):
                    matching.append(record)
            except VersionRangeError:
                continue
        if not matching:
            versions = ", ".join(sorted({r.version for r in candidates}))
            self.error(
                "plugin_version_mismatch",
                f"{wanted_by} needs {ref}, but installed versions are {versions}",
                ref.id,
            )
            return None
        if len(matching) == 1:
            return matching[0]
        for preferred in (self.home, "clio-builtin", self.catalog.default_marketplace):
            chosen = [r for r in matching if r.marketplace == preferred]
            if len(chosen) == 1:
                return chosen[0]
        markets = ", ".join(sorted(r.marketplace for r in matching))
        self.error(
            "plugin_ambiguous",
            f"{ref.id!r} is provided by more than one marketplace ({markets}); "
            f"name one as <marketplace>/{ref.id}",
            ref.id,
        )
        return None

    def add(self, ref: PluginRef, source: str, via: str, depth: int, *, wanted_by: str) -> None:
        if ref.id in self.catalog.stand_ins:
            ref = PluginRef(ref.id, marketplace=SCRIPT_MARKETPLACE)
        if ref.id in self.entries:
            existing = self.entries[ref.id]
            markets = {ref.marketplace, existing.record.marketplace}
            if SCRIPT_MARKETPLACE in markets and len(markets) > 1:
                self.error(
                    "script_plugin_name_taken",
                    f"what the script brings itself is a plugin named {ref.id!r}, after its "
                    f"agent, and the agent also needs another plugin of that name (needed by "
                    f"{wanted_by}); give the agent another id",
                    ref.id,
                )
            elif ref.marketplace and ref.marketplace != existing.record.marketplace:
                held = f"{existing.record.marketplace}/{ref.id}"
                self.error(
                    "plugin_name_taken",
                    f"an agent has one plugin of a name, and this one gets two: {held!r}, which it "
                    f"carries, and {str(ref)!r}, added by {wanted_by}. Keep one of them",
                    ref.id,
                )
            elif not ref.accepts(existing.record.version):
                self.error(
                    "plugin_version_mismatch",
                    f"{wanted_by} needs {ref}, but {existing.record.version} is resolved",
                    ref.id,
                )
            return
        record = self.pick(ref, wanted_by)
        if record is None:
            return
        self.counter += 1
        if ref.id == CORE_PLUGIN:
            source, via = "core", "core"
        self.entries[ref.id] = Entry(record, source, via, depth, self.counter)
        if record.kind == "pack":
            for member in record.members:
                self.add(
                    PluginRef.parse(member), "pack", record.id, depth, wanted_by=f"pack {record.id}"
                )


def _expand_remove(builder: _Builder, removals: set[str]) -> dict[str, dict[str, str]]:
    """Apply removals and the requirement cascade. Returns removed id -> reason."""

    removed: dict[str, dict[str, str]] = {}
    if CORE_PLUGIN in removals:
        builder.error(
            "core_not_removable",
            "core holds CLIO's guidelines, tasks and questions, so it cannot be taken out of "
            "an agent; only an agent's own class leaves it out (without = ['core'])",
            CORE_PLUGIN,
        )
        removals = removals - {CORE_PLUGIN}
    for plugin_id in sorted(removals):
        entry = builder.entries.get(plugin_id)
        if entry is None:
            continue
        removed[plugin_id] = {"id": plugin_id, "reason": "removed", "because": ""}
        if entry.record.kind == "pack":
            for member, member_entry in list(builder.entries.items()):
                if member_entry.source == "pack" and member_entry.via == plugin_id:
                    removed.setdefault(
                        member, {"id": member, "reason": "removed", "because": plugin_id}
                    )
    for plugin_id in removed:
        builder.entries.pop(plugin_id, None)
    # A requirement that was removed (whether or not it had been pulled in yet)
    # takes its dependents with it; any other missing requirement is pulled in.
    removed |= builder.set_aside
    gone = set(removed) | removals
    unresolvable: set[str] = set()
    changed = True
    while changed:
        changed = False
        for plugin_id, entry in list(builder.entries.items()):
            for raw in entry.record.requires:
                ref = PluginRef.parse(raw)
                if ref.id in gone:
                    removed[plugin_id] = {"id": plugin_id, "reason": "cascade", "because": ref.id}
                    builder.entries.pop(plugin_id, None)
                    gone.add(plugin_id)
                    changed = True
                    break
                if ref.id not in builder.entries and ref.id not in unresolvable:
                    builder.add(
                        ref, "required", plugin_id, entry.depth, wanted_by=f"plugin {plugin_id}"
                    )
                    if ref.id in builder.entries:
                        changed = True
                    elif ref.id in builder.set_aside:
                        removed[ref.id] = builder.set_aside[ref.id]
                        gone.add(ref.id)
                        changed = True
                    else:
                        # Not installed: diagnosed once; retrying would never converge.
                        unresolvable.add(ref.id)
    # A pack only groups its members: once none of them remains it leaves too,
    # unless it carries content of its own.
    for plugin_id, entry in list(builder.entries.items()):
        record = entry.record
        if (
            record.kind == "pack"
            and record.members
            and not any(PluginRef.parse(m).id in builder.entries for m in record.members)
            and not _has_own_content(record)
        ):
            removed[plugin_id] = {"id": plugin_id, "reason": "pack_empty", "because": ""}
            builder.entries.pop(plugin_id, None)
    return removed


def _has_own_content(record: PluginRecord) -> bool:
    parts = (record.skills, record.mcp_servers, record.tools, record.hooks, record.subagents)
    return any(parts + (record.flows, record.fragments, record.commands, record.catalogs))


def _order_hooks(entries: list[Entry], builder: _Builder) -> list[dict[str, Any]]:
    """Child to parent (deepest class level first), then ``before``/``after``."""

    hooks: list[tuple[int, dict[str, Any]]] = []
    ranked = sorted(entries, key=lambda e: (-e.depth, e.order))
    for entry in ranked:
        for hook in entry.record.hooks:
            row = {**_hook_dict(hook), "plugin": entry.record.id, "root": entry.record.root}
            # A Claude Code plugin's command hook reads and answers on that wire.
            row["dialect"] = (hook.dialect or entry.record.format) if hook.kind == "command" else ""
            if hook.kind == "command" and (npm := entry.record.npm_owner()) is not None:
                row["npm"] = npm
            hooks.append((len(hooks), row))
    ids = {row["id"]: index for index, row in hooks}
    edges: dict[int, set[int]] = {index: set() for index, _ in hooks}
    for index, row in hooks:
        for target in row["before"]:
            if target in ids:
                edges[index].add(ids[target])
        for target in row["after"]:
            if target in ids:
                edges[ids[target]].add(index)
    indegree = dict.fromkeys(edges, 0)
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1
    queue = [index for index, degree in indegree.items() if degree == 0]
    heapq.heapify(queue)
    ordered: list[int] = []
    while queue:
        index = heapq.heappop(queue)
        ordered.append(index)
        for target in sorted(edges[index]):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(queue, target)
    if len(ordered) != len(hooks):
        stuck = sorted(hooks[i][1]["id"] for i, degree in indegree.items() if degree > 0)
        builder.error(
            "hook_cycle",
            f"hook ordering has a cycle among {', '.join(stuck)}; fix their before/after",
            hooks[next(i for i, d in indegree.items() if d > 0)][1]["plugin"],
        )
        return [row for _, row in hooks]
    return [hooks[index][1] for index in ordered]


def _hook_dict(hook: Any) -> dict[str, Any]:
    # What an author may say besides. It is there only when said, so that a resolution pinned
    # before a hook could say it keeps its digest.
    said = {
        name: list(value) if isinstance(value, tuple) else value
        for name in ("title", "may", "timeout", "purposes", "shows", "env")
        if (value := getattr(hook, name)) or (name == "may" and value is not None)
    }
    return {
        "id": hook.id,
        "event": hook.event,
        "kind": hook.kind,
        "module": hook.module,
        "attr": hook.attr,
        "command": hook.command,
        "args": list(hook.args),
        "tools": hook.tools,
        "timeout_ms": hook.timeout_ms,
        "before": list(hook.before),
        "after": list(hook.after),
        "fail_closed": hook.fail_closed,
        **said,
        **({"offline": hook.offline} if hook.kind == "script" else {}),
    }


def _ordered(builder: _Builder) -> list[Entry]:
    """The resolved plugins in the order they joined; what the script brings itself comes
    last, so its instructions follow what the agent's plugins say."""

    return sorted(
        builder.entries.values(),
        key=lambda entry: (entry.record.marketplace == SCRIPT_MARKETPLACE, entry.order),
    )


def _provenance(entry: Entry) -> dict[str, str]:
    if entry.record.marketplace == SCRIPT_MARKETPLACE:
        return {"source": "script", "via": "script", "label": "from the script"}
    if entry.source == "core":
        return {"source": "core", "via": "core", "label": "core"}
    if entry.source == "mode":
        return {
            "source": "mode",
            "via": entry.via,
            "label": mode_provenance_label(entry.via),
        }
    if entry.source == "pack":
        return {"source": "pack", "via": entry.via, "label": f"pack {entry.via}"}
    if entry.source == "required":
        return {"source": "required", "via": entry.via, "label": f"required by {entry.via}"}
    if entry.source == "user":
        return {"source": "user", "via": "user", "label": "user"}
    return {"source": "agent", "via": entry.via, "label": entry.via}


def _with_requirements(builder: _Builder, ids: set[str]) -> set[str]:
    """``ids`` and every installed plugin they require, directly or not."""

    found: set[str] = set()
    waiting = list(ids)
    while waiting:
        plugin_id = waiting.pop()
        if plugin_id in found:
            continue
        found.add(plugin_id)
        for record in builder.catalog.candidates(plugin_id):
            waiting += _ids(record.requires)
    return found


def _resolve_set(
    builder: _Builder,
    selections: Sequence[tuple[PluginRef, str, str, int]],
    delta: Delta,
    user_depth: int,
    *,
    mode_selections: Sequence[tuple[PluginRef, str, int, str]] = (),
    dropped: Sequence[str] = (),
    gone: Collection[str] = (),
) -> dict[str, dict[str, str]]:
    for ref, source, via, depth in selections:
        builder.add(ref, source, via, depth, wanted_by=f"agent level {via}")
    for ref, via, depth, label in mode_selections:
        builder.add(ref, "mode", via, depth, wanted_by=label)
    for raw in delta.add:
        builder.add(PluginRef.parse(raw), "user", "user", user_depth, wanted_by="the user")
    removals = _ids(delta.remove)
    # What the agent's class dropped stays out, and so does what requires it, unless an
    # addition is one of them or needs it.
    left_out = set(dropped) - {CORE_PLUGIN} - _with_requirements(builder, _ids(delta.add))
    removed = _expand_remove(builder, removals | left_out | set(gone))
    # A removal that targets a plugin the set never had is reported, not ignored.
    for plugin_id in removals - set(removed):
        builder.diagnostics.append(
            Diagnostic(
                "warning",
                "removal_not_present",
                f"{plugin_id!r} is not part of this agent",
                plugin_id,
            )
        )
    return removed


def _check_entries(builder: _Builder, entries: list[Entry]) -> None:
    for entry in entries:
        record = entry.record
        for row in record.errors:
            builder.diagnostics.append(row)
        if record.has_executable_parts and not builder.catalog.trusted(record):
            if record.marketplace == SCRIPT_MARKETPLACE:
                builder.error(
                    "plugin_untrusted",
                    f"the script that defines {record.id!r} brings MCP servers, peers or subagents "
                    "that no run of it has trusted yet; run the agent from its script first",
                    record.id,
                )
                continue
            builder.error(
                "plugin_untrusted",
                f"{record.id} from {record.marketplace} has executable parts that have not passed "
                "the trust step (run: clio-agent plugin trust "
                f"{record.marketplace})",
                record.id,
            )


def _react_row() -> dict[str, Any]:
    """The flow of the runtime itself (:mod:`clio_agent.flows.react`): no plugin ships it."""

    return {
        "id": REACT,
        "plugin": "",
        "module": "",
        "attr": "",
        "root": "",
        "description": "The agent's own loop: read, call tools, answer.",
        "shape": "",
    }


def _collect(builder: _Builder, entries: list[Entry]) -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
    replacing: list[dict[str, Any]] = []
    tool_owner: dict[str, str] = {}
    servers: dict[str, dict[str, Any]] = {}
    skills: list[dict[str, Any]] = []
    skill_owner: dict[str, str] = {}
    subagents: list[tuple[str, SubagentRecord]] = []
    sub_owner: dict[str, str] = {}
    peer_aliases: set[str] = set()
    flows: list[dict[str, Any]] = [_react_row()]
    flow_owner = {REACT: "CLIO itself"}
    catalogs: list[dict[str, Any]] = []
    commands: list[dict[str, Any]] = []
    workflow_state: tuple[str, dict[str, Any]] | None = None
    for entry in entries:
        record = entry.record
        for tool in record.tools:
            if tool.kind == "native" and tool.name not in builder.catalog.native_tools:
                builder.error(
                    "native_tool_unknown", f"CLIO has no built-in tool {tool.name!r}", record.id
                )
                continue
            if tool.name in tool_owner and not tool.replaces:
                builder.error(
                    "tool_collision",
                    f"tool {tool.name!r} is exposed by both {tool_owner[tool.name]} and {record.id}",
                    record.id,
                )
                continue
            if not tool.replaces:  # that one goes by the name of the tool it replaces
                tool_owner[tool.name] = record.id
            (replacing if tool.replaces else tools).append(
                {
                    "name": tool.name,
                    "plugin": record.id,
                    "kind": tool.kind,
                    "module": tool.module,
                    "attr": tool.attr,
                    "root": record.root,
                    "description": tool.description,
                    "title": tool.title,
                    "read_only": tool.read_only,
                    **({"bookkeeping": True} if tool.bookkeeping else {}),
                    "defer": tool.defer
                    if tool.defer is not None
                    else record.disclosure.get("defer"),
                    "callers": tool.callers,
                    "permission": tool.permission,
                    **({"replaces": tool.replaces} if tool.replaces else {}),
                    **({"subject": tool.subject} if tool.subject else {}),
                    **(
                        {"input_schema": tool.input_schema, "timeout_s": tool.timeout_s}
                        if tool.kind == "script"
                        else {}
                    ),
                }
            )
        for name, spec in record.mcp_servers.items():
            if name in servers:
                builder.error(
                    "mcp_server_collision",
                    f"MCP server {name!r} is declared by both {servers[name]['plugin']} and {record.id}",
                    record.id,
                )
                continue
            servers[name] = server_row(record, name, spec)
        for skill in record.skills:
            if skill.id in skill_owner:
                builder.error(
                    "skill_collision",
                    f"skill {skill.id!r} is provided by both {skill_owner[skill.id]} and {record.id}",
                    record.id,
                )
                continue
            skill_owner[skill.id] = record.id
            skills.append(
                {
                    "id": skill.id,
                    "plugin": record.id,
                    "path": skill.path,
                    "description": skill.description,
                }
            )
        for peer in record.peers:
            if not (alias := (peer.get("subagent") or {}).get("id")):
                continue
            if alias in sub_owner and alias not in peer_aliases:
                builder.error(
                    "subagent_collision",
                    f"subagent {alias!r} is defined by both {sub_owner[alias]} and {record.id}",
                    record.id,
                )
            peer_aliases.add(alias)  # those of two plugins are told apart (peer_targets)
            sub_owner[alias] = record.id
        for sub in record.subagents:
            if sub.id in sub_owner:
                builder.error(
                    "subagent_collision",
                    f"subagent {sub.id!r} is defined by both {sub_owner[sub.id]} and {record.id}",
                    record.id,
                )
                continue
            sub_owner[sub.id] = record.id
            subagents.append((record.id, sub))
        for flow in record.flows:
            if flow.id in flow_owner:
                builder.error(
                    "flow_collision",
                    f"flow {flow.id!r} is defined by both {flow_owner[flow.id]} and {record.id}",
                    record.id,
                )
                continue
            flow_owner[flow.id] = record.id
            flows.append(
                {
                    "id": flow.id,
                    "plugin": record.id,
                    "module": flow.module,
                    "attr": flow.attr,
                    "root": record.root,
                    "description": flow.description,
                    "shape": flow.shape,
                }
            )
        for catalog in record.catalogs:
            catalogs.append({"id": catalog.id, "plugin": record.id, "path": catalog.path})
        for command in record.commands:
            # ``root``: the plugin folder ``${CLAUDE_PLUGIN_ROOT}`` and ``@`` lines resolve in.
            # What only a command with a function says is there when one says it, so that a
            # resolution pinned before there were any keeps its digest.
            row = {**asdict(command), "aliases": list(command.aliases), "root": record.root}
            for key in ("module", "attr", "title", "arguments"):
                if not row[key]:
                    del row[key]
            commands.append({**row, "plugin": record.id, "format": record.format})
        if record.workflow_state is not None:
            if workflow_state is not None:
                builder.error(
                    "workflow_state_collision",
                    f"both {workflow_state[0]} and {record.id} declare a workflow_state vocabulary",
                    record.id,
                )
            else:
                workflow_state = (record.id, record.workflow_state)
    if replacing:
        tools = with_replacements(tools, replacing, servers, builder.error)
    return {
        "tools": tools,
        "servers": servers,
        "skills": skills,
        "subagents": subagents,
        "flows": flows,
        "catalogs": catalogs,
        "commands": commands,
        "workflow_state": workflow_state[1] if workflow_state else None,
    }


#: Install locations: where a store keeps a plugin is not part of what resolved.
def _finish(
    builder: _Builder,
    *,
    agent: dict[str, Any],
    identity_text: str,
    entries: list[Entry],
    removed: dict[str, dict[str, str]],
    requires: Mapping[str, Any],
    prefers: Mapping[str, Any],
    delta: Delta,
    tool_allowlist: Sequence[str] | None = None,
    flow_id: str = "react",
) -> Resolution:
    _check_entries(builder, entries)
    collected = _collect(builder, entries)
    tools = collected["tools"]
    if tool_allowlist is not None:
        available = {row["name"] for row in tools}
        server_names = set(collected["servers"])
        for name in tool_allowlist:
            namespace = name.split("_", 1)[0]
            if name not in available and namespace not in server_names:
                builder.error(
                    "subagent_tool_unavailable",
                    f"{agent['id']} allows tool {name!r}, but none of its plugins provides it",
                    agent["id"],
                )
        # The allowlist narrows what the subagent's plugins add; core's tools (task
        # controls, questions, skills) stay, since every subagent carries core (D11).
        allowed = set(tool_allowlist)
        tools = [row for row in tools if row["name"] in allowed or row.get("plugin") == "core"]
    flows = collected["flows"]
    if flow_id not in {row["id"] for row in flows}:
        builder.error(
            "flow_missing",
            f"{agent['id']} selects flow {flow_id!r}, which no plugin provides",
            agent["id"],
        )
    hooks = _order_hooks(entries, builder)
    plugin_ids = [entry.record.id for entry in entries]
    fragments: list[tuple[str, FragmentRecord]] = []
    for entry in entries:
        fragments.extend((entry.record.id, fragment) for fragment in entry.record.fragments)
    tool_names = [row["name"] for row in tools] + [f"{name}_" for name in collected["servers"]]
    resolution = Resolution(
        agent=agent,
        plugins=[
            {
                "id": entry.record.id,
                "title": str(entry.record.host.get("title") or ""),
                "version": entry.record.version,
                "kind": entry.record.kind,
                "format": entry.record.format,
                "marketplace": entry.record.marketplace,
                "description": entry.record.description,
                "root": entry.record.root,
                "provenance": _provenance(entry),
                "requires": list(entry.record.requires),
                "members": list(entry.record.members),
                "removable": entry.record.id != CORE_PLUGIN,
                "executable_digest": entry.record.executable_digest,
                "text_digest": entry.record.text_digest,
                "follows": entry.record.follows,
                **({"runtimes": list(runtimes)} if (runtimes := entry.record.runtimes) else {}),
                **({"requirements": list(needs)} if (needs := entry.record.requirements) else {}),
                **(
                    {"npm_requirements": list(npm)}
                    if (npm := entry.record.npm_requirements)
                    else {}
                ),
                **({"peers": _peer_rows(entry.record)} if entry.record.peers else {}),
            }
            for entry in entries
        ],
        removed=list(removed.values()),
        tools=tools,
        mcp_servers=collected["servers"],
        skills=collected["skills"],
        hooks=hooks,
        subagents=[
            {
                "id": sub.id,
                "plugin": owner,
                "description": sub.description,
                "plugins": list(sub.plugins),
                "tools": list(sub.tools) if sub.tools is not None else None,
                "flow": sub.flow,
                "max_iters": sub.max_iters,
                "prefers": dict(sub.prefers),
                "structured_outputs": dict(sub.structured_outputs),
                "prompt": sub.prompt,
                "internal": sub.internal,
                "derive": sub.derive,
                "effects": sub.effects,
            }
            for owner, sub in collected["subagents"]
        ],
        flows=flows,
        catalogs=collected["catalogs"],
        commands=collected["commands"],
        prompt={},
        model=model_union(requires, prefers, entries, agent["id"]),
        workflow_state=collected["workflow_state"],
        delta=delta.to_dict(),
        diagnostics=[],
        kernel_bindings=kernel_binding_rows(entry.record for entry in entries),
    )
    generators = {
        key: (lambda generator=generator: generator(resolution))
        for key, generator in builder.catalog.generators.items()
    }
    composed: ComposedPrompt = compose(
        identity={"id": agent["id"], "name": agent["name"], "role": agent.get("role", "")},
        identity_text=identity_text,
        fragments=fragments,
        tools=tool_names,
        plugins=plugin_ids,
        generators=generators,
        settings={entry.record.id: setting_texts(entry.record) for entry in entries},
        budget_exempt=frozenset(
            entry.record.id
            for entry in entries
            # A script's instructions are its author's own prompt, not an addition to it.
            if entry.record.marketplace in (*PRODUCT_MARKETPLACES, SCRIPT_MARKETPLACE)
        ),
    )
    for warning in composed.warnings:
        builder.diagnostics.append(
            Diagnostic("warning", "fragment_budget", warning, warning.split(".", 1)[0])
        )
    resolution.prompt = composed.to_dict()
    errors = [row for row in builder.diagnostics if row.severity == "error"]
    if errors:
        raise ResolutionError(errors)
    resolution.diagnostics = [row.to_dict() for row in builder.diagnostics]
    resolution.digest = resolution_digest(resolution.body())
    return resolution


def resolve_agent(
    catalog: Catalog,
    spec: AgentSpec,
    *,
    marketplace: str,
    delta: Delta = NO_DELTA,
    identity: Mapping[str, str] | None = None,
    mode: str | None = None,
    gone: Collection[str] = (),
) -> Resolution:
    """Resolve ``spec`` (from ``marketplace``) with optional mode layer and ``delta``.

    ``gone`` are plugins the spec names that have left the server since: the agent resolves
    without them and what requires them (:mod:`clio_agent.plugins.named_gone`).
    """

    builder = _Builder(catalog, marketplace)
    depth_of = {layer: index for index, layer in enumerate(spec.layers)}
    selections = [
        (selection.ref, "agent", selection.layer, depth_of.get(selection.layer, 0))
        for selection in spec.plugins
        if selection.ref.id not in gone
    ]
    layer = mode_layer(mode)
    mode_selections = (
        [(PluginRef.parse(raw), layer.id, len(spec.layers), layer.label) for raw in layer.plugins]
        if layer is not None and layer.plugins
        else []
    )
    user_depth = len(spec.layers) + (1 if mode_selections else 0)
    removed = _resolve_set(
        builder,
        selections,
        delta,
        user_depth=user_depth,
        mode_selections=mode_selections,
        dropped=spec.dropped,
        gone=gone,
    )
    entries = _ordered(builder)
    identity = dict(identity or {})
    agent = {
        "ref": f"{marketplace}/{spec.id}",
        "id": identity.get("id") or spec.id,
        "name": identity.get("name") or spec.name,
        "role": spec.role,
        "description": identity.get("description") or spec.description,
        "version": spec.version,
        "marketplace": marketplace,
        "flow": dict(spec.flow),
        "spec_checksum": spec.checksum,
        "parent": identity.get("parent", ""),
        "kind": "agent",
    }
    return _finish(
        builder,
        agent=agent,
        identity_text="",
        entries=entries,
        removed=removed,
        requires=spec.requires,
        prefers=spec.prefers,
        delta=delta,
        flow_id=str(spec.flow.get("id") or "react"),
    )


def peer_targets(resolution: Resolution) -> list[dict[str, str]]:
    """The peer aliases in this exact plugin selection, not every installed peer.

    Two plugins may have a peer with one alias. Each of these is offered by its alias and its
    plugin, such as ``weather@lab``.
    """

    rows = [
        {**alias, "plugin": plugin["id"], "peer_id": peer["id"]}
        for plugin in resolution.plugins
        for peer in plugin.get("peers", ())
        if (alias := peer.get("subagent"))
    ]
    times = Counter(row["id"] for row in rows)
    return [
        {**row, "id": peer_names.key(row["id"], row["plugin"], "")} if times[row["id"]] > 1 else row
        for row in rows
    ]


def peers_of_several(resolution: Resolution, name: str) -> str:
    """What to say when ``name`` is that of the peers of several plugins here; else empty."""

    called = [row["id"] for row in peer_targets(resolution)]
    found = [target for target in called if target.startswith(f"{name}@")]
    return peer_names.ambiguous(name, found) if len(found) > 1 else ""


def _peer_rows(record: PluginRecord) -> list[dict[str, Any]]:
    """The peers of a plugin in a resolution. A script's own are whole, as the session reads
    them from there; of the others the server has the rest."""

    if record.marketplace == SCRIPT_MARKETPLACE:
        return [dict(peer) for peer in record.peers]
    return [
        {"id": peer["id"], "protocol": peer["protocol"], "subagent": peer.get("subagent", {})}
        for peer in record.peers
    ]


def delegable_subagents(resolution: Resolution) -> list[dict[str, Any]]:
    """The defined subagents an agent may delegate to: all but the ``internal`` ones."""
    return [row for row in resolution.subagents if not row.get("internal")]


def resolve_subagent(catalog: Catalog, parent: Resolution, subagent_id: str) -> Resolution:
    """Resolve a defined subagent of ``parent`` with its own plugin set."""

    row = next((sub for sub in parent.subagents if sub["id"] == subagent_id), None)
    if row is None:
        raise ResolutionError(
            [
                Diagnostic(
                    "error",
                    "subagent_not_found",
                    f"{subagent_id!r} is not a subagent of this agent",
                    subagent_id,
                )
            ]
        )
    builder = _Builder(catalog, str(parent.agent.get("marketplace") or ""))
    from_script = any(
        plugin["id"] == row["plugin"] and plugin.get("marketplace") == SCRIPT_MARKETPLACE
        for plugin in parent.plugins
    )
    owner = PluginRef(row["plugin"], marketplace=SCRIPT_MARKETPLACE if from_script else "")
    selections = [(PluginRef.parse(CORE_PLUGIN), "core", "core", 0)]
    if row.get("derive") == "caller":
        # A role derives its plugins from the agent delegating to it: exactly the
        # caller's resolved plugins, pinned to the versions the caller runs. Packs are
        # skipped: their members are listed already, and a pack would re-add a member
        # the caller's delta removed.
        selections += [
            (
                PluginRef(
                    plugin["id"],
                    f"={plugin['version']}" if plugin.get("version") else "",
                    str(plugin.get("marketplace") or ""),
                ),
                "agent",
                row["plugin"],
                1,
            )
            for plugin in parent.plugins
            if plugin["id"] != CORE_PLUGIN and plugin.get("kind") != "pack"
        ]
    else:
        selections.append((owner, "agent", row["plugin"], 1))
        selections += [(PluginRef.parse(ref), "agent", row["plugin"], 1) for ref in row["plugins"]]
    removed = _resolve_set(builder, selections, Delta(), user_depth=2)
    entries = _ordered(builder)
    agent = {
        "ref": f"{parent.agent.get('ref')}#{subagent_id}",
        "id": subagent_id,
        "name": subagent_id,
        "role": "",
        "description": row["description"],
        "version": parent.agent.get("version", ""),
        "marketplace": parent.agent.get("marketplace", ""),
        "flow": {"id": row.get("flow") or "react", "options": {}},
        "parent": parent.agent.get("ref", ""),
        "owner_plugin": row["plugin"],
        "kind": "subagent",
        "max_iters": row.get("max_iters", 0),
        "structured_outputs": row.get("structured_outputs") or {},
        "derive": row.get("derive") or "",
        "effects": row.get("effects") or "",
    }
    return _finish(
        builder,
        agent=agent,
        identity_text=row["prompt"],
        entries=entries,
        removed=removed,
        requires={},
        prefers=row.get("prefers") or {},
        delta=Delta(),
        tool_allowlist=row.get("tools"),
        flow_id=str(row.get("flow") or "react"),
    )
