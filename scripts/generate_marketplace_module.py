"""Write ``src/clio/marketplace/default.py`` from the default marketplace's checkout.

The module gives a script the marketplace's plugins, packs and agents as names an editor
completes: one ``MarketplacePlugin`` per plugin and one ``Agent`` subclass per shipped
agent, plus the plugins CLIO itself ships. Plugins are read as files, by the reader the
server uses (:mod:`clio_agent.plugins.class_reader`), so no plugin code runs. The agent
classes are imported the way CLIO imports them.

    uv run python scripts/generate_marketplace_module.py [--marketplace PATH] [--check]

Run it after moving the ``external/clio-agent-marketplace`` pin or changing a built-in
plugin; ``--check`` (CI) fails when the committed module is stale.
"""

from __future__ import annotations

import argparse
import json
import keyword
import re
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from enum import Enum
from pathlib import Path
from typing import Any

from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import PluginDeclaration, SubagentPart, ToolPart
from clio_agent.plugins.source import PluginSource
from clio_agent.plugins.source_values import Name

REPO = Path(__file__).resolve().parents[1]
TARGET = REPO / "src" / "clio" / "marketplace" / "default.py"
SUBMODULE = REPO / "external" / "clio-agent-marketplace"
BUILTIN = REPO / "src" / "clio_agent" / "plugins" / "builtin"
EXTENSION = "ai.iowarp.clio"

#: Second names for plugins whose id is longer than what a script would call them:
#: ``Python name -> plugin id``.
ALIASES = {"relay": "clio-relay"}

HEADER = '''"""CLIO's default marketplace: its agents, plugins and packs, by name.

Do not edit: ``scripts/generate_marketplace_module.py`` writes this file from commit
``{commit}``
of the ``{marketplace}`` marketplace (``external/clio-agent-marketplace``) and from CLIO's
built-in plugins. CI fails when it is stale.

Example:
    >>> from clio.marketplace.default import ScienceAgent, hdf5, pandas
    >>> class Reader(ScienceAgent):
    ...     "Reads HDF5 files and reports what they hold."
    ...     plugins = [hdf5, pandas]
"""

from clio.agent import Agent
{peer_import}from clio.marketplace.objects import MarketplacePlugin, PluginInput
{model_import}'''


def _literal(text: str) -> str:
    """``text`` as a string literal, wrapped over several lines when it is long."""

    text = " ".join(text.split())
    if len(text) <= 70:
        return json.dumps(text, ensure_ascii=False)
    *parts, last = textwrap.wrap(text, width=80, break_long_words=False, break_on_hyphens=False)
    rows = [
        json.dumps(part, ensure_ascii=False) for part in [*(f"{part} " for part in parts), last]
    ]
    return "(" + "\n".join(rows) + ")"


def _docstring(text: str) -> str:
    text = " ".join(text.replace("\\", "\\\\").split())
    if len(text) > 88:
        text = textwrap.fill(text, width=92, subsequent_indent="    ") + "\n    "
    return f'    """{text}"""\n'


def _tuple(items: list[str]) -> str:
    return "(" + "".join(f"{item}, " for item in items) + ")"


def _declaration(root: Path, reader: PluginClassReader) -> PluginDeclaration:
    """What a plugin's files declare. Stops when some of it cannot be read."""

    declaration = reader.read(PluginSource.at(root))
    if declaration.findings:
        rows = [f"{root}/{f.file}:{f.line}: {f.message} {f.fix}" for f in declaration.findings]
        raise SystemExit("\n".join(rows))
    return declaration


