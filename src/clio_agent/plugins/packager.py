"""A plugin package from a plugin file: the standard form other hosts read.

:func:`package` gives the files of the Agent Plugins package a plugin's class describes::

    plugin.json              the standard's manifest; what only CLIO reads is in its extension
    mcp.json                 its MCP servers
    skills/<name>/           its skills
    hooks/hooks.json         its hooks that are commands
    commands/                its commands that are text
    .claude-plugin/          its MCP servers for Claude Code, which does not read mcp.json
    ai.iowarp.clio/source/   ``plugin.py`` and what it names, unchanged

The author's folder is in ``source/`` as it was, without what nothing names and what looks like
a credential (:mod:`.package_contents`), so a path in the class means the same there,
and making the package again from it gives the same files. A server and a command hook start
in the package, one level above: their ``${PLUGIN_ROOT}/x`` and ``./x`` become the same file in
``source/`` (:func:`from_source`).

What the class does not say comes from a ``plugin.json`` beside ``plugin.py``: the keys no
attribute has (``connections``, ``kernel_bindings``, ...), a ``repository`` and the namespaces
of other hosts. In a package that is made again, its own ``plugin.json`` counts for these too.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio._rules import MCP_SCHEMA, NAMESPACE, PLUGIN_SCHEMA, SKILL_FILE
from clio.skill import Skill
from clio.versions import PluginRef
from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import (
    DataPart,
    McpServerPart,
    MentionPart,
    Part,
    PluginDeclaration,
    PluginKind,
    RoleKind,
    RolePart,
    SettingPart,
    SignInPart,
    SkillPart,
    TabPart,
    ViewerPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, Finding
from clio_agent.plugins.manifest import read_manifest
from clio_agent.plugins.package_contents import (
    AT_THE_TOP,
    Contents,
    LeftOut,
    contents,
    credentials_named,
    shareable,
)
from clio_agent.plugins.package_files import package_files
from clio_agent.plugins.server_limits import SERVER_LIMIT_FIELDS
from clio_agent.plugins.server_variables import identities_of
from clio_agent.plugins.servers import CLIO_SUPPLIED_VARIABLES, references_variable
from clio_agent.plugins.source import (
    CLASS_FILE,
    SOURCE_FOLDER,
    PluginSource,
    SourceForm,
    SourceProblem,
)

MCP_FILE = "mcp.json"
#: Claude Code finds the skills, commands and hooks of a package by itself, and its MCP servers
#: only here. (Claude Code 2.1: it reads neither ``plugin.json`` nor ``mcp.json`` at the top.)
CLAUDE_FILE = ".claude-plugin/plugin.json"
HOOKS_FILE = "hooks/hooks.json"
#: Where another host looks for commands that are text; CLIO reads its own folder.
COMMANDS_FOLDER = "commands"
_CLIO_COMMANDS = f"{NAMESPACE}/commands"
#: The order the standard gives the fields of ``plugin.json`` in.
_ORDER = (
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "extensions",
)
#: The keys of the extension that only the class states: parts, and what the code may reach.
#: One of these in a package's manifest that the class does not have is out of date.
CLASS_KEYS = (
    "tabs",
    "navigation",
    "viewers",
    "data",
    "mentions",
    "roles",
    "settings",
    "sign_ins",
    "network",
    "capabilities",
    "requirements",
    "npm_requirements",
    "runtimes",
)
#: What the class says of a server in its manifest row (``McpServer.limits``).
_CLASS_SERVER_KEYS = (*SERVER_LIMIT_FIELDS, "timeout_s")
#: What Claude Code calls the two folders a server is told of.
_CLAUDE_NAMES = {
    "${PLUGIN_ROOT}": "${CLAUDE_PLUGIN_ROOT}",
    "${PLUGIN_DATA}": "${CLAUDE_PLUGIN_DATA}",
}
_ROOT = re.compile(r"\$\{(CLAUDE_PLUGIN_ROOT|PLUGIN_ROOT)(?::-[^}]*)?\}")


@dataclass(frozen=True)
class PackageFile:
    """One file of a package."""

    data: bytes
    #: It may be started as a program. Always ``False`` for a source on Windows.
    executable: bool = False


type PackageFiles = dict[str, PackageFile]


@dataclass(frozen=True)
class Packed:
    """A package, and what of the plugin's folder is not in it."""

    #: By path with ``/``, in name order.
    files: PackageFiles
    left_out: tuple[LeftOut, ...] = ()
    #: What the plugin uses and the package cannot have.
    findings: tuple[Finding, ...] = ()


