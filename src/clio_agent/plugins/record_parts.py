"""The rows of a :class:`~.records.PluginRecord`, from what a plugin declares.

:func:`record_parts` turns the parts of a :class:`~.declaration.PluginDeclaration` into the
rows that install stores and resolution reads. It looks at the plugin's files again only for
the text a part names (a subagent's prompt) and runs none of them. The released folders whose
parts are text alone, such as ``commands/`` and ``prompt/``, are read by
:mod:`~clio_agent.plugins.loader`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import clio
from clio._rules import SKILL_FILE
from clio.errors import AgentDefinitionError
from clio.external import A2aExternalAgent, ExternalAgent
from clio.hooks import HOOK_EVENTS
from clio_agent.plugins.class_parts import ClassFacts
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import (
    CommandPart,
    DataPart,
    FlowPart,
    HookPart,
    McpServerPart,
    MentionPart,
    Part,
    PeerPart,
    PluginDeclaration,
    ReminderPart,
    RolePart,
    SettingPart,
    SkillPart,
    SubagentPart,
    TabPart,
    ToolPart,
    ViewerPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode, ManifestError
from clio_agent.plugins.frontmatter import FrontmatterError, split_frontmatter
from clio_agent.plugins.manifest import host_semantics, within
from clio_agent.plugins.packager import MCP_FILE, packaged_entry
from clio_agent.plugins.records import (
    CatalogRecord,
    CommandRecord,
    DataRecord,
    Diagnostic,
    FlowRecord,
    HookRecord,
    MentionRecord,
    ReminderRecord,
    RoleRecord,
    SettingRecord,
    SkillRecord,
    SubagentRecord,
    TabRecord,
    ToolRecord,
    ViewerRecord,
)
from clio_agent.plugins.source import SOURCE_FOLDER, PluginSource, SourceForm
from clio_agent.plugins.source_values import Made, Name


class RecordParts(NamedTuple):
    """The fields of a record that come from the plugin's parts, and what is wrong there."""

    fields: dict[str, Any]
    diagnostics: list[Diagnostic]


def record_parts(
    source: PluginSource,
    declaration: PluginDeclaration,
    ext: Mapping[str, Any],
    *,
    schemas: Mapping[str, Any] | None = None,
) -> RecordParts:
    """The rows for ``declaration``.

    Args:
        source: The plugin's files.
        declaration: What was read from them.
        ext: The ``ai.iowarp.clio`` object of its manifest; empty when it has none.
        schemas: Of the parts a script itself defines (:mod:`.script_declarations`), what each
            tool takes: their functions are in the script, which the server calls.
    """

    return _Rows(source, declaration, ext, schemas).rows()