def _server_tools(root: Path) -> Iterator[str]:
    """``<server>_<tool>`` for each tool a plugin's ``tools.json`` lists."""

    listing, declared = root / "tools.json", root / "mcp.json"
    if not listing.is_file() or not declared.is_file():
        return
    data = json.loads(listing.read_text(encoding="utf-8"))
    servers = list(json.loads(declared.read_text(encoding="utf-8")).get("mcpServers") or {})
    by_server = data.get("servers")
    if not isinstance(by_server, dict):
        if len(servers) != 1:
            print(
                f"note: {root.name}/tools.json does not say which of {servers} has each tool; "
                "its MCP tools are left out",
                file=sys.stderr,
            )
            return
        by_server = {servers[0]: data.get("tools") or []}
    for server, tools in by_server.items():
        for row in tools:
            yield f"{server}_{row['name']}"


def _peer(root: Path, plugin: str, reader: PluginClassReader) -> dict[str, Any] | None:
    """The peer class of a plugin as source, from what its file states of it."""

    peers = reader.peers(PluginSource.at(root))
    if len(peers) > 1:
        raise SystemExit(f"{root}: expected only one peer")
    if not peers:
        return None
    (facts,) = peers
    name = facts.definition.name
    imports = {facts.base}
    lines = [f"\nclass {name}({facts.base}):", f"    plugins = [{_python_name(plugin)}]"]
    for key, field in facts.fields.items():
        value = field.value
        if key in ("card", "auth"):
            continue  # where the peer is, the server knows: a script only names it
        if isinstance(value, Enum):
            imports.add(type(value).__name__)
            written = _setting(value)
        elif isinstance(value, Name):  # a type of clio's, such as CodeTask
            imports.add(value.path)
            written = value.path
        else:
            written = repr(value)
        lines.append(f"    {key} = {written}")
    return {
        "name": name,
        "source": "\n".join(lines) + "\n",
        "imports": imports,
        "alias": facts.text("subagent"),
    }


def _python_name(plugin_id: str) -> str:
    name = re.sub(r"[-.]", "_", plugin_id)
    if not name.isidentifier() or keyword.iskeyword(name):
        raise SystemExit(f"plugin id {plugin_id!r} has no Python name")
    return name


def _plugin(plugin_id: str, marketplace: str, facts: dict[str, Any]) -> str:
    arguments = [
        f"id={json.dumps(plugin_id)}",
        f"marketplace={json.dumps(marketplace)}",
        f"title={_literal(facts['title'])}",
        f"description={_literal(facts['description'])}",
    ]
    if facts.get("kind") == "pack":
        arguments.append('kind="pack"')
    for key in ("tool_names", "subagent_names"):
        if facts.get(key):
            arguments.append(f"{key}={_tuple([json.dumps(name) for name in facts[key]])}")
    if facts.get("inputs"):
        rows = [
            f"PluginInput({json.dumps(need.key)}, {json.dumps(need.kind)}"
            f"{'' if need.required else ', required=False'})"
            for need in facts["inputs"]
        ]
        arguments.append(f"inputs={_tuple(rows)}")
    return f"{_python_name(plugin_id)} = MarketplacePlugin({', '.join(arguments)},)\n"


