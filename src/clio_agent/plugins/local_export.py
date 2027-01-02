"""Portable, user-requested backups of local plugins and saved agent variations.

A backup is a marketplace, and a marketplace holds plugin packages. So a plugin that is a file
or a folder with a class goes in as the package :mod:`clio_agent.plugins.packager` makes of it,
and a package as it is. Neither has a credential in it (:mod:`.package_contents`). One plugin is shared with :func:`clio_agent.plugins.export.export`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from clio.agent import Agent
from clio.versions import PluginRef, valid_plugin_id
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.findings import ManifestError
from clio_agent.plugins.local import MAX_BYTES, PRIVATE_MARKETPLACE
from clio_agent.plugins.marketplace import NATIVE_INDEX
from clio_agent.plugins.npm_export import with_npm_lock
from clio_agent.plugins.package_contents import LeftOut, shareable
from clio_agent.plugins.package_files import outside_link, package_files
from clio_agent.plugins.packager import PackageFiles, Packed, pack, read_file
from clio_agent.plugins.personal_versions import plugin_files
from clio_agent.plugins.source import PluginSource, SourceForm, SourceProblem
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.plugins.service import PluginService


class LocalExportError(ValueError):
    """An export refusal with the status the existing download route exposes."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(message)


def agent_source(service: PluginService, ref: str) -> str:
    """Export a variation as ordinary SDK source, preserving selection precedence."""
    entry = service.lookup(ref)
    resolution = service.resolve(ref, pin=False, mine=False)  # what is shared is the agent's own
    spec = entry.spec
    active = {row["id"]: row for row in resolution.plugins}
    added = [PluginRef.parse(value).id for value in resolution.delta["add"]]
    groups: dict[str, list[str]] = {layer: [] for layer in spec.layers}

    def portable(plugin_id: str) -> str:
        row = active[plugin_id]
        # A local package remains relative when the backup gets a different name.
        market = row["marketplace"]
        name = plugin_id if market == PRIVATE_MARKETPLACE else f"{market}/{plugin_id}"
        return f"{name}@{row['version']}"

    for selected in spec.plugins:
        plugin_id = selected.ref.id
        if plugin_id in active and plugin_id not in added:
            groups.setdefault(selected.layer, []).append(portable(plugin_id))
    lines = [
        '"""Saved local agent; generated from its current plugin composition."""',
        "from clio import Agent, Flow, Prefers, Requires",
        "",
    ]
    parent = "Agent"
    carried: list[str] = []
    for index, selected_refs in enumerate(groups.values()):
        if not selected_refs:
            continue
        carried.extend(selected_refs)
        name = f"_Selection{index}"
        # No own id: intermediate classes preserve depth without becoming agents.
        lines.extend([f"class {name}({parent}):", f"    plugins = {carried!r}", ""])
        parent = name
    carried.extend(portable(plugin_id) for plugin_id in added if plugin_id in active)
    # What every Agent carries and this one does not, ``core`` included.
    dropped = [ref.id for ref in map(PluginRef.parse, Agent.plugins) if ref.id not in active]
    agent = resolution.agent
    flow = spec.flow
    lines.extend(
        [
            f"class SavedAgent({parent}):",
            '    """Reusable saved agent exported from the local collection."""',
            f"    id = {agent['id']!r}",
            f"    name = {agent['name']!r}",
            f"    description = {agent['description']!r}",
            f"    role = {spec.role!r}",
            f"    version = {spec.version!r}",
            f"    flow = Flow({flow['id']!r}, **{flow.get('options', {})!r})",
            f"    requires = Requires.from_dict({spec.requires!r})",
            f"    prefers = Prefers.from_dict({spec.prefers!r})",
            f"    plugins = {carried!r}",
            *([f"    without = {dropped!r}"] if dropped else []),
            "",
        ]
    )
    return "\n".join(lines)


