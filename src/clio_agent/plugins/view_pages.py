"""The pages of a plugin on disk: which views it declares, and the files they show.

:mod:`.manifest_parts` checks the shape of ``tabs``, ``navigation`` and ``viewers``. What
needs the plugin's files is here: whether a page is in the package, and which file a name
stands for.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from clio._rules import NAMESPACE
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode
from clio_agent.plugins.manifest import clio_extension, manifest_parts, read_manifest
from clio_agent.plugins.manifest_parts import ManifestParts

if TYPE_CHECKING:
    from clio_agent.plugins.records import Diagnostic, PluginRecord

__all__ = [
    "declared_pages",
    "declared_views",
    "page_diagnostics",
    "page_file",
    "plugin_folder",
    "view_file",
]


def plugin_folder(root: Path) -> Path:
    """The plugin's folder as its author sees it, where the path of a page starts.

    An exported package keeps that folder whole in ``ai.iowarp.clio/source/``. In any other
    form it is the package itself.
    """

    source = root / NAMESPACE / "source"
    return source if (source / "plugin.py").is_file() else root


def view_file(folder: Path, path: str) -> Path | None:
    """The file ``path`` names inside ``folder``, or ``None``.

    A path that climbs, an absolute one, and a link that leads outside the folder name
    nothing.
    """

    relative = PurePosixPath(path)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or "\\" in path
        or ":" in path
        or "\0" in path
    ):
        return None
    target = (folder / relative).resolve()
    return target if target.is_relative_to(folder.resolve()) and target.is_file() else None


def page_file(root: Path, page: str) -> Path | None:
    """The file of the page a view of the plugin at ``root`` declares, or ``None``."""

    return view_file(plugin_folder(root), page)


def declared_views(record: PluginRecord) -> ManifestParts:
    """The parts the manifest of an installed plugin declares, its views among them.

    Raises:
        ManifestError: The installed copy cannot be read any more.
    """

    if record.format != "agent-plugins":
        return ManifestParts()  # An imported Claude Code plugin has no such keys.
    return _parts(record.root, record.executable_digest, record.text_digest)


@lru_cache(maxsize=512)
def _parts(root: str, _executable_digest: str, _text_digest: str) -> ManifestParts:
    from clio_agent.plugins.library import is_library_manifest  # noqa: PLC0415

    manifest, _warnings = read_manifest(Path(root))
    plugin = manifest["name"]
    if is_library_manifest((manifest.get("extensions") or {}).get(NAMESPACE) or {}):
        return ManifestParts()
    return manifest_parts(clio_extension(manifest, plugin), plugin)


def declared_pages(parts: ManifestParts) -> list[tuple[str, str]]:
    """The id and the page of each view that shows an HTML file of the plugin."""

    rows = [(tab.name, tab.page) for tab in parts.tabs]
    rows += [(viewer.name, viewer.page) for viewer in parts.viewers]
    return [row for row in rows if row[1]]


def page_diagnostics(root: Path, parts: ManifestParts, plugin: str) -> list[Diagnostic]:
    """An error for each view whose page is not in the plugin at ``root``."""

    found = []
    for name, page in declared_pages(parts):
        if page_file(root, page) is not None:
            continue
        outside = (plugin_folder(root) / page).is_file()
        finding = Finding(
            code=FindingCode.plugin_path_outside if outside else FindingCode.manifest_invalid,
            message=f"`{name}` shows `{page}`, "
            + (
                "which is a link to a file outside the plugin's folder"
                if outside
                else "and there is no such file"
            ),
            file=MANIFEST_FILE,
            fix="Put a copy there in place of the link"
            if outside
            else "Correct the path, or put the page there",
        )
        found.append(finding.diagnostic(plugin))
    return found
