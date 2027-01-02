"""What an export did, in English, for ``clio-agent plugin export``."""

from __future__ import annotations

from collections.abc import Iterator

from clio_agent.plugins.declaration import PartKind
from clio_agent.plugins.export import (
    BesideParts,
    ExportedPart,
    ExportReport,
    RunsOn,
    ShareFact,
)
from clio_agent.plugins.package_contents import LeftOutReason

__all__ = ["export_text"]

#: The kinds of part whose own word would not read well here.
_PARTS = {
    PartKind.hook: "a behavior",
    PartKind.data: "a function its pages read",
    PartKind.mention: "something @ can name",
    PartKind.mcp_server: "an MCP server",
    PartKind.role: "a model its code asks",
    PartKind.sign_in: "a sign-in",
    PartKind.kernel_binding: "a name for scripts",
}
_BESIDE = {
    BesideParts.instructions: "text for the agent's instructions",
    BesideParts.catalog: "a catalog of views",
    BesideParts.runtime: "a program CLIO installs",
    BesideParts.requirement: "a Python package",
    BesideParts.npm_requirement: "an npm package",
    BesideParts.plugin: "a plugin it needs",
}
_REASONS = {
    LeftOutReason.not_named: "neither the class nor another file of the plugin names it",
    LeftOutReason.credential: "it looks like a credential, and those are never shared",
    LeftOutReason.tooling: "it belongs to a tool of yours, such as Git or an editor",
}
_MISSING = {
    ShareFact.version: "a version: --version 1.0.0, or version = in the class",
    ShareFact.author: 'an author: --author "Your name", or author = in the class',
    ShareFact.license: "a license: --license MIT, or license = in the class",
}


def _part(part: ExportedPart) -> str:
    if isinstance(part.kind, PartKind):
        said = _PARTS.get(part.kind) or f"a {part.kind}"
    else:
        said = _BESIDE[part.kind]
    name = "" if part.kind is BesideParts.instructions else f": {part.name}"
    needs = f", which needs {', '.join(part.secrets)}" if part.secrets else ""
    return f"  {said[0].upper()}{said[1:]}{name}{needs}"


def _lines(report: ExportReport) -> Iterator[str]:
    if report.findings:
        yield f"{report.plugin} was not exported. Correct this first:"
        for finding in report.findings:
            where = f"{finding.file}:{finding.line}" if finding.line else finding.file
            yield f"  {': '.join(filter(None, (where, finding.message)))}"
            if finding.fix:
                yield f"    {finding.fix}"
    if report.missing:
        yield f"To be shared, {report.plugin} needs:"
        yield from (f"  {_MISSING[fact]}" for fact in report.missing)
    if not report.folder:
        yield "Nothing was written."
        return
    yield f"Wrote {report.plugin} {report.version} to {report.folder}"
    for runs_on, title in ((RunsOn.any_host, "Any host runs"), (RunsOn.clio, "Only CLIO runs")):
        parts = [_part(part) for part in report.parts if part.runs_on is runs_on]
        yield f"{title}:"
        yield from parts or ["  Nothing"]
    if report.left_out:
        yield "Left out:"
        yield from (f"  {row.path}: {_REASONS[row.reason]}" for row in report.left_out)
    if report.removed:
        yield "Removed from the earlier export:"
        yield from (f"  {path}" for path in report.removed)
    if report.marketplace:
        yield "The public marketplace would say:"
        yield from (f"  {row.severity}: {row.message}" for row in report.marketplace)


def export_text(report: ExportReport) -> str:
    """What was written, who runs each part, and what was left out and why."""

    return "\n".join(_lines(report))