class _Rows:
    def __init__(
        self,
        source: PluginSource,
        declaration: PluginDeclaration,
        ext: Mapping[str, Any],
        schemas: Mapping[str, Any] | None,
    ) -> None:
        self.schemas = schemas
        self.source = source
        self.declaration = declaration
        self.ext = ext
        self.plugin = declaration.id
        self.diagnostics: list[Diagnostic] = []

    def _server(self, part: McpServerPart) -> dict[str, Any]:
        """A server's entry, its files named from the folder that is its ``PLUGIN_ROOT``: that of
        the package, where a class in it names them from its own."""

        of_class = part.file not in (MCP_FILE, MANIFEST_FILE)
        if of_class and self.source.form is SourceForm.package:
            return packaged_entry(part.entry)
        return dict(part.entry)

    def rows(self) -> RecordParts:
        """Every row, in the order the author listed the parts."""

        said = self.declaration
        servers = {part.name: self._server(part) for part in said.of(McpServerPart)}
        fields: dict[str, Any] = {
            "tools": tuple(map(self._tool, said.of(ToolPart))),
            # A command of ``hooks.json`` is that file's own row.
            "hooks": tuple(
                self._hook(part)
                for part in said.of(HookPart)
                if part.attr or self.schemas is not None
            ),
            "commands": tuple(self._command(part) for part in said.of(CommandPart) if part.attr),
            "skills": tuple(map(self._skill, said.of(SkillPart))),
            "subagents": tuple(filter(None, map(self._subagent, self._subagents()))),
            "flows": tuple(
                FlowRecord(
                    id=part.name,
                    module=self._module(part),
                    attr=part.attr,
                    description=part.description,
                    shape=part.shape,
                )
                for part in said.of(FlowPart)
            ),
            "reminders": tuple(
                ReminderRecord(part.name, part.event, part.text, part.title, part.description)
                for part in said.of(ReminderPart)
                if "/injections/" not in part.file  # the injections read their own folder
            ),
            "roles": tuple(
                RoleRecord(
                    part.name, part.title, part.description, part.role.value, dict(part.prefers)
                )
                for part in said.of(RolePart)
            ),
            "settings": tuple(
                SettingRecord(part.name, part.title, part.description, part.default)
                for part in said.of(SettingPart)
            ),
            "tabs": tuple(
                TabRecord(
                    id=part.name,
                    title=part.title,
                    page=part.page,
                    navigation=part.navigation,
                    links=part.links,
                    sources=dict(part.sources),
                    titles=dict(part.titles),
                    icon=part.icon,
                )
                for part in said.of(TabPart)
                if part.page
            ),
            "viewers": tuple(
                ViewerRecord(
                    id=part.name,
                    title=part.title,
                    page=part.page,
                    files=part.files,
                    companions=part.companions,
                    titles=dict(part.titles),
                    icon=part.icon,
                    edits=part.edits,
                    default=part.default,
                )
                for part in said.of(ViewerPart)
            ),
            "data": tuple(
                DataRecord(
                    id=part.name,
                    description=part.description,
                    module=self._module(part) if part.attr else "",
                    attr=part.attr,
                )
                for part in said.of(DataPart)
            ),
            "mentions": tuple(
                MentionRecord(
                    id=part.name,
                    title=part.title,
                    find=part.find,
                    describe=part.describe,
                    files=part.files,
                    titles=dict(part.titles),
                    icon=part.icon,
                )
                for part in said.of(MentionPart)
            ),
            "catalogs": self._catalogs(),
            "mcp_servers": servers,
            "disclosure": self._disclosure(),
            "host": self._host(servers),
            "peers": self._peers(),
        }
        return RecordParts(fields, self.diagnostics)

    def _wrong(self, finding: Finding) -> None:
        self.diagnostics.append(finding.diagnostic(self.plugin))

    def _module(self, part: Part) -> str:
        """The part's file, from the folder the plugin's Python is in."""

        path = self.source.locate(part.file)
        return path.relative_to(self.source.python_root).as_posix()

    def _code(self, part: Part) -> dict[str, Any]:
        """Where the function of a tool or hook is."""

        if self.schemas is not None:
            return {"kind": "script"}
        return {"kind": "python", "module": self._module(part), "attr": part.attr}

    # ----------------------------------------------------------------- functions

    def _tool(self, part: ToolPart) -> ToolRecord:
        settings: dict[str, Any] = {
            "title": part.title,
            # A script's is listed unless it says otherwise: it named the tool for this agent.
            "defer": part.defer if self.schemas is None else bool(part.defer),
            "callers": part.callers.value if part.callers else None,
            "permission": part.permission.value if part.permission else None,
        }
        if part.native:
            return ToolRecord(name=part.name, kind="native", **settings)
        return ToolRecord(
            name=part.name,
            description=part.description,
            read_only=bool(part.read_only),
            bookkeeping=part.bookkeeping,
            timeout_s=part.timeout_s,
            replaces=part.replaces,
            subject=part.subject,
            **self._code(part),
            **settings,
            **({"input_schema": self.schemas[part.name]} if self.schemas is not None else {}),
        )

    def _hook(self, part: HookPart) -> HookRecord:
        named = "|".join(re.escape(name) for name in part.tools)
        # With no script to ask, a hook that fails closed refuses, and any other is skipped,
        # which is recorded with the same reason.
        gone: dict[str, Any] = {"offline": "refuse" if part.fail_closed else "skip"}
        return HookRecord(
            id=f"{self.plugin}.{part.name}",
            event=HOOK_EVENTS[part.point.value],
            **self._code(part),
            **(gone if self.schemas is not None else {}),
            tools=part.tool_pattern or (f"(?:{named})" if named else ""),
            before=self._qualified(part.before),
            after=self._qualified(part.after),
            fail_closed=bool(part.fail_closed),
            title=part.title,
            may=tuple(power.value for power in part.powers) if part.declares_powers else None,
            timeout=part.timeout_s,
            purposes=part.purposes,
            shows=part.shows.value if part.shows else "",
        )

    def _qualified(self, names: Iterable[str]) -> tuple[str, ...]:
        return tuple(name if "." in name else f"{self.plugin}.{name}" for name in names)

    def _command(self, part: CommandPart) -> CommandRecord:
        return CommandRecord(
            id=part.name,
            description=part.description,
            path="",
            aliases=part.aliases,
            module=self._module(part),
            attr=part.attr,
            title=part.title,
            arguments=part.arguments,
        )

    # ---------------------------------------------------------------------- text

    def _skill(self, part: SkillPart) -> SkillRecord:
        folder = part.path
        if part.text and self.source.form is SourceForm.package:
            folder = f"skills/{part.name}"  # where export writes the text of a class
        file = self.source.locate(folder) / SKILL_FILE if folder else None
        if file is not None and (part.path or file.is_file()):
            return SkillRecord(id=part.name, description=part.description, path=str(file))
        return SkillRecord(id=part.name, description=part.description, path="", text=part.text)

    def _subagents(self) -> list[SubagentPart]:
        """Those written as data come first, as they always have in a released package."""

        parts = self.declaration.of(SubagentPart)
        if self.source.form is not SourceForm.released:
            return list(parts)
        return sorted(parts, key=lambda part: not part.file.endswith(".json"))

    def _subagent(self, part: SubagentPart) -> SubagentRecord | None:
        prompt = part.prompt
        if part.prompt_file:
            path = self.source.locate(part.prompt_file)
            text = _prompt(path) if within(self.source.root, path) else None
            if text is None:
                self._wrong(
                    Finding(
                        code=FindingCode.plugin_part_missing,
                        message=f"subagent {part.name!r}: prompt file {part.prompt_file} "
                        "does not exist",
                        file=part.file,
                        line=part.line,
                        fix="Write that file, or correct the path.",
                    )
                )
                return None
            prompt = text
        return SubagentRecord(
            id=part.name,
            description=part.description,
            prompt=prompt,
            plugins=part.plugins,
            tools=part.tools,
            prefers=dict(part.prefers),
            flow=part.flow,
            max_iters=part.max_iters,
            structured_outputs=dict(part.structured_outputs),
            internal=part.internal,
            derive=part.derive.value if part.derive else "",
            effects=part.effects.value if part.effects else "",
        )

    def _catalogs(self) -> tuple[CatalogRecord, ...]:
        """A name of a catalog of CLIO's, or the folder of one the plugin has."""

        rows = []
        own = f"{SOURCE_FOLDER.rpartition('/')[0]}/a2ui"
        for name in self.declaration.catalogs:
            places = (self.source.locate(name), self.source.root / own / name)
            folder = next((p for p in places if (p / "catalog.json").is_file()), None)
            rows.append(CatalogRecord(id=folder.name if folder else name, path=str(folder or "")))
        return tuple(rows)

    # ------------------------------------------------------------ what the host does

    def _disclosure(self) -> dict[str, Any]:
        """What the manifest and the class say of how the servers' tools are offered."""

        found = {key: self.ext[key] for key in ("defer", "servers") if key in self.ext}
        said = {part.name: part.settings for part in self.declaration.of(McpServerPart)}
        if rows := {name: dict(settings) for name, settings in said.items() if settings}:
            found["servers"] = {**found.get("servers", {}), **rows}
        return found

    def _host(self, servers: Mapping[str, Any]) -> dict[str, Any]:
        """:func:`~.manifest.host_semantics` of the tabs that show a server's resource."""

        rows, navigation = [], None
        for part in self.declaration.of(TabPart):
            if part.page:
                continue
            row: dict[str, Any] = {
                "id": part.name,
                "title": part.title,
                "titles": dict(part.titles),
                "icon": part.icon,
                "resource": part.resource,
            }
            if part.server:
                row["server"] = part.server
            if part.navigation:
                navigation = row
            else:
                rows.append(row)
        stated = {**self.ext, "title": self.declaration.title, "tabs": rows}
        stated["navigation"] = navigation
        try:
            return host_semantics(stated, self.plugin, servers)
        except ManifestError as problem:
            self._wrong(problem.finding)
            return {}

    # --------------------------------------------------------------------- peers

    def _peers(self) -> tuple[dict[str, Any], ...]:
        """The record of each peer the plugin brings, as its class gives it."""

        parts = self.declaration.of(PeerPart)
        if not parts:
            return ()
        rows: list[dict[str, Any]] = []
        named: dict[str, str] = {}
        for part, facts in zip(parts, PluginClassReader().peers(self.source), strict=True):
            try:
                row = peer_record(facts, part.name)
                alias = str((row.get("subagent") or {}).get("id") or "")
                if alias and (other := named.setdefault(alias, part.name)) != part.name:
                    raise ValueError(
                        f"the peers {other!r} and {part.name!r} have the subagent name {alias!r}"
                    )
            except (AgentDefinitionError, TypeError, ValueError) as exc:
                self._wrong(
                    Finding(
                        code=FindingCode.plugin_not_readable,
                        message=str(exc),
                        file=part.file,
                        line=part.line,
                        fix="Correct the class.",
                    )
                )
                continue
            rows.append(row)
        return tuple(rows)