def package(declaration: PluginDeclaration, source: PluginSource) -> PackageFiles:
    """The files of the package a plugin makes: :func:`pack` without what it left out."""

    return pack(declaration, source).files


def pack(declaration: PluginDeclaration, source: PluginSource) -> Packed:
    """The package a plugin makes.

    A folder and a single file become a package, with what
    :mod:`~clio_agent.plugins.package_contents` takes of the folder. A package with a class is
    made again: what the class states is generated anew, and the files around ``source/`` stay.
    A released package has no class, so its files are as they are. What looks like a
    credential, or belongs to a tool, is in none of them. Where a file would say the same as
    the one that is there, that one is kept, its formatting included.

    Args:
        declaration: What the class reader gave for ``source``. A version, author or license
            that is only in it, given by who shares the plugin, goes in the manifest.
        source: The plugin's files.

    Raises:
        SourceProblem: The plugin holds a link that leaves its folder.
        ManifestError: Its ``plugin.json`` is not valid.
    """

    if link := source.outside_link():
        raise SourceProblem(link)
    if source.form is SourceForm.released:
        kept = shareable(source.root)
        hand = _written(source.root)
        manifest = {MANIFEST_FILE: _json(_facts(declaration, hand, sharing=True))}
        named = credentials_named(declaration, source.root, kept)
        return Packed(_kept(_files(source.root, kept), manifest), kept.left_out, named)
    if source.form is not SourceForm.package:
        took = contents(declaration, source)
        hand = _written(source.root) if source.manifest else {}
        made = _made(declaration, declaration, source, took, hand)
        return Packed(dict(sorted(made.items())), took.left_out, took.findings)
    own = PluginSource.at(source.base)
    stated = PluginClassReader().read(own)
    took = contents(stated, own)
    hand = _class_keys_removed(_written(source.root), stated)
    if own.manifest is not None:
        hand = _over(hand, _written(own.root))
    inside = f"{SOURCE_FOLDER}/"
    kept = shareable(source.root)
    around = {
        path: file
        for path, file in _files(source.root, kept).items()
        if not path.startswith(inside)
    }
    # What the author wrote around ``source/``, such as an ``mcp.json``, can name one too.
    outer = Contents(files=tuple(around), left_out=kept.left_out)
    named = credentials_named(declaration, source.root, outer)
    told = {finding.message for finding in took.findings}
    left = [row for row in kept.left_out if not row.path.startswith(inside)]
    left += [row.model_copy(update={"path": inside + row.path}) for row in took.left_out]
    made = _made(declaration, stated, own, took, hand)
    return Packed(
        _kept(around, made),
        tuple(sorted(left, key=lambda row: row.path)),
        (*took.findings, *(finding for finding in named if finding.message not in told)),
    )


def _files(root: Path, took: Contents) -> PackageFiles:
    return {path: read_file(root / path) for path in took.files}


def tree(root: Path) -> PackageFiles:
    """The files of a folder as they are, without caches and environments."""

    return {
        path.relative_to(root).as_posix(): read_file(path)
        for path in sorted(package_files(root), key=lambda path: path.relative_to(root).as_posix())
    }


def write_file(path: Path, file: PackageFile) -> None:
    """Write one file of a package, and its folder."""

    long = win_extended_path(path.absolute())
    os.makedirs(os.path.dirname(long), exist_ok=True)
    with open(long, "wb") as out:
        out.write(file.data)
    if os.name != "nt":
        os.chmod(long, 0o755 if file.executable else 0o644)


def same(path: str, one: PackageFile | None, other: PackageFile | None) -> bool:
    """Whether two versions of the file at ``path`` say the same.

    JSON is compared by its values, and text without regard to the ends of its lines, which a
    checkout on Windows changes.
    """

    if one is None or other is None:
        return one is other
    if one.data == other.data:
        return True
    if path in (MANIFEST_FILE, MCP_FILE, HOOKS_FILE, CLAUDE_FILE):
        try:
            return bool(json.loads(one.data) == json.loads(other.data))
        except ValueError:
            return False
    return one.data.replace(b"\r\n", b"\n") == other.data.replace(b"\r\n", b"\n")


def needs_no_clio(server: McpServerPart) -> bool:
    """Whether another host can start a server: it takes nothing that only CLIO fills in."""

    return (
        not server.connection
        and not any(references_variable(server.entry, name) for name in CLIO_SUPPLIED_VARIABLES)
        and not identities_of(server.entry)
    )


def from_source(value: str) -> str:
    """A path that starts in the author's folder, as one that starts in the package."""

    if value == "." or value.startswith("./"):
        return f"./{SOURCE_FOLDER}{value[1:]}"
    return _ROOT.sub(_to_source, value)


