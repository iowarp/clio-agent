"""Packages whose class makes them, kept where other hosts read them: whether each is what
its class makes now, and bringing it up to date.

A repository of plugins holds the generated files beside the class they come from. ::

    clio-agent plugin export plugins/            # write what each class makes now
    clio-agent plugin export plugins/ --check    # write nothing; fail where a file differs

:func:`packages` finds them, and :func:`problems` and :func:`bring_up_to_date` take one. A
package without a class is written by hand, so there is nothing to compare it with.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode, ManifestError
from clio_agent.plugins.npm_export import npm_lock_findings, with_npm_lock
from clio_agent.plugins.package_check import manifest_out_of_date, standard_findings
from clio_agent.plugins.packager import pack, tree, write_file
from clio_agent.plugins.source import (
    CLASS_FILE,
    SOURCE_FOLDER,
    PluginSource,
    SourceForm,
    SourceProblem,
)


class PackageUpdate(BaseModel):
    """What was found of one package, or done to it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plugin: str
    folder: str
    #: The files that were written.
    written: tuple[str, ...] = ()
    #: What is wrong, or out of date.
    findings: tuple[Finding, ...] = ()


def packages(paths: Iterable[Path]) -> list[PluginSource]:
    """The packages with a class at ``paths``: each a package, or a folder that holds packages.

    Raises:
        SourceProblem: There is none at one of them.
    """

    found: dict[Path, PluginSource] = {}
    for path in paths:
        inside = sorted(path.glob(f"*/{SOURCE_FOLDER}/{CLASS_FILE}"))
        if (path / MANIFEST_FILE).is_file() or not inside:
            sources = [PluginSource.at(path)]
        else:
            sources = [PluginSource.at(file.parents[2]) for file in inside]
        for source in sources:
            if source.form is not SourceForm.package:
                raise SourceProblem(
                    Finding(
                        code=FindingCode.plugin_class_missing,
                        message=f"{path} is not a package with a class.",
                        fix=f"Give a package that has {SOURCE_FOLDER}/{CLASS_FILE}, or a folder "
                        "of them. To write the package of a plugin file, say where: --out DIR.",
                    )
                )
            found[source.root] = source
    return list(found.values())


def problems(source: PluginSource) -> PackageUpdate:
    """What stands between a package and its class: a mistake in either, or a file that differs."""

    declaration = PluginClassReader().read(source)
    lock = npm_lock_findings(tree(source.root), declaration.npm_requirements)
    found = (*declaration.findings, *manifest_out_of_date(source), *lock)
    return PackageUpdate(plugin=declaration.id, folder=str(source.root), findings=found)


def bring_up_to_date(source: PluginSource) -> PackageUpdate:
    """Write the files a package's class makes that differ. A package with a mistake stays."""

    declaration = PluginClassReader().read(source)
    findings = list(declaration.findings)
    written: list[str] = []
    if not findings:
        try:
            packed = pack(declaration, source)
        except (ManifestError, SourceProblem) as problem:
            findings.append(problem.finding)
        else:
            findings += [*packed.findings, *standard_findings(packed.files)]
            files = packed.files
            if not findings:
                try:
                    files = with_npm_lock(files, declaration.npm_requirements)
                except PluginPackagesError as problem:
                    findings.append(problem.finding)
            if not findings:
                there = tree(source.root)
                for path, file in files.items():
                    if there.get(path) != file:
                        write_file(source.root / path, file)
                        written.append(path)
                # What only a person can settle, such as a skill the class does not list.
                findings += manifest_out_of_date(source)
    return PackageUpdate(
        plugin=declaration.id,
        folder=str(source.root),
        written=tuple(written),
        findings=tuple(findings),
    )


def update_text(rows: Iterable[PackageUpdate], *, checked: bool) -> str:
    """What was found or done, for the command line."""

    rows = list(rows)
    lines = []
    for row in rows:
        lines += [f"{row.plugin}: wrote {path}" for path in row.written]
        for finding in row.findings:
            where = f"{finding.file}:{finding.line}" if finding.line else finding.file
            where = "" if finding.message.startswith(where) else where
            lines.append(f"{row.plugin}: {': '.join(filter(None, (where, finding.message)))}")
            if finding.fix:
                lines.append(f"  {finding.fix}")
    wrong = sum(1 for row in rows if row.findings)
    changed = sum(1 for row in rows if row.written)
    count = "1 package" if len(rows) == 1 else f"{len(rows)} packages"
    said = f"{wrong} not what the class makes" if checked else f"{changed} written, {wrong} wrong"
    return "\n".join([*lines, f"{count} with a class: {said}"])


__all__ = ["PackageUpdate", "bring_up_to_date", "packages", "problems", "update_text"]
