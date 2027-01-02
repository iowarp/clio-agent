"""What a script sends with its agent: the agent's own parts, and the plugin classes it lists.

The record of an agent (:meth:`clio.agent.Agent.wire`) carries it as ``content``; the server's
side is :mod:`clio_agent.plugins.script_content`::

    {"files": {...},                             the agent's own parts
     "plugins": {"lab-safety": {"files": {...}}}}  one entry for each plugin class

A plugin class from a file of its own is sent as the package ``clio-agent plugin export`` makes
of it (:mod:`clio_agent.plugins.packager`). On the server it is the plugin it will be once it is
installed: read from its file, and run in a process of its own.

What the script itself defines is sent as its declaration, in ``ai.iowarp.clio/script.json``,
with the files it names; its functions stay here, and the server calls the script for them.
That is what an agent class lists (``tools``, ``hooks``, ``skills``, ...), and a plugin class
written in the script's own file, which nothing but the script can run.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from clio import definition
from clio._rules import PLUGIN_SCHEMA, SCRIPT_FILE, SKILL_FILE
from clio.definition import Owner, hooks, mcp, owner_of, skills, subagents, tools
from clio.errors import AgentDefinitionError, PluginDefinitionError, PluginProblem
from clio.host import host_parameter
from clio.peer import own_peers
from clio.plugin import Plugin, _not_listed, declaration
from clio.tool_schema import input_schema
from clio.tools import ToolSpec
from clio_agent.plugins.package_files import package_files
from clio_agent.plugins.upload_files import MAX_BYTES, MAX_FILES, relative_path

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.hooks import HookSpec
    from clio_agent.plugins.declaration import PluginDeclaration

#: What a plugin class in the script's own file may have: text, and functions the script runs.
_IN_SCRIPT = frozenset({"tool", "hook", "skill", "subagent", "mcp_server"})
_OWN_FILE = (
    "Put the class and its functions in a file of their own, such as {file}.py, and import it: "
    "from {file} import {name}."
)


def plugin_classes(cls: type) -> dict[str, type[Plugin]]:
    """The plugin classes ``cls`` and its subagents list, by id, less those it dropped."""

    agent = cast("type[Agent]", cls)
    kept = {str(row.ref) for row in agent.spec().plugins} if agent.id else set()
    listed = [entry for klass in agent._chain() for entry in klass.__dict__.get("plugins") or ()]
    for subagent in subagents._subagents(cls).values():
        listed += subagent.plugins
        kept |= {entry.ref for entry in subagent.plugins if _is_plugin(entry)}
    return {str(entry.id): entry for entry in listed if _is_plugin(entry) and entry.ref in kept}


def _is_plugin(entry: Any) -> bool:
    return isinstance(entry, type) and issubclass(entry, Plugin)


def runs_in_script(cls: type) -> bool:
    """Whether the functions of an agent's or a plugin's class are the script's to run: those of
    an agent class, and of a plugin class that has no importable file of its own."""

    return (
        owner_of(cls) is Owner.agent
        or cls.__module__ == "__main__"
        or "<locals>" in cls.__qualname__
        or not cls.__definition_place__.file  # type: ignore[attr-defined]
    )


def functions(cls: type[Agent]) -> tuple[dict[str, ToolSpec], dict[str, HookSpec]]:
    """The tools and hooks the script answers for while it runs ``cls``: a tool by its name, a
    hook by the id the server gives it, ``<agent or plugin>.<hook>``."""

    owners = [*filter(runs_in_script, plugin_classes(cls).values()), cls]
    found_tools: dict[str, ToolSpec] = {}
    found_hooks: dict[str, HookSpec] = {}
    for owner in owners:
        found_tools |= tools._tools(owner)
        found_hooks |= {f"{_id(owner)}.{h.id}": h for h in hooks._hooks(owner).values()}
    return found_tools, found_hooks


def record(cls: type[Agent]) -> dict[str, Any]:
    """The ``content`` of ``cls``'s record; empty for nothing.

    Raises:
        AgentDefinitionError: Something of it cannot be sent.
        PluginDefinitionError: The same, of a plugin class it lists.
    """

    own = _own_files(cls)
    plugins = {}
    for plugin_id, plugin in plugin_classes(cls).items():
        if plugin_id == cls.id:
            raise AgentDefinitionError(
                f"{cls.__name__} lists {plugin.__name__}, and both have the id {plugin_id!r}. "
                'Give one of them another: id = "..."'
            )
        files = _own_files(plugin) if runs_in_script(plugin) else _package(plugin)
        plugins[plugin_id] = {"files": files}
    found = {"files": own, "plugins": plugins}
    return {name: value for name, value in found.items() if value}


# --------------------------------------------------------------------------- #
# a plugin class with a file of its own
# --------------------------------------------------------------------------- #


def _package(cls: type[Plugin]) -> dict[str, Any]:
    """The files of the package that ``cls``'s file makes, read and not from this process.

    Raises:
        PluginDefinitionError: The first thing wrong with the file, by its line.
    """

    from clio_agent.plugins.class_reader import PluginClassReader  # noqa: PLC0415 - with a class
    from clio_agent.plugins.packager import pack  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource, SourceProblem  # noqa: PLC0415

    try:
        source = PluginSource.at(cls.__definition_place__.file)
        stated = PluginClassReader().read(source)
        _refuse_wrong(cls, stated)
        packed = pack(stated, source)
    except SourceProblem as exc:
        raise _wrong(cls, exc.finding) from exc
    for finding in packed.findings:
        raise _wrong(cls, finding)
    files = _Files(cls)
    for path, file in packed.files.items():
        files.add(path, file.data, executable=file.executable)
    return files.found


def _refuse_wrong(cls: type[Plugin], stated: PluginDeclaration) -> None:
    from clio_agent.plugins.declaration import SignInPart, ToolPart  # noqa: PLC0415

    unlisted = PluginProblem.plugin_part_not_listed
    for finding in stated.findings:
        if finding.code != unlisted:
            raise _wrong(cls, finding)
    for row in _not_listed(cls):  # an agent of the same file may list the function
        raise _error(cls, row["message"], row["fix"], unlisted, row.get("file"), row.get("line"))
    theirs = [*stated.in_server, *(tool for tool in stated.of(ToolPart) if tool.native)]
    for part in theirs:
        raise _needs_installing(cls, f"`{part.name}` runs in CLIO's own process")
    for sign_in in stated.of(SignInPart):
        if sign_in.connection is None:
            raise _needs_installing(cls, f"A person gives `{sign_in.name}` its secret in CLIO")


def _needs_installing(cls: type[Plugin], why: str) -> Exception:
    return _error(
        cls,
        f"{why}, so a script cannot bring it.",
        "Install the plugin, and name it in the agent's plugins by its id.",
        PluginProblem.part_needs_installing,
    )


def _wrong(cls: type[Plugin], finding: Any) -> Exception:
    known = {problem.value for problem in PluginProblem}
    problem = PluginProblem(str(finding.code)) if str(finding.code) in known else None
    return _error(cls, finding.message, finding.fix, problem, finding.file, finding.line)


def _error(
    cls: type[Plugin],
    message: str,
    fix: str,
    problem: PluginProblem | None = None,
    file: str | None = "",
    line: int | None = 0,
) -> Exception:
    where = f" ({file}, line {line})" if file and line else ""
    return PluginDefinitionError(f"{cls.__name__}{where}: {message}", problem=problem, fix=fix)


# --------------------------------------------------------------------------- #
# what the script itself defines
# --------------------------------------------------------------------------- #


def _own_files(cls: type) -> dict[str, Any]:
    """The declaration of what a class of the script lists, and the files it names; empty for
    an agent that brings nothing."""

    files = _Files(cls)
    stated = _declared(cls)
    schemas: dict[str, Any] = {}
    parts = [part for part in stated["parts"] if part["kind"] not in ("skill", "peer")]
    for part in parts:
        if part["kind"] == "tool":
            schemas[part["name"]] = input_schema(tools._tools(cls)[part["name"]].function)
        elif files_of := part.get("files"):  # found by their own names, as _ship puts them
            part["files"] = [Path(path).name for path in files_of]
    for name, skill in skills._skills(cls).items():
        folder = f"skills/{name}"
        said = skill.read(skills._root(cls))[1]
        parts.append({"kind": "skill", "name": name, "description": said, "path": folder})
        if skill.body:
            files.add(f"{folder}/{SKILL_FILE}", skill.file())
        else:
            root = skills._root(cls)
            files.add_tree(skill.folder if root is None else root / skill.path_in(root), folder)
    _ship(cls, files)
    peers = [peer.script_declaration() for peer in own_peers(cls)] if _is_agent(cls) else []
    if _is_agent(cls) and not (parts or peers or stated.get("instructions")):
        return {}
    body = {"declaration": {**stated, "parts": parts}, "schemas": schemas, "peers": peers}
    files.add(SCRIPT_FILE, json.dumps(body, indent=1, sort_keys=True))
    manifest = {
        "$schema": PLUGIN_SCHEMA,
        "name": _id(cls),
        "version": stated.get("version") or "0.0.0",
        "description": stated.get("description") or f"What {_id(cls)} brings.",
    }
    files.add("plugin.json", json.dumps(manifest, indent=2))
    return files.found


def _declared(cls: type) -> dict[str, Any]:
    """What ``cls`` lists, as the JSON of a ``PluginDeclaration``."""

    if not _is_agent(cls):
        stated = declaration(cls)
        for row in stated.pop("findings"):
            raise _error(cls, row["message"], row["fix"], PluginProblem(row["code"]))
        _refuse_in_script(cls, stated)
        return stated
    agent = cast("type[Agent]", cls)
    said = f"What the script that defines {agent.name or agent.id} brings itself."
    found: dict[str, Any] = {"id": str(agent.id), "version": str(agent.version or "0.0.0")}
    found |= {"description": said, "parts": []}
    for name, module in definition.attributes(Owner.agent).items():
        if name in ("skills", "peers") or not hasattr(module, "declare"):
            continue  # the first two by where they are on this machine
        more = dict(module.declare(cls, name))
        found["parts"] += more.pop("parts", [])
        found |= more
    return found


def _refuse_in_script(cls: type[Plugin], stated: dict[str, Any]) -> None:
    """Refuse a part of a class in the script's own file that needs the plugin's process."""

    file = cls.id.replace("-", "_").replace(".", "_")
    fix = _OWN_FILE.format(file=file, name=cls.__name__)
    for part in stated["parts"]:
        if part["kind"] == "flow":
            raise _needs_installing(cls, f"`{part['name']}` runs in CLIO's own process")
        if part["kind"] not in _IN_SCRIPT or part.get("native"):
            what = f"{part['name']!r} is a {part['kind'].replace('_', ' ')}"
            raise _error(cls, f"{what}, which a class in the script itself cannot have.", fix)
    for key in (
        "network",
        "capabilities",
        "requirements",
        "npm_requirements",
        "runtimes",
        "catalogs",
    ):
        if stated.get(key):
            what = f"`{key}` is for code that runs in a process of its own"
            raise _error(cls, f"{what}, and the script runs what it defines itself.", fix)
    decorated: list[ToolSpec | HookSpec] = [*tools._tools(cls).values()]
    decorated += hooks._hooks(cls).values()
    for part in decorated:
        if host_parameter(part.function):
            name = part.function.__name__
            raise _error(cls, f"`{name}` asks for PluginHost, which the script has none of.", fix)


def _ship(cls: type, files: _Files) -> None:
    """The files of its MCP servers, each folder under its own name."""

    shipped: dict[str, Path] = {}
    for server in mcp._servers(cls):
        for path in server.files:
            if shipped.setdefault(path.name, path) != path:
                raise definition.refuse(
                    cls,
                    f"{cls.__name__}'s MCP servers ship two different {path.name!r}: "
                    f"{shipped[path.name]} and {path}. Rename one.",
                )
    for name, path in shipped.items():
        files.add_tree(path, name)


def _is_agent(cls: type) -> bool:
    return owner_of(cls) is Owner.agent


def _id(cls: type) -> str:
    return str(cls.id)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# files
# --------------------------------------------------------------------------- #


class _Files:
    """The files of one plugin, as a record carries them."""

    def __init__(self, owner: type) -> None:
        self._owner = owner
        self.found: dict[str, str | dict[str, Any]] = {}
        self._bytes = 0

    def add(self, path: str, data: str | bytes, *, executable: bool = False) -> None:
        """Add one file at ``path``.

        Raises:
            AgentDefinitionError: The path cannot be used, or the plugin gets too big.
            PluginDefinitionError: The same, for a plugin class.
        """

        raw = data.encode("utf-8") if isinstance(data, str) else data
        self._bytes += len(raw)
        name = self._owner.__name__
        if len(self.found) >= MAX_FILES or self._bytes > MAX_BYTES:
            raise definition.refuse(
                self._owner,
                f"What {name} brings itself is more than {MAX_FILES} files or "
                f"{MAX_BYTES // 1024 // 1024} MiB (at {path}). Leave out what the agent does "
                "not need, or put it in a marketplace folder and use Marketplace.path.",
            )
        try:
            self.found[relative_path(path)] = _encoded(raw, executable)
        except ValueError as exc:
            raise definition.refuse(
                self._owner,
                f"{name} cannot send {path!r}: not every system can store a file of that name. "
                "Rename it.",
            ) from exc

    def add_tree(self, source: Path, to: str) -> None:
        """Add a file, or a folder with everything in it but caches and environments."""

        for path in [source] if source.is_file() else package_files(source):
            inside = path.relative_to(source).as_posix() if path != source else ""
            runs = os.name != "nt" and os.access(path, os.X_OK)
            self.add(f"{to}/{inside}".rstrip("/"), _read(path), executable=runs)


def _read(path: Path) -> bytes:
    with path.open("rb") as file:
        return file.read(MAX_BYTES + 1)  # enough to know that it is too big


def _encoded(raw: bytes, executable: bool) -> str | dict[str, Any]:
    if not executable:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    row: dict[str, Any] = {"base64": base64.b64encode(raw).decode("ascii")}
    return {**row, "executable": True} if executable else row


__all__ = ["functions", "plugin_classes", "record", "runs_in_script"]
