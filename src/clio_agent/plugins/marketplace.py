"""Read a marketplace into plugin records and agent specs.

Two formats:

* **Native** -- ``plugins/<id>/plugin.json`` Agent Plugins packages and Python
  agent classes in ``agents/*.py``, with ``ai.iowarp.clio/marketplace.json``
  naming the marketplace.
* **Claude Code** -- ``.claude-plugin/marketplace.json`` listing plugins whose
  ``source`` is a relative path or a git repository pinned by commit, plus
  ``.claude-plugin/federated-marketplaces.json`` naming other marketplaces
  pinned by commit. Client-specific index files outside that format (such as
  ``.clio-kit/catalogue.json``) are not read.

Agent classes are Python, so they are imported only for a trusted marketplace.
"""

from __future__ import annotations

import hashlib
import json
import sys
import types
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from clio.agent import Agent, AgentDefinitionError, AgentSpec, from_bare
from clio_agent.plugins.claude_code import import_claude_plugin
from clio_agent.plugins.library import is_library_manifest
from clio_agent.plugins.loader import (
    PluginImportError,
    PluginLoadError,
    import_module_typed,
    load_plugin,
)
from clio_agent.plugins.manifest import within
from clio_agent.plugins.records import Diagnostic, PluginRecord

NATIVE_INDEX = Path("ai.iowarp.clio") / "marketplace.json"
CLAUDE_INDEX = Path(".claude-plugin") / "marketplace.json"
CLAUDE_FEDERATION = Path(".claude-plugin") / "federated-marketplaces.json"


@dataclass(frozen=True)
class GitPin:
    """A plugin or marketplace that lives in another git repository at a commit."""

    url: str
    commit: str
    path: str = ""
    name: str = ""
    entry: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketplaceContents:
    name: str
    format: str
    description: str = ""
    min_clio_version: str = ""
    plugins: list[PluginRecord] = field(default_factory=list)
    agents: list[AgentSpec] = field(default_factory=list)
    git_plugins: list[GitPin] = field(default_factory=list)
    federated: list[GitPin] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _library_manifest(root: Path) -> bool:
    """Whether ``root/plugin.json`` is a Clio Coder library manifest (``manifestVersion``)."""

    try:
        manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    ext = (
        (manifest.get("extensions") or {}).get("ai.iowarp.clio")
        if isinstance(manifest, dict)
        else None
    )
    return isinstance(ext, dict) and is_library_manifest(ext)


def detect_format(root: Path) -> str:
    if (root / CLAUDE_INDEX).is_file():
        return "claude-code"
    if (root / NATIVE_INDEX).is_file() or (root / "plugins").is_dir():
        return "agent-plugins"
    claude = (root / ".claude-plugin" / "plugin.json").is_file()
    if (root / "plugin.json").is_file():
        # A package that ships for several hosts: its Claude Code form (commands,
        # agents, hooks) is the one CLIO runs, not the library dialect beside it.
        return "claude-code-plugin" if claude and _library_manifest(root) else "plugin"
    if claude:
        return "claude-code-plugin"
    # Skills on their own (a skills/ folder, or one skill's folder): a plugin of skills.
    if (root / "SKILL.md").is_file() or any((root / "skills").glob("*/SKILL.md")):
        return "skills"
    return ""


def _github_url(repo: str) -> str:
    return f"https://github.com/{repo.strip('/')}.git"


def _pin_from_source(source: Any, entry: dict[str, Any]) -> GitPin | None:
    if not isinstance(source, dict):
        return None
    kind = source.get("source")
    commit = str(source.get("sha") or source.get("commit") or "")
    if kind == "github":
        return GitPin(
            _github_url(str(source.get("repo") or "")),
            commit,
            "",
            str(entry.get("name") or ""),
            entry,
        )
    if kind in ("git-subdir", "git", "url"):
        return GitPin(
            str(source.get("url") or ""),
            commit,
            str(source.get("path") or ""),
            str(entry.get("name") or ""),
            entry,
        )
    return None


def _add_git_plugin(contents: MarketplaceContents, entry: dict[str, Any]) -> None:
    """Record one index entry's git source as a pinned plugin, or say why it is not."""

    plugin_name = str(entry.get("name") or "")
    source = entry.get("source")
    pin = _pin_from_source(source, entry)
    if pin is None or not pin.url:
        contents.diagnostics.append(
            Diagnostic(
                "error",
                "plugin_source_unsupported",
                f"unsupported plugin source {source!r}",
                plugin_name,
            )
        )
        return
    if not pin.commit:
        contents.diagnostics.append(
            Diagnostic(
                "error",
                "plugin_source_unpinned",
                f"git source {pin.url} is not pinned by commit; it is not followed",
                plugin_name,
            )
        )
        return
    contents.git_plugins.append(pin)