def _plugin_folder(root: Path, connectors: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """A plugin folder's id and the facts its object carries."""

    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    extension = (manifest.get("extensions") or {}).get(EXTENSION) or {}
    plugin_id = str(manifest["name"])
    follows = str(extension.get("follows") or "")
    # A name of this marketplace may be newer than the module this writes.
    reader = PluginClassReader(any_marketplace_name=True)
    declaration = _declaration(root, reader)
    peer = _peer(root, plugin_id, reader)
    subagents = {part.name for part in declaration.of(SubagentPart)}
    if peer and peer["alias"]:
        subagents.add(peer["alias"])
    if follows and follows not in connectors:
        raise SystemExit(f"plugin {plugin_id!r} follows unknown connector {follows!r}")
    return plugin_id, {
        "title": str(extension.get("title") or plugin_id),
        "description": str(manifest.get("description") or ""),
        "kind": str(extension.get("kind") or "plugin"),
        "tool_names": sorted(
            {*(part.name for part in declaration.of(ToolPart)), *_server_tools(root)}
        ),
        "subagent_names": sorted(subagents),
        "peer": peer,
        "inputs": connectors[follows].needs if follows else (),
    }


def _plugins(marketplace_root: Path, marketplace: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """Every plugin a script may name: ``id -> (marketplace, facts)``."""

    from clio_agent.connectors.entries import load_catalog, shipped_dir  # noqa: PLC0415
    from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE  # noqa: PLC0415
    from clio_agent.plugins.marketplace import probe_marketplace  # noqa: PLC0415

    connectors = load_catalog([shipped_dir()]).entries
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    for name, base in ((BUILTIN_MARKETPLACE, BUILTIN), (marketplace, marketplace_root / "plugins")):
        for folder in sorted(base.iterdir()):
            if (folder / "plugin.json").is_file():
                plugin_id, facts = _plugin_folder(folder, connectors)
                if plugin_id in found:
                    raise SystemExit(f"plugin {plugin_id!r} is both built in and in {name!r}")
                found[plugin_id] = (name, facts)
    # Plugins kept in their own repositories: the index gives a name and a description.
    for pin in probe_marketplace(marketplace_root).git_plugins:
        facts = {"title": pin.name, "description": str(pin.entry.get("description") or "")}
        found.setdefault(pin.name, (marketplace, facts))
    return found


def _agent_classes(root: Path, marketplace: str) -> list[type[Any]]:
    """The marketplace's registered agent classes, each parent before its children."""

    from clio.agent import Agent  # noqa: PLC0415
    from clio_agent.plugins.marketplace import load_agent_specs  # noqa: PLC0415

    specs, diagnostics = load_agent_specs(root, marketplace)
    if diagnostics:
        raise SystemExit("\n".join(str(row) for row in diagnostics))
    shipped = {spec.id for spec in specs}
    found: dict[str, type[Any]] = {}
    pending = [(Agent, 0)]
    depth: dict[str, int] = {}
    while pending:
        klass, level = pending.pop()
        pending += [(child, level + 1) for child in klass.__subclasses__()]
        if klass.__module__.startswith("_clio_marketplace_") and klass.id in shipped:
            found[klass.id], depth[klass.id] = klass, level
    if set(found) != shipped:
        raise SystemExit(f"agent classes not found: {sorted(shipped - set(found))}")
    return sorted(found.values(), key=lambda klass: (depth[klass.id], klass.id))


def _class_name(klass: type[Any]) -> str:
    return klass.__name__


def _agent(klass: type[Any], marketplace: str, classes: list[type[Any]]) -> str:
    from clio.agent import Agent  # noqa: PLC0415
    from clio.settings import resolve  # noqa: PLC0415

    parent = next(base for base in klass.__mro__[1:] if base in classes or base is Agent)
    spec = klass.spec()
    carried = [str(row.ref) for row in spec.plugins]
    inherited = (
        list(Agent.plugins) if parent is Agent else [str(row.ref) for row in parent.spec().plugins]
    )
    lines = [
        f"\nclass {_class_name(klass)}({'Agent' if parent is Agent else _class_name(parent)}):",
        _docstring(klass.__doc__ or spec.description),
        f"    __shipped__ = {json.dumps(f'{marketplace}/{spec.id}')}",
    ]
    for key in ("id", "version", "name", "role", "description"):
        lines.append(f"    {key} = {_literal(getattr(spec, key))}")
    if klass.flow != parent.flow:
        if not isinstance(klass.flow, str):
            raise SystemExit(f"{klass.__name__}.flow must be a flow id to be generated")
        lines.append(f"    flow = {json.dumps(klass.flow)}")
    if added := [ref for ref in carried if ref not in inherited]:
        lines.append(f"    plugins = {json.dumps(added)}")
    if dropped := [ref for ref in inherited if ref not in carried]:
        lines.append(f"    without = {json.dumps(dropped)}")
    for key in ("requires", "prefers"):
        if getattr(klass, key) != getattr(parent, key):
            lines.append(f"    {key} = {getattr(klass, key)!r}")
    settings = resolve(klass)
    for key, setting in settings.items():
        if setting != resolve(parent).get(key):
            lines.append(f"    {key} = {_setting(setting.value)}")
    return "\n".join(lines) + "\n"


def _setting(value: Any) -> str:
    """A setting's value as the Python that writes it: a name for a named value."""

    if isinstance(value, Enum):
        return f"{type(value).__name__}.{value.name}"
    return repr(value)


def _commit(root: Path) -> str:
    """The checkout's commit; ``root`` must be a repository of its own."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
        )
        return done.stdout.strip()

    if not (root / EXTENSION / "marketplace.json").is_file():
        raise SystemExit(
            f"no marketplace at {root}; run: git submodule update --init "
            "external/clio-agent-marketplace"
        )
    if Path(git("rev-parse", "--show-toplevel") or "/").resolve() != root.resolve():
        raise SystemExit(f"{root} is not a git checkout, so its commit is unknown")
    return git("rev-parse", "HEAD")


def render(marketplace_root: Path) -> str:
    """The module text for ``marketplace_root`` and the built-in plugins."""

    index = json.loads((marketplace_root / EXTENSION / "marketplace.json").read_text("utf-8"))
    marketplace = str(index["name"])
    plugins = _plugins(marketplace_root, marketplace)
    classes = _agent_classes(marketplace_root, marketplace)
    constants = "".join(
        _plugin(plugin_id, source, facts) for plugin_id, (source, facts) in sorted(plugins.items())
    )
    agents = "".join(_agent(klass, marketplace, classes) for klass in classes)
    peers = [facts["peer"] for _, facts in plugins.values() if facts.get("peer")]
    peer_names = sorted({name for peer in peers for name in peer["imports"]})
    agents += "".join(peer["source"] for peer in peers)
    if unknown := sorted(set(ALIASES.values()) - set(plugins)):
        raise SystemExit(f"ALIASES names plugins the marketplace does not have: {unknown}")
    constants += "".join(
        f"#: The same plugin as ``{_python_name(plugin_id)}``.\n{name} = {_python_name(plugin_id)}\n"
        for name, plugin_id in ALIASES.items()
    )
    names = [
        *(_class_name(klass) for klass in classes),
        *(peer["name"] for peer in peers),
        *map(_python_name, plugins),
        *ALIASES,
    ]
    if len(set(names)) != len(names):
        raise SystemExit("two marketplace entries share a Python name")
    used = [name for name in ("Prefers", "Requires") if f"{name}(" in agents]
    settings = ("Approval", "Effort", "Mode")
    named = [name for name in settings if re.search(rf"= {name}\.\w+$", agents, re.M)]
    header = HEADER.format(
        commit=_commit(marketplace_root),
        marketplace=marketplace,
        peer_import=f"from clio.external import {', '.join(peer_names)}\n" if peer_names else "",
        model_import=(f"from clio.model import {', '.join(used)}\n" if used else "")
        + (f"from clio.settings import {', '.join(named)}\n" if named else ""),
    )
    exported = "".join(f"{json.dumps(name)},\n" for name in sorted(names))
    text = f"{header}\n{constants}\n{agents}\n__all__ = [\n{exported}]\n"
    formatted = subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--stdin-filename", str(TARGET), "-"],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if formatted.returncode:
        raise SystemExit(f"ruff could not format the module:\n{formatted.stderr}")
    return formatted.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--marketplace", type=Path, default=SUBMODULE)
    parser.add_argument("--check", action="store_true", help="fail when the module is stale")
    args = parser.parse_args()
    text = render(args.marketplace.resolve())
    if args.check:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != text:
            print(
                f"{TARGET.relative_to(REPO)} is stale; run: "
                "uv run python scripts/generate_marketplace_module.py",
                file=sys.stderr,
            )
            return 1
        print(f"{TARGET.relative_to(REPO)} matches the marketplace")
        return 0
    TARGET.write_text(text, encoding="utf-8")
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