def export_local_marketplace(service: PluginService) -> bytes:
    """Export local source and portable agents without changing the live collection."""
    files = local_marketplace_files(service)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for archive_path, (data, mode) in sorted(files.items()):
            entry = zipfile.ZipInfo(archive_path, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (mode & 0xFFFF) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    return output.getvalue()


def local_marketplace_files(service: PluginService) -> dict[str, tuple[bytes, int]]:
    """The backup's files by marketplace path, with their modes: the ZIP and a GitHub
    publication carry exactly these."""
    root = service.store.my_plugins
    files: dict[str, tuple[bytes, int]] = {}
    limit = 16 * MAX_BYTES
    size = 0

    def add(path: str, data: bytes, mode: int = 0o100644) -> None:
        nonlocal size
        if any(existing.casefold() == path.casefold() for existing in files):
            raise LocalExportError(409, f"Two saved entries use the export path {path!r}")
        size += len(data)
        if size > limit:
            raise LocalExportError(
                413, "Copy the folder of My plugins to back up this larger collection"
            )
        files[path] = (data, mode)

    with service.store.lock:
        if root.is_symlink() or (root.is_dir() and outside_link(root) is not None):
            raise LocalExportError(409, "A plugin in My plugins has a link that leaves its folder")
        if root.is_dir():
            if sum(path.stat().st_size for path in package_files(root)) > limit:
                raise LocalExportError(
                    413, "Copy the folder of My plugins to back up this larger collection"
                )
            for path, file in _packaged(root).items():
                add(path, file.data, 0o100755 if file.executable else 0o100644)
        for ref, saved in sorted(service.store.user_agents().items()):
            if not valid_plugin_id(saved.id):
                raise LocalExportError(409, "A saved agent has an invalid export name")
            stem = re.sub(r"[^a-z0-9_]", "_", saved.id)[:48]
            suffix = hashlib.sha256(saved.id.encode()).hexdigest()[:8]
            add(f"agents/{stem}_{suffix}.py", agent_source(service, ref).encode())
            add(f"user-agents/{saved.id}.json", json.dumps(saved.to_dict(), indent=2).encode())
        if not files:
            raise LocalExportError(404, "Save an agent, skill or plugin first")
        index_path = NATIVE_INDEX.as_posix()
        if index_path not in files:
            add(index_path, json.dumps({"name": PRIVATE_MARKETPLACE}).encode())
    return files


def _packaged(root: Path) -> PackageFiles:
    """The person's plugins as the marketplace of a backup has them: each below ``plugins/``,
    as its package.

    What is left out is what an export leaves out, and is traced by its name.
    """

    files: PackageFiles = {}
    left: list[LeftOut] = []
    for name, path in plugin_files(root).items():
        packed = _as_package(path)
        here = f"plugins/{name.removesuffix('.py').replace('_', '-')}/" if path.is_file() else ""
        here = here or f"plugins/{name}/"
        files |= {here + inside: file for inside, file in packed.files.items()}
        left += [row.model_copy(update={"path": here + row.path}) for row in packed.left_out]
    for row in left:
        trace.event("PLUGINS", "backup_left_out reason=%s path=%s", row.reason, row.path)
    return files


def _as_package(path: Path) -> Packed:
    """One plugin file as its package. What cannot be packed, such as another host's format or
    a plugin with a mistake, goes as it is."""

    try:
        source = PluginSource.at(path)
        if source.form is not SourceForm.released:
            declaration = PluginClassReader().read(source)
            packed = pack(declaration, source)
            files = with_npm_lock(packed.files, declaration.npm_requirements)
            return replace(packed, files=files)
    except (SourceProblem, ManifestError):
        pass
    except PluginPackagesError as exc:  # a backup without the list would not load elsewhere
        raise LocalExportError(409, f"{path.name}: {exc}") from exc
    if path.is_file():
        return Packed({path.name: read_file(path)})
    took = shareable(path)
    return Packed({name: read_file(path / name) for name in took.files}, took.left_out)
