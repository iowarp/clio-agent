"""``clio-agent plugin export``: a plugin file, or a package, written as a plugin package.

:func:`export` is the one way a plugin leaves this computer: the command line, **Share** in My
plugins and a submission to the marketplace use it. Its :class:`ExportReport` is data, for the
app and the command line to put in words: each part of the plugin and whether another host
runs it, what sharing still needs, and what the marketplace would refuse.

Nothing is written while the plugin has a mistake, or lacks a version, an author or a license.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from clio.versions import parse_version
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import (
    CommandPart,
    HookPart,
    McpServerPart,
    Part,
    PartKind,
    PluginDeclaration,
    SkillPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode, ManifestError
from clio_agent.plugins.manifest import read_mcp_config
from clio_agent.plugins.package_check import standard_findings, validate
from clio_agent.plugins.package_contents import LeftOut
from clio_agent.plugins.package_files import outside_link
from clio_agent.plugins.packager import (
    CLAUDE_FILE,
    COMMANDS_FOLDER,
    HOOKS_FILE,
    MCP_FILE,
    PackageFiles,
    needs_no_clio,
    pack,
    tree,
    write_file,
)
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.source import SOURCE_FOLDER, PluginSource, SourceForm, SourceProblem

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore


class ExportRefusal(StrEnum):
    """Why the place a package should go to cannot be used."""

    #: It is inside the plugin's own folder, or is that folder.
    target_in_plugin = "target_in_plugin"
    #: Something that is not this plugin's package is there.
    target_taken = "target_taken"


class ExportError(ValueError):
    """The package cannot be written where it was asked for."""

    def __init__(self, code: ExportRefusal, message: str) -> None:
        super().__init__(message)
        self.code = code


class RunsOn(StrEnum):
    """Who runs a part."""

    #: Every host that reads Agent Plugins, and CLIO.
    any_host = "any_host"
    #: CLIO only. Another host does not see it.
    clio = "clio"


class BesideParts(StrEnum):
    """What a plugin has that is no part of its own, and only CLIO uses."""

    instructions = "instructions"
    catalog = "catalog"
    runtime = "runtime"
    requirement = "requirement"
    #: A plugin it needs, which another host does not bring.
    plugin = "plugin"


class ShareFact(StrEnum):
    """What a shared plugin states, and one that is only used here need not."""

    version = "version"
    author = "author"
    license = "license"


class _Data(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Sharing(_Data):
    """What the person who shares a plugin gives, where the plugin does not say it."""

    version: str = ""
    author: str = ""
    license: str = ""


class ExportedPart(_Data):
    """One thing the plugin brings, and who runs it."""

    kind: PartKind | BesideParts
    name: str
    title: str = ""
    runs_on: RunsOn
    #: The names of the secrets a server needs. Another host takes them from its environment.
    secrets: tuple[str, ...] = ()


class ExportReport(_Data):
    """What an export did. The app and ``--json`` get it as it is."""

    plugin: str
    version: str
    #: The package's folder; empty when nothing was written.
    folder: str = ""
    #: The files of the package.
    files: tuple[str, ...] = ()
    #: What of the plugin's folder is not in the package, and why. A folder ends with ``/``.
    left_out: tuple[LeftOut, ...] = ()
    #: Files of an earlier export that the plugin no longer makes, removed from ``folder``.
    removed: tuple[str, ...] = ()
    parts: tuple[ExportedPart, ...] = ()
    #: What sharing needs and neither the plugin nor :class:`Sharing` says.
    missing: tuple[ShareFact, ...] = ()
    #: Why nothing was written, beside what is missing.
    findings: tuple[Finding, ...] = ()
    #: What the public marketplace would refuse (``error``) or remark on (``warning``).
    marketplace: tuple[Diagnostic, ...] = ()


def export(
    source: PluginSource,
    out: Path,
    *,
    sharing: Sharing | None = None,
    store: PluginStore | None = None,
) -> ExportReport:
    """Write the package of a plugin to ``out/<its id>/``.

    An earlier export there is brought up to date, and other files in it stay. A package
    written over itself (``out`` is the folder it is in) gets the files its class makes now, and
    nothing of it is deleted: what is left out stays on this computer beside it.

    Args:
        source: The plugin.
        out: The folder that gets the package's own folder.
        sharing: The version, author and license, where the plugin has none.
        store: The installed plugins, for the marketplace's checks. Default: the person's own.

    Raises:
        ExportError: The package cannot go there.
    """

    declaration, findings = _shared(PluginClassReader().read(source), sharing or Sharing())
    findings += [*declaration.findings, *_unusable_servers(source)]
    files: PackageFiles = {}
    left_out: tuple[LeftOut, ...] = ()
    if not findings:
        try:
            packed = pack(declaration, source)
            files, left_out = packed.files, packed.left_out
            findings += [*packed.findings, *standard_findings(files)]
        except (ManifestError, SourceProblem) as problem:
            findings.append(problem.finding)
    report = ExportReport(
        plugin=declaration.id,
        version=declaration.version,
        files=tuple(files),
        left_out=left_out,
        parts=tuple(_parts(declaration)),
        missing=tuple(fact for fact in ShareFact if not getattr(declaration, fact.value)),
        findings=tuple(dict.fromkeys(findings)),
    )
    if report.findings or report.missing:
        return report
    folder = _target(source, out.resolve() / declaration.id, declaration.id)
    removed = _write(files, folder, clean=folder != source.root)
    return report.model_copy(
        update={
            "folder": str(folder),
            "removed": removed,
            "marketplace": validate(files, store=store),
        }
    )


def _shared(
    declaration: PluginDeclaration, sharing: Sharing
) -> tuple[PluginDeclaration, list[Finding]]:
    """The declaration with what ``sharing`` adds, and what it says that the plugin does not."""

    added: dict[str, str] = {}
    found: list[Finding] = []
    for fact in ShareFact:
        given = str(getattr(sharing, fact.value)).strip()
        stated = str(getattr(declaration, fact.value))
        if not given or given == stated:
            continue
        if stated:
            found.append(
                Finding(
                    code=FindingCode.manifest_invalid,
                    message=f"The plugin's {fact.value} is {stated!r}, not {given!r}.",
                    fix=f"Change it in the plugin, or export without another {fact.value}.",
                )
            )
        else:
            added[fact.value] = given
    if "version" in added:
        try:
            parse_version(added["version"])
        except ValueError:
            found.append(
                Finding(
                    code=FindingCode.manifest_invalid,
                    message=f"{added['version']!r} is not a version.",
                    fix="Write one such as 1.0.0.",
                )
            )
    return declaration.model_copy(update=added), found


def _unusable_servers(source: PluginSource) -> list[Finding]:
    """The servers of a hand-written ``mcp.json`` that no host could start."""

    folder = source.base if (source.base / MCP_FILE).is_file() else source.root
    if source.form is SourceForm.file:
        return []
    return [
        Finding(
            code=FindingCode.manifest_invalid,
            message=f"{row.message}.",
            file=MCP_FILE,
            fix="Correct it.",
        )
        for row in read_mcp_config(folder, "")[1]
    ]


# -------------------------------------------------------------------- who runs what


def _parts(declaration: PluginDeclaration) -> Iterator[ExportedPart]:
    """Each thing the plugin brings: first its parts, then what stands beside them."""

    for part in declaration.parts:
        yield ExportedPart(
            kind=part.kind,
            name=part.name,
            title=part.title,
            runs_on=RunsOn.any_host if _portable(part) else RunsOn.clio,
            secrets=part.secrets if isinstance(part, McpServerPart) else (),
        )
    beside: list[tuple[BesideParts, tuple[str, ...]]] = [
        (BesideParts.instructions, ("instructions",) if declaration.instructions else ()),
        (BesideParts.catalog, declaration.catalogs),
        (BesideParts.runtime, tuple(word.value for word in declaration.runtimes)),
        (BesideParts.requirement, declaration.requirements),
        (BesideParts.plugin, (*declaration.requires, *declaration.members)),
    ]
    for kind, names in beside:
        for name in names:
            yield ExportedPart(kind=kind, name=name, runs_on=RunsOn.clio)


def _portable(part: Part) -> bool:
    """Whether the standard has a place for the part, and nothing in it needs CLIO."""

    match part:
        case SkillPart():
            return True
        case McpServerPart():
            return needs_no_clio(part)
        case HookPart():
            return bool(part.command)
        case CommandPart():
            return not part.attr
    return False


# ------------------------------------------------------------------------- writing it

#: What an export makes. In an earlier one, a file here that is no longer made is removed.
_MADE = (
    MANIFEST_FILE,
    MCP_FILE,
    CLAUDE_FILE,
    HOOKS_FILE,
    "skills/",
    f"{COMMANDS_FOLDER}/",
    f"{SOURCE_FOLDER}/",
)


def _target(source: PluginSource, folder: Path, plugin: str) -> Path:
    """``folder``, if the package can go there."""

    if folder == source.root and source.form in (SourceForm.package, SourceForm.released):
        return folder
    if source.form is not SourceForm.file and folder.is_relative_to(source.root):
        raise ExportError(
            ExportRefusal.target_in_plugin,
            f"The package of {plugin} would go into the plugin's own folder. Choose another place.",
        )
    if not folder.exists() and not folder.is_symlink():
        return folder
    taken = ExportError(
        ExportRefusal.target_taken,
        f"{folder} has something else in it than an earlier export of {plugin}. Remove it, or "
        "choose another place.",
    )
    if folder.is_symlink() or not folder.is_dir() or outside_link(folder) is not None:
        raise taken
    if any(folder.iterdir()):
        try:
            name = json.loads((folder / MANIFEST_FILE).read_text("utf-8")).get("name")
        except (OSError, ValueError, AttributeError) as exc:
            raise taken from exc
        if name != plugin:
            raise taken
    return folder


def _write(files: PackageFiles, folder: Path, *, clean: bool) -> tuple[str, ...]:
    """Bring ``folder`` to ``files``, and return the files of an earlier export that went.

    ``clean``: such files may go. Not in the author's own package.
    """

    there = tree(folder) if folder.exists() else {}
    for path, file in files.items():
        if there.get(path) != file:
            write_file(folder / path, file)
    if not clean:
        return ()
    gone = tuple(path for path in there if path not in files and path.startswith(_MADE))
    for path in gone:
        (folder / path).unlink()
        for parent in (folder / path).parents:
            if parent == folder or any(parent.iterdir()):
                break
            parent.rmdir()
    return gone


__all__ = [
    "BesideParts",
    "ExportError",
    "ExportRefusal",
    "ExportReport",
    "ExportedPart",
    "RunsOn",
    "ShareFact",
    "Sharing",
    "export",
]
