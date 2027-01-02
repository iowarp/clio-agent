"""``clio-agent plugin check``: the install resolver, run in the editor and in CI.

Checks a plugin (a file, a folder or a package), a marketplace folder, or an installed
marketplace. For every plugin it loads the files exactly as install does and resolves it
beside ``core``; for every agent class it takes the spec and the full stage 2
resolution. A part that cannot be read, unresolved ids, missing prompt files, tool
collisions, hook cycles and fragment size budgets fail (or warn) here
instead of in a user's session.

Nothing that is checked runs or is imported, whether or not anyone has accepted it. What
only running a file would show (it raises when it is imported) is for the plugin's first use.

For one plugin the report has its card too: what it can see, change, stop and reach.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio.agent import AgentSpec, PluginSelection
from clio.versions import PluginRef
from clio_agent.injections.check import injection_diagnostics
from clio_agent.plugins.card import Card, CardSetting, card
from clio_agent.plugins.card_text import card_text
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.commands import BUILTIN_ROOT, command_diagnostics
from clio_agent.plugins.declaration import RuntimeId
from clio_agent.plugins.hook_check import failure_diagnostics
from clio_agent.plugins.kernel_bindings import diagnostics as kernel_binding_diagnostics
from clio_agent.plugins.loader import PluginLoadError
from clio_agent.plugins.marketplace import read_marketplace
from clio_agent.plugins.npm_export import npm_lock_findings
from clio_agent.plugins.package_files import package_files
from clio_agent.plugins.packager import tree
from clio_agent.plugins.page_check import page_diagnostics
from clio_agent.plugins.records import Diagnostic, PluginRecord
from clio_agent.plugins.resolve import ResolutionError, resolve_agent
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import PluginSource, SourceForm
from clio_agent.runtime.managed_runtimes import download_bytes


@dataclass
class CheckTarget:
    """One checked unit (a plugin or an agent) and what was found."""

    kind: str
    id: str
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(row.severity == "error" for row in self.diagnostics)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "ok": self.ok,
            "diagnostics": [row.to_dict() for row in self.diagnostics],
        }


@dataclass
class CheckReport:
    source: str
    targets: list[CheckTarget] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    #: What the plugin can do, when one plugin alone was checked.
    card: Card | None = None

    @property
    def ok(self) -> bool:
        return all(t.ok for t in self.targets) and not any(
            r.severity == "error" for r in self.diagnostics
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "ok": self.ok,
            "targets": [target.to_dict() for target in self.targets],
            "diagnostics": [row.to_dict() for row in self.diagnostics],
            **({"card": self.card.model_dump(mode="json")} if self.card else {}),
        }

    def render(self) -> str:
        lines = [f"plugin check {self.source}"]
        if self.card:
            lines += ["", *card_text(self.card), ""]
        for row in self.diagnostics:
            lines += _shown(row, f"  {row.severity.upper()}: {row}")
        for target in self.targets:
            mark = "ok  " if target.ok else "FAIL"
            lines.append(f"{mark} {target.kind} {target.id}")
            for row in target.diagnostics:
                lines += _shown(row, f"     {row.severity}: {row.message} [{row.code}]")
        passed = sum(1 for t in self.targets if t.ok)
        lines.append(
            f"{passed}/{len(self.targets)} passed" + ("" if self.ok else " -- check failed")
        )
        return "\n".join(lines)


def _shown(row: Diagnostic, text: str) -> list[str]:
    """A diagnostic for a person: what is wrong, then where it is and what to do about it."""

    where = f"{row.file}:{row.line}" if row.file and row.line else row.file
    about = ": ".join(filter(None, (where, row.fix)))
    return [text, f"       {about}"] if about else [text]


def _probe_spec(plugin: PluginRecord) -> AgentSpec:
    plugins = [PluginSelection(PluginRef.parse("core"), "core")]
    if plugin.id != "core":
        plugins.append(PluginSelection(PluginRef(plugin.id, ""), "check"))
    return AgentSpec(
        id=f"check-{plugin.id}",
        version="0.0.0",
        name=f"check {plugin.id}",
        role="a plugin check probe",
        description="",
        flow={"id": "react", "options": {}},
        plugins=tuple(plugins),
        layers=("core", "check"),
    )


def _resolve(
    service: PluginService, spec: AgentSpec, market: str, records: list[PluginRecord]
) -> list[Diagnostic]:
    try:
        resolution = resolve_agent(service.catalog(records), spec, marketplace=market)
    except ResolutionError as exc:
        return list(exc.diagnostics)
    return [Diagnostic(**row) for row in resolution.diagnostics]


def _syntax(record: PluginRecord) -> list[Diagnostic]:
    """Compile (never run) the plugin's Python files that nothing else has reported."""

    root = Path(record.root)
    if not root.is_dir():  # a plugin file, which the reader has parsed
        return []
    source = PluginSource.at(root) if record.format == "agent-plugins" else None
    told = {row.file for row in record.diagnostics if row.severity == "error"}
    found: list[Diagnostic] = []
    for path in sorted(package_files(root)):
        if path.suffix != ".py":
            continue
        file = source.relative(path) if source else path.relative_to(root).as_posix()
        if file in told:
            continue
        try:
            compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            line = getattr(exc, "lineno", None) or 0
            fix = "Correct the line. The mistake may be on the line above it."
            found.append(
                Diagnostic("error", "python_syntax", f"{file}: {exc}", record.id, file, line, fix)
            )
    return found