def peer_record(facts: ClassFacts, peer_id: str) -> dict[str, Any]:
    """What :meth:`clio.ExternalAgent.declaration` gives for a class that was read, not run.

    The class is made again from the values its file states, on ``clio``'s own base, so the
    record of a peer is worked out in one place.

    Raises:
        AgentDefinitionError: The values make no peer.
    """

    base: type[ExternalAgent] = getattr(clio, facts.base)
    values = {name: clio_value(entry.value) for name, entry in facts.fields.items()}
    made = type(
        facts.definition.name,
        (base,),
        {**values, "id": peer_id, "__doc__": facts.doc, "__module__": "_clio_plugin_read"},
    )
    assert issubclass(made, ExternalAgent)
    if issubclass(made, A2aExternalAgent) and values.get("card"):
        return made.script_declaration()  # it says itself where it is
    return made.declaration()


def clio_value(value: Any) -> Any:
    """A value a file states, as the object of ``clio``'s it stands for."""

    if isinstance(value, Name):
        return getattr(clio, value.path)
    if isinstance(value, Made):
        make: Any = clio
        for name in value.path.split("."):
            make = getattr(make, name)
        return make(**{key: clio_value(inner) for key, inner in value.arguments.items()})
    return value


def _prompt(path: Path) -> str | None:
    """The text of a prompt file without its frontmatter; ``None`` when there is no file.

    A file whose frontmatter names a ``section`` is a prompt fragment, and is kept whole.
    """

    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    try:
        meta, body = split_frontmatter(text)
    except FrontmatterError:
        return text.strip()
    return text.strip() if meta and "section" in meta else body.strip()


__all__ = ["RecordParts", "clio_value", "peer_record", "record_parts"]