def read_claude_marketplace(root: Path, name_hint: str = "") -> MarketplaceContents:
    data = json.loads((root / CLAUDE_INDEX).read_text(encoding="utf-8"))
    # The install name (the store's key, e.g. a federation pin's name) wins over the index's own.
    name = str(name_hint or data.get("name") or root.name)
    contents = MarketplaceContents(
        name=name,
        format="claude-code",
        description=str((data.get("metadata") or {}).get("description") or ""),
        min_clio_version=str(
            data.get("min_clio_version")
            or (data.get("metadata") or {}).get("min_clio_version")
            or ""
        ).strip(),
    )
    for entry in data.get("plugins") or []:
        plugin_name = str(entry.get("name") or "")
        source = entry.get("source")
        if isinstance(source, str):
            path = (root / source).resolve()
            if not within(root, path) or not path.is_dir():
                contents.diagnostics.append(
                    Diagnostic(
                        "error",
                        "plugin_source_missing",
                        f"source {source!r} is not a folder in the marketplace",
                        plugin_name,
                    )
                )
                continue
            contents.plugins.append(import_claude_plugin(path, entry=entry, marketplace=name))
            continue
        _add_git_plugin(contents, entry)
    federation = root / CLAUDE_FEDERATION
    if federation.is_file():
        try:
            fed = json.loads(federation.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            contents.diagnostics.append(
                Diagnostic("error", "federation_invalid", f"{CLAUDE_FEDERATION}: {exc}", name)
            )
            fed = {}
        for row in fed.get("marketplaces") or []:
            pin = _pin_from_source(row.get("source"), row)
            if pin is None or not pin.commit:
                contents.diagnostics.append(
                    Diagnostic(
                        "error",
                        "federation_unpinned",
                        f"federated marketplace {row.get('name')!r} is not pinned by commit; it is not followed",
                        name,
                    )
                )
                continue
            contents.federated.append(pin)
    return contents


def _agent_package(root: Path) -> str:
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return f"_clio_marketplace_{digest}"


def load_agent_specs(root: Path, marketplace: str) -> tuple[list[AgentSpec], list[Diagnostic]]:
    """Import ``agents/*.py`` once and freeze every agent class to its spec."""

    agents_dir = root / "agents"
    if not agents_dir.is_dir():
        return [], []
    package = _agent_package(root)
    if package not in sys.modules:
        module = types.ModuleType(package)
        module.__path__ = [str(root)]
        sys.modules[package] = module
        agents_pkg = types.ModuleType(f"{package}.agents")
        agents_pkg.__path__ = [str(agents_dir)]
        sys.modules[f"{package}.agents"] = agents_pkg
    specs: dict[str, AgentSpec] = {}
    diagnostics: list[Diagnostic] = []
    for path in sorted(agents_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        try:
            module = import_module_typed(f"{package}.agents.{path.stem}", f"agents/{path.name}")
        except PluginImportError as exc:
            diagnostics.append(Diagnostic("error", "agent_import_failed", str(exc), marketplace))
            continue
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, Agent)
                and value is not Agent
                and value.__module__ == module.__name__
                and value.__dict__.get("id")
                # A helper base class has an id only because every class derives one.
                and not value.__dict__.get("__derived_id__")
            ):
                try:
                    spec = value.spec()
                    if getattr(value, "bare", False):  # written for CLIO 0.9.7
                        spec = from_bare(spec)
                except AgentDefinitionError as exc:
                    diagnostics.append(
                        Diagnostic(
                            "error",
                            "agent_invalid",
                            f"{value.__name__}: {exc}",
                            marketplace,
                        )
                    )
                    continue
                if spec.id in specs:
                    diagnostics.append(
                        Diagnostic(
                            "error",
                            "agent_duplicate",
                            f"agent id {spec.id!r} is defined twice",
                            marketplace,
                        )
                    )
                    continue
                specs[spec.id] = spec
    return list(specs.values()), diagnostics