def _out_of_date(record: PluginRecord) -> list[Diagnostic]:
    """The generated files of a package that differ from its class."""

    from clio_agent.plugins.package_check import manifest_out_of_date  # noqa: PLC0415 - checks too

    if record.format != "agent-plugins":
        return []
    source = PluginSource.at(record.root)
    found = manifest_out_of_date(source)
    if record.npm_requirements and source.form in (SourceForm.package, SourceForm.released):
        found += npm_lock_findings(tree(source.root), record.npm_requirements)
    return [finding.diagnostic(record.id) for finding in found]


def _card(record: PluginRecord) -> Card | None:
    """The card of a plugin read from CLIO's formats."""

    if record.format != "agent-plugins":
        return None
    declaration = PluginClassReader().read(PluginSource.at(record.root))
    from clio_agent.plugins.own_access import can_confine, outside_containers  # noqa: PLC0415 - heavy

    own = Path(record.root).is_relative_to(BUILTIN_ROOT)
    known = {RuntimeId(name.value): size for name, size in download_bytes().items()}
    return card(
        declaration,
        CardSetting(
            pinned=own,
            can_confine=can_confine(),
            outside_containers=outside_containers,
            download_bytes=known,
        ),
    )


def _undescribed_servers(record: PluginRecord) -> list[Diagnostic]:
    """Servers the prompt may defer that it could only name, not describe.

    A deferred server appears in the prompt as its name, a description and its tool
    names: the server's ``servers.<name>.description``, or the plugin's own description
    when the plugin has one server. Without either the agent sees bare tool names.
    """
    declared = record.disclosure.get("servers") or {}
    shared = record.description if len(record.mcp_servers) == 1 else ""
    return [
        Diagnostic(
            "warning",
            "deferred_server_undescribed",
            f"MCP server {name!r} has no description for the prompt when its tools are "
            "deferred unless it sends MCP instructions; set extensions.ai.iowarp.clio."
            f"servers.{name}.description in plugin.json",
            record.id,
        )
        for name in record.mcp_servers
        if not (declared.get(name) or {}).get("description") and not shared
    ]


def check(
    path: Path | None = None,
    *,
    installed: str = "",
    service: PluginService | None = None,
) -> CheckReport:
    """Check a folder or file (``path``) or an installed marketplace (``installed``)."""

    service = service or PluginService()
    if installed:
        entry = service.store.marketplaces().get(installed)
        if entry is None:
            report = CheckReport(source=installed)
            report.diagnostics.append(
                Diagnostic(
                    "error",
                    "marketplace_not_installed",
                    f"{installed!r} is not installed",
                    installed,
                )
            )
            return report
        report = CheckReport(source=f"installed marketplace {installed}")
        records = [r for r in service.store.records() if r.marketplace == installed]
        report.diagnostics.extend(Diagnostic(**row) for row in entry.get("diagnostics") or [])
        for row in service.store.pending():
            if row.marketplace == installed:
                report.diagnostics.append(
                    Diagnostic(
                        "warning",
                        "update_pending_trust",
                        "an update changes executable parts and waits for the trust step",
                        row.id,
                    )
                )
        specs = [
            spec
            for key, spec in service.store.agent_specs().items()
            if key.split("/", 1)[0] == installed
        ]
        market = installed
        extra: list[PluginRecord] = []
    else:
        assert path is not None
        report = CheckReport(source=str(path))
        try:
            contents = read_marketplace(path.resolve(), trusted=True)
        except (PluginLoadError, OSError, json.JSONDecodeError) as exc:
            report.diagnostics.append(
                exc.diagnostic(path.name)
                if isinstance(exc, PluginLoadError)
                else Diagnostic("error", "plugin_invalid", str(exc), path.name)
            )
            return report
        report.diagnostics.extend(contents.diagnostics)
        if contents.git_plugins or contents.federated:
            report.diagnostics.append(
                Diagnostic(
                    "warning",
                    "git_sources_not_checked",
                    f"{len(contents.git_plugins)} git plugin(s) and {len(contents.federated)} federated "
                    "marketplace(s) are checked after install (plugin check --installed)",
                    contents.name,
                )
            )
        records = contents.plugins
        specs = contents.agents
        # A plugin alone is told from an installed one with its id by the name of its folder.
        alone = len(records) == 1 and not specs
        market = records[0].marketplace if alone else contents.name
        extra = records
    for record in records:
        target = CheckTarget("plugin", f"{record.id}@{record.version}")
        target.diagnostics.extend(record.diagnostics)
        target.diagnostics.extend(_syntax(record))
        target.diagnostics.extend(_out_of_date(record))
        target.diagnostics.extend(page_diagnostics(record))
        target.diagnostics.extend(failure_diagnostics(record))
        target.diagnostics.extend(_undescribed_servers(record))
        target.diagnostics.extend(injection_diagnostics(record))
        target.diagnostics.extend(kernel_binding_diagnostics(record))
        target.diagnostics.extend(
            command_diagnostics(
                record.id,
                record.commands,
                (skill.id for skill in record.skills),
                builtin=Path(record.root).is_relative_to(BUILTIN_ROOT),
            )
        )
        if record.valid:
            seen = {(d.code, d.message) for d in target.diagnostics}
            for found in _resolve(service, _probe_spec(record), market, extra):
                if (found.code, found.message) not in seen and (
                    found.plugin in ("", record.id) or found.severity == "error"
                ):
                    target.diagnostics.append(found)
        report.targets.append(target)
    for spec in specs:
        target = CheckTarget("agent", f"{market}/{spec.id}")
        target.diagnostics.extend(_resolve(service, spec, market, extra))
        report.targets.append(target)
    if len(records) == 1 and not specs:
        report.card = _card(records[0])
    return report