# ------------------------------------------------------------------------- the files


def _made(
    whole: PluginDeclaration,
    stated: PluginDeclaration,
    own: PluginSource,
    took: Contents,
    hand: Mapping[str, Any],
) -> PackageFiles:
    """What the author's folder makes.

    Args:
        whole: What is so of the plugin, for the facts.
        stated: What the author's folder states, for its parts.
        own: The author's folder, or the single file.
        took: The files of it that ship.
        hand: The manifest the person wrote.
    """

    theirs = _files(own.root, took)
    if own.form is SourceForm.file:
        theirs = dict.fromkeys((CLASS_FILE,), theirs[own.name]) if theirs else {}
    files = {f"{SOURCE_FOLDER}/{path}": file for path, file in theirs.items()}
    files |= _brought_out(theirs)
    for skill in stated.of(SkillPart):
        files |= _skill(skill, theirs)
    servers = {
        part.name: packaged_entry(part.entry)
        for part in stated.of(McpServerPart)
        if not part.connection
    }
    if servers:
        files[MCP_FILE] = _json({"$schema": MCP_SCHEMA, "mcpServers": servers})
    manifest = _facts(whole, hand)
    portable = {part.name for part in stated.of(McpServerPart) if needs_no_clio(part)}
    if portable:
        settings = {part.name: part.default for part in stated.of(SettingPart)}
        rows = {
            name: _for_claude(entry, settings)
            for name, entry in servers.items()
            if name in portable
        }
        files[CLAUDE_FILE] = _json(
            {key: value for key, value in manifest.items() if key in _ORDER[1:-1]}
            | {"mcpServers": rows}
        )
    ext = _extension(whole, stated, dict((hand.get("extensions") or {}).get(NAMESPACE) or {}))
    others = dict(manifest.get("extensions") or {})
    others.pop(NAMESPACE, None)
    if extensions := {**others, **({NAMESPACE: ext} if ext else {})}:
        manifest["extensions"] = extensions
    else:
        manifest.pop("extensions", None)
    files[MANIFEST_FILE] = _json(manifest)
    return files


def _brought_out(theirs: PackageFiles) -> PackageFiles:
    """The files beside the class that are read at the top of a package."""

    files: PackageFiles = {}
    for name, file in theirs.items():
        if name == HOOKS_FILE:
            files[name] = _hooks_from_source(file)
        elif name.startswith(f"{NAMESPACE}/") and not name.startswith(f"{SOURCE_FOLDER}/"):
            files[name] = file
            if name.startswith(f"{_CLIO_COMMANDS}/") and name.endswith(".md"):
                files[COMMANDS_FOLDER + name.removeprefix(_CLIO_COMMANDS)] = file
        elif name.startswith(f"{COMMANDS_FOLDER}/") and name.endswith(".md"):
            files[name] = files[f"{NAMESPACE}/{name}"] = file
        elif AT_THE_TOP.fullmatch(name):
            files[name] = file
    return files


def _hooks_from_source(file: PackageFile) -> PackageFile:
    """``hooks.json`` with its files in ``source/``, by the name of that folder every host knows."""

    if not _ROOT.search(file.data.decode("utf-8", errors="replace")):
        return file

    def rebased(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: _ROOT.sub(f"${{CLAUDE_PLUGIN_ROOT}}/{SOURCE_FOLDER}", entry)
                if key == "command" and isinstance(entry, str)
                else rebased(entry)
                for key, entry in value.items()
            }
        return [rebased(entry) for entry in value] if isinstance(value, list) else value

    try:
        return _json(rebased(json.loads(file.data)))
    except ValueError:
        return file  # the check of the package says what is wrong with it


def _for_claude(entry: Mapping[str, Any], settings: Mapping[str, Any]) -> dict[str, Any]:
    """A server's entry of the package in the words of Claude Code.

    It has no place for a plugin's ``settings``, and starts no server with a variable nobody
    set, so each has its default beside its name.
    """

    text = json.dumps(entry, ensure_ascii=False)
    for name, default in settings.items():
        said = str(default).lower() if isinstance(default, bool) else str(default)
        value = json.dumps(said, ensure_ascii=False)[1:-1]
        text = text.replace(f"${{{name}}}", f"${{{name}:-{value}}}")
    for name, theirs in _CLAUDE_NAMES.items():
        text = text.replace(name, theirs)
    row = dict(json.loads(text))
    for key in ("command", "cwd"):
        if str(row.get(key, "")).startswith("./"):
            row[key] = f"${{CLAUDE_PLUGIN_ROOT}}{row[key][1:]}"
    if row["type"] == "streamable-http":
        row["type"] = "http"
    return row