def _native_index(root: Path, name_hint: str) -> MarketplaceContents:
    """A native marketplace's identity and its pinned git plugins, from its index alone."""

    index: dict[str, Any] = {}
    if (root / NATIVE_INDEX).is_file():
        index = json.loads((root / NATIVE_INDEX).read_text(encoding="utf-8"))
    meta = index.get("metadata")
    meta_min = meta.get("min_clio_version") if isinstance(meta, dict) else None
    contents = MarketplaceContents(
        name=str(name_hint or index.get("name") or root.name),
        format="agent-plugins",
        description=str(index.get("description") or ""),
        min_clio_version=str(index.get("min_clio_version") or meta_min or "").strip(),
    )
    # A package kept in another repository is listed in the index, pinned by commit,
    # in the same shape a Claude Code marketplace uses ({"source": "git-subdir", ...}).
    for entry in index.get("plugins") or []:
        if isinstance(entry, dict):
            _add_git_plugin(contents, entry)
    return contents


def probe_marketplace(root: Path, name_hint: str = "") -> MarketplaceContents:
    """What an install needs before its snapshot: name, format, description and git pins.

    A native marketplace answers from its index without loading any plugin (its plugins
    load once, from the snapshot). Every other layout is read as :func:`read_marketplace`
    reads it untrusted, so a source that does not load is refused the same way.
    """

    if detect_format(root) == "agent-plugins":
        return _native_index(root, name_hint)
    return read_marketplace(root, trusted=False, name_hint=name_hint)


def read_native_marketplace(
    root: Path, *, trusted: bool, name_hint: str = ""
) -> MarketplaceContents:
    contents = _native_index(root, name_hint)
    name = contents.name
    plugins_dir = root / "plugins"
    for child in sorted(plugins_dir.iterdir()) if plugins_dir.is_dir() else []:
        kind = detect_format(child) if child.is_dir() else ""
        if kind not in {
            "plugin",
            "claude-code-plugin",
            "skills",
        }:
            continue
        try:
            imported = read_marketplace(
                child, trusted=trusted, name_hint=child.name if kind == "skills" else name
            )
            # A standalone skills folder takes its identity from its folder,
            # while native and Claude manifests declare their own plugin name.
            if kind == "skills":
                imported.plugins = [
                    replace(record, marketplace=name) for record in imported.plugins
                ]
            contents.plugins.extend(imported.plugins)
            contents.diagnostics.extend(imported.diagnostics)
        except PluginLoadError as exc:
            contents.diagnostics.append(Diagnostic("error", "plugin_invalid", str(exc), child.name))
    if trusted:
        specs, diagnostics = load_agent_specs(root, name)
        contents.agents.extend(specs)
        contents.diagnostics.extend(diagnostics)
    elif (root / "agents").is_dir():
        contents.diagnostics.append(
            Diagnostic(
                "warning",
                "marketplace_untrusted",
                "agent classes are imported after the trust step",
                name,
            )
        )
    return contents


def read_marketplace(root: Path, *, trusted: bool, name_hint: str = "") -> MarketplaceContents:
    """Read any supported marketplace (or single plugin) at ``root``."""

    kind = detect_format(root)
    if kind == "claude-code":
        return read_claude_marketplace(root, name_hint)
    if kind == "agent-plugins":
        return read_native_marketplace(root, trusted=trusted, name_hint=name_hint)
    if kind == "plugin":
        record = load_plugin(root, marketplace=name_hint or root.name, trusted=trusted)
        return MarketplaceContents(
            name=name_hint or record.id, format="agent-plugins", plugins=[record]
        )
    if kind == "claude-code-plugin":
        record = import_claude_plugin(root, marketplace=name_hint or root.name)
        if (root / "plugin.json").is_file():
            skipped = Diagnostic(
                "warning",
                "plugin_dialect_skipped",
                "plugin.json is a Clio Coder library manifest; the .claude-plugin package loads",
                record.id,
            )
            record = replace(record, diagnostics=(*record.diagnostics, skipped))
        return MarketplaceContents(
            name=name_hint or record.id, format="claude-code", plugins=[record]
        )
    if kind == "skills":
        entry: dict[str, Any] = {"name": name_hint or root.name}
        if (root / "SKILL.md").is_file():
            entry["skills"] = ["."]
        record = import_claude_plugin(root, entry=entry, marketplace=name_hint or root.name)
        return MarketplaceContents(name=record.id, format="claude-code", plugins=[record])
    raise PluginLoadError(f"{root}: no marketplace or plugin found")
