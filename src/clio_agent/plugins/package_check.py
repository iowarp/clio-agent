"""Whether a plugin package is what the standard says, and what its class says.

* :func:`standard_findings` holds ``plugin.json`` and ``mcp.json`` to the schemas of Agent
  Plugins 1.0.0. They are data of this package (``schemas/``), copied from the marketplace and
  held equal to it by ``scripts/check_agent_plugins_schemas.py``; none is fetched.
* :func:`validate` adds what the public marketplace checks before it takes a plugin.
* :func:`manifest_out_of_date` compares a package with what its class makes now.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._rules import NAMESPACE, validate_server
from clio.versions import valid_plugin_id
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import SkillPart
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode, ManifestError
from clio_agent.plugins.manifest import clio_extension, validate_manifest
from clio_agent.plugins.packager import MCP_FILE, PackageFile, package, same, tree, write_file
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.source import PluginSource, SourceForm, SourceProblem

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator

    from clio_agent.plugins.store import PluginStore

#: The copies of the marketplace's ``schemas/`` folder.
SCHEMAS = Path(__file__).resolve().parent / "schemas"
TOOLS_FILE = "tools.json"
_SCHEMA_OF = {
    MANIFEST_FILE: "agent-plugins/1.0.0/plugin.schema.json",
    MCP_FILE: "agent-plugins/1.0.0/mcp.schema.json",
    #: The marketplace's own: the tools of a server that is a program.
    TOOLS_FILE: "tools.schema.json",
}


def standard_findings(files: Mapping[str, PackageFile]) -> tuple[Finding, ...]:
    """What in a package another host that reads Agent Plugins, or CLIO, would refuse."""

    if MANIFEST_FILE not in files:
        return (_invalid(MANIFEST_FILE, f"A package needs a {MANIFEST_FILE}."),)
    found: list[Finding] = []
    for name in _SCHEMA_OF:
        if name not in files:
            continue
        try:
            value = json.loads(files[name].data)
        except ValueError as exc:
            found.append(_invalid(name, f"{name} is not valid JSON: {exc}."))
            continue
        against = [
            _invalid(name, f"{'/'.join(map(str, error.absolute_path)) or name}: {error.message}.")
            for error in _validator(name).iter_errors(value)
        ]
        found += against or _own_rules(name, value)
    return tuple(found)


def _own_rules(name: str, value: Any) -> list[Finding]:
    """What the specification says beside its schemas, as CLIO applies it when it loads one."""

    if name == MANIFEST_FILE:
        try:
            clio_extension(validate_manifest(value)[0], value["name"])
        except ManifestError as problem:
            return [problem.finding]
    if name == MCP_FILE:
        rows = value["mcpServers"].items()
        nowhere = Path("package")  # the rule is about names, not files
        problems = [validate_server(nowhere, server, entry) for server, entry in rows]
        return [_invalid(name, f"{problem}.") for problem in problems if problem]
    return []


def validate(
    files: Mapping[str, PackageFile], *, store: PluginStore | None = None
) -> tuple[Diagnostic, ...]:
    """What stands between a package and the public marketplace. Empty: nothing.

    The findings of :func:`standard_findings`, then the marketplace's own checks
    (:func:`clio_agent.gact.marketplace_submit.validate_plugin_for_marketplace`), which know
    the plugins that are installed here. Nothing of the package is imported or run.

    Args:
        files: The package.
        store: The installed plugins. Default: the person's own.
    """

    from clio_agent.gact.marketplace_submit import (  # noqa: PLC0415 - reads the server's modules
        validate_plugin_for_marketplace,
    )
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.plugins.store import PluginStore  # noqa: PLC0415

    found = standard_findings(files)
    plugin = _name_of(files)
    rows = [finding.diagnostic(plugin) for finding in found]
    if not plugin:
        return tuple(rows)
    with tempfile.TemporaryDirectory(prefix="clio-plugin-check-") as folder:
        root = Path(folder).resolve() / plugin
        for path, file in files.items():
            write_file(root / path, file)
        result = validate_plugin_for_marketplace(
            root, store=store or PluginStore(plugin_store_root())
        )
    for issue in (*result.errors, *result.warnings):
        rows.append(
            Diagnostic(
                "error" if issue.severity == "error" else "warning",
                issue.code,
                issue.message.replace(f"{root}{os.sep}", "").replace(str(root), plugin),
                plugin,
                issue.path if issue.path in files else "",
            )
        )
    return tuple(rows)


def manifest_out_of_date(source: PluginSource) -> tuple[Finding, ...]:
    """The files of a package with a class that are not what the class makes now.

    None for a plugin of another form, and none while its class or manifest cannot be read:
    the reader says what is wrong there.
    """

    if source.form is not SourceForm.package:
        return ()
    reader = PluginClassReader()
    stated, whole = reader.read(PluginSource.at(source.base)), reader.read(source)
    if stated.findings:
        return ()
    try:
        fresh = package(whole, source)
    except (ManifestError, SourceProblem):
        return ()  # whole.findings has it
    there = tree(source.root)
    found = [
        Finding(
            code=FindingCode.manifest_out_of_date,
            message=f"{path} is missing."
            if path not in there
            else f"{path} differs from the class{_where(path, there[path], file)}.",
            file=path,
            fix="Run `clio-agent plugin export` on this package."
            if path not in (MANIFEST_FILE, MCP_FILE)
            else "Run `clio-agent plugin export` on this package. To keep something that only this "
            "file says, write it in the class first.",
        )
        for path, file in fresh.items()
        if not same(path, there.get(path), file)
    ]
    # A skill of the package alone is one it keeps, unless its class lists the others.
    listed = {part.name for part in stated.of(SkillPart)}
    if listed:
        found += [
            Finding(
                code=FindingCode.manifest_out_of_date,
                message=f"`{part.name}` is in skills/, and not among the skills the class was given.",
                file=f"{part.path}/SKILL.md",
                fix="Remove its folder, or add the skill to the class.",
            )
            for part in whole.of(SkillPart)
            if part.name not in listed
        ]
    return tuple(found)


def _where(path: str, there: PackageFile, fresh: PackageFile) -> str:
    """The keys that differ in a manifest or an ``mcp.json``, for the message."""

    if path not in (MANIFEST_FILE, MCP_FILE):
        return ""

    def flat(file: PackageFile) -> dict[str, Any]:
        value = json.loads(file.data)
        if path == MCP_FILE:
            return dict(value.get("mcpServers") or {})
        others = dict(value.pop("extensions", None) or {})
        return {**value, **(others.pop(NAMESPACE, None) or {}), **others}

    one, other = flat(there), flat(fresh)
    keys = [key for key in dict.fromkeys((*one, *other)) if one.get(key) != other.get(key)]
    return f" in {', '.join(f'`{key}`' for key in keys)}" if keys else ""


# ------------------------------------------------------------------------- small rules


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    from jsonschema import Draft202012Validator  # noqa: PLC0415 - only a check needs it

    return Draft202012Validator(json.loads((SCHEMAS / _SCHEMA_OF[name]).read_text("utf-8")))


def _invalid(file: str, message: str) -> Finding:
    return Finding(code=FindingCode.manifest_invalid, message=message, file=file, fix="Correct it.")


def _name_of(files: Mapping[str, PackageFile]) -> str:
    """The plugin's id; empty when the manifest has none that can name a folder."""

    try:
        name = json.loads(files[MANIFEST_FILE].data)["name"]
    except (KeyError, TypeError, ValueError):
        return ""
    return name if isinstance(name, str) and valid_plugin_id(name) else ""


__all__ = ["SCHEMAS", "manifest_out_of_date", "standard_findings", "validate"]