def packaged_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """A server's entry of a class, with its files where the package has them."""

    row = dict(entry)
    for key in ("command", "cwd"):
        if key in row:
            row[key] = from_source(row[key])
    # A plain ``./x`` in these is the server's own business: it does not start in the plugin.
    if "args" in row:
        row["args"] = [_ROOT.sub(_to_source, text) for text in row["args"]]
    if "env" in row:
        row["env"] = {name: _ROOT.sub(_to_source, text) for name, text in row["env"].items()}
    return row


def _to_source(match: re.Match[str]) -> str:
    return f"${{{match[1]}}}/{SOURCE_FOLDER}"


def _skill(part: SkillPart, theirs: PackageFiles) -> PackageFiles:
    to = f"skills/{part.name}"
    if not part.path:
        text = Skill.text(part.name, part.description, part.text).file()
        return {f"{to}/{SKILL_FILE}": PackageFile(text.encode("utf-8"))}
    folder = "" if part.path == "." else f"{part.path}/"
    return {
        f"{to}/{path.removeprefix(folder)}": file
        for path, file in theirs.items()
        if path.startswith(folder)
    }


def read_file(path: Path) -> PackageFile:
    """One file as it is."""

    long = win_extended_path(path.absolute())
    with open(long, "rb") as file:
        return PackageFile(file.read(), os.name != "nt" and os.access(long, os.X_OK))


def _json(value: Mapping[str, Any]) -> PackageFile:
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    return PackageFile(text.encode("utf-8"))


def _kept(there: PackageFiles, made: PackageFiles) -> PackageFiles:
    """``made`` over ``there``, with a file that says the same left as it is."""

    changed = {path: file for path, file in made.items() if not same(path, there.get(path), file)}
    return dict(sorted({**there, **changed}.items()))


# ---------------------------------------------------------------------- the manifest


def _written(root: Path) -> dict[str, Any]:
    """The manifest in ``root`` as it is, fields the standard does not have included.

    Raises:
        ManifestError: It is not valid.
    """

    read_manifest(root)
    text = (root / MANIFEST_FILE).read_text(encoding="utf-8")
    return dict(json.loads(text))


def _facts(
    whole: PluginDeclaration, hand: Mapping[str, Any], *, sharing: bool = False
) -> dict[str, Any]:
    """The standard's fields: what the person wrote, then what the plugin says.

    ``sharing``: only the version, the author and the license.
    """

    found = dict(hand)
    author = hand.get("author") or {}
    if whole.author and whole.author not in author.values():
        author = {"name": whole.author}
    facts = {"version": whole.version, "author": author, "license": whole.license}
    if not sharing:
        found.pop("category", None)  # the standard has none: it is in CLIO's extension
        facts |= {
            "$schema": PLUGIN_SCHEMA,
            "name": whole.id,
            "description": whole.description,
            "homepage": whole.homepage,
            "keywords": list(whole.keywords),
        }
    found |= {key: value for key, value in facts.items() if value}
    return {key: found[key] for key in (*_ORDER, *found) if key in found}


def _extension(
    whole: PluginDeclaration, stated: PluginDeclaration, ext: dict[str, Any]
) -> dict[str, Any]:
    """CLIO's object in ``extensions``: ``ext`` is what the person wrote there."""

    from clio_agent.gact.a2ui_catalogs.builtin import load_builtin_catalogs  # noqa: PLC0415

    known = {name for row in load_builtin_catalogs() for name in (row.name, row.catalog_id)}
    tabs = stated.of(TabPart)
    rows = dict(ext.get("servers") or {})
    for part in stated.of(McpServerPart):
        if part.settings:
            rows[part.name] = {**(rows.get(part.name) or {}), **part.settings}
    values: dict[str, Any] = {
        "kind": whole.kind.value if whole.kind is PluginKind.pack else "",
        "title": whole.title,
        "category": whole.category,
        "platforms": list(whole.platforms),
        "requires": _references(ext.get("requires"), whole.requires),
        "members": _references(ext.get("members"), whole.members),
        "model": dict(whole.model),
        "prefers": dict(whole.prefers),
        # A folder of the plugin is named in its class only: this key is for CLIO's own.
        "catalogs": [name for name in whole.catalogs if name in known],
        "servers": rows,
        "tabs": [_row(tab, _TAB_KEYS) for tab in tabs if not tab.navigation],
        "navigation": next((_row(tab, _TAB_KEYS) for tab in tabs if tab.navigation), {}),
        "viewers": [_row(part, _VIEWER_KEYS) for part in stated.of(ViewerPart)],
        "data": [part.name for part in stated.of(DataPart)],
        "mentions": [_row(part, _MENTION_KEYS) for part in stated.of(MentionPart)],
        "roles": {part.name: _role(part) for part in stated.of(RolePart)},
        "settings": [
            {**_row(part, _SETTING_KEYS), "default": part.default}
            for part in stated.of(SettingPart)
        ],
        "sign_ins": [_sign_in(part) for part in stated.of(SignInPart)],
        "network": list(stated.network),
        "capabilities": [word.value for word in stated.capabilities],
        "requirements": list(stated.requirements),
        "npm_requirements": list(stated.npm_requirements),
        "runtimes": [word.value for word in stated.runtimes],
    }
    found = {key: value for key, value in ext.items() if key not in CLASS_KEYS or values[key]}
    return found | {key: value for key, value in values.items() if value}


_TAB_KEYS = {
    "name": "id",
    "title": "title",
    "titles": "titles",
    "icon": "icon",
    "links": "links",
    "sources": "sources",
    "server": "server",
    "resource": "resource",
    "page": "page",
}
_VIEWER_KEYS = {
    "name": "id",
    "title": "title",
    "titles": "titles",
    "icon": "icon",
    "files": "files",
    "companions": "companions",
    "page": "page",
    "edits": "edits",
    "default": "default",
}
_MENTION_KEYS = {
    "name": "id",
    "title": "title",
    "titles": "titles",
    "icon": "icon",
    "files": "files",
    "find": "find",
    "describe": "describe",
}
_SETTING_KEYS = {"name": "name", "title": "title", "description": "description"}


def _row(part: Part, keys: Mapping[str, str]) -> dict[str, Any]:
    """A part as an object of the manifest, without what it does not say."""

    row = {}
    for field, key in keys.items():
        if value := getattr(part, field):
            row[key] = list(value) if isinstance(value, tuple) else value
    return row


def _role(part: RolePart) -> dict[str, Any]:
    row = _row(part, {"title": "title", "description": "description", "prefers": "prefers"})
    return {**row, **({"kind": part.role.value} if part.role is not RoleKind.text else {})}


def _sign_in(part: SignInPart) -> dict[str, Any]:
    keys = ("name", "title", "description", "connection", "hosts")
    row = _row(part, dict(zip(keys, keys, strict=True)))
    for key in ("header", "scheme"):  # an empty scheme says something
        if (value := getattr(part, key)) != SignInPart.model_fields[key].default:
            row[key] = value
    return row


def _references(written: Any, refs: Iterable[str]) -> list[str]:
    """``refs``, in the words the person wrote them where they mean the same."""

    listed = [str(entry) for entry in written or ()]
    wanted = list(refs)
    return listed if [str(PluginRef.parse(entry)) for entry in listed] == wanted else wanted


def _class_keys_removed(manifest: Mapping[str, Any], stated: PluginDeclaration) -> dict[str, Any]:
    """A package's manifest without what its class says, and so is made anew."""

    others = dict(manifest.get("extensions") or {})
    ext = {key: v for key, v in (others.get(NAMESPACE) or {}).items() if key not in CLASS_KEYS}
    listed = {part.name for part in stated.of(McpServerPart)}
    rows = {
        name: {key: v for key, v in row.items() if key not in _CLASS_SERVER_KEYS}
        if name in listed
        else row
        for name, row in (ext.get("servers") or {}).items()
    }
    if rows := {name: row for name, row in rows.items() if row}:
        ext["servers"] = rows
    else:
        ext.pop("servers", None)
    return {**manifest, "extensions": {**others, NAMESPACE: ext}}


def _over(first: Mapping[str, Any], second: Mapping[str, Any]) -> dict[str, Any]:
    """The manifest ``second`` laid over ``first``, namespace by namespace, key by key."""

    left, right = (dict(manifest.get("extensions") or {}) for manifest in (first, second))
    both = {**left, **right}
    if NAMESPACE in left and NAMESPACE in right:
        both[NAMESPACE] = {**left[NAMESPACE], **right[NAMESPACE]}
    return {**first, **second, "extensions": both}


__all__ = [
    "CLASS_KEYS",
    "CLAUDE_FILE",
    "HOOKS_FILE",
    "MCP_FILE",
    "PackageFile",
    "PackageFiles",
    "Packed",
    "from_source",
    "needs_no_clio",
    "pack",
    "package",
    "packaged_entry",
    "read_file",
    "same",
    "tree",
    "write_file",
]
