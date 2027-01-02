"""Read what a released package declares, from its manifest and the folders its parts are in.

:class:`Reader` reads the manifest and the text files of any package. :class:`FolderReader`
adds the Python parts of one that has no ``Plugin`` class: each decorated function, flow or
peer class, and each ``native_tool(...)`` or ``Subagent(...)`` at the top of a file in
``ai.iowarp.clio/{tools,hooks,subagents,flows,peers}/`` counts as listed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from clio._rules import NAMESPACE, SKILL_FILE, id_from
from clio.versions import PluginRef
from clio_agent.hooks._points import point_of
from clio_agent.plugins.class_parts import (
    PEER_BASES,
    PartMaker,
    class_facts,
    decorator_of,
    made_from,
    read_skill,
)
from clio_agent.plugins.declaration import (
    CommandPart,
    DataPart,
    HookPart,
    KernelBindingPart,
    McpServerPart,
    MentionPart,
    Part,
    PartKind,
    PluginDeclaration,
    PluginKind,
    Point,
    Power,
    ReminderPart,
    SettingPart,
    SkillPart,
    SubagentPart,
    TabPart,
    ViewerPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode, ManifestError
from clio_agent.plugins.library import is_library_manifest, library_skills
from clio_agent.plugins.manifest import (
    clio_extension,
    manifest_parts,
    read_manifest,
    read_mcp_config,
)
from clio_agent.plugins.records import HookRecord
from clio_agent.plugins.server_variables import secrets_of, undeclared, undeclared_message
from clio_agent.plugins.source import (
    CLASS_FILE,
    PYTHON_FOLDERS,
    SOURCE_FOLDER,
    PluginSource,
)
from clio_agent.plugins.source_values import (
    PART_DECORATORS,
    PART_MAKERS,
    Definition,
    Made,
    Modules,
    Name,
    SourceModule,
    Unreadable,
    near,
)
from clio_agent.plugins.view_pages import view_file

#: The attributes of a ``Plugin`` class that are one text.
FACTS = ("title", "version", "author", "license", "homepage", "category")
#: Every attribute a ``Plugin`` class can have.
ATTRIBUTES = frozenset(
    {*FACTS, "id", "instructions", "keywords", "platforms", "requires", "model", "prefers"}
    | {"tools", "hooks", "commands", "data", "skills", "reminders", "subagents", "flows"}
    | {"peers", "mcp", "tabs", "viewers", "mentions", "settings", "sign_ins", "roles", "catalogs"}
    | {"capabilities", "network", "requirements", "npm_requirements", "runtimes"}
)
#: What a class in a released package's ``ai.iowarp.clio/plugin.py`` says.
_IDENTITY = ("id", "version", "requires", "members", "model", "prefers", "kind")
#: The folder of a released package each kind of Python part is in.
_FOLDER_OF: Mapping[PartKind, str] = {
    PartKind.tool: "tools",
    PartKind.hook: "hooks",
    PartKind.data: "data",
    PartKind.subagent: "subagents",
    PartKind.flow: "flows",
    PartKind.peer: "peers",
}


def _words(kind: PartKind) -> str:
    return kind.value.replace("_", " ")


def _same(one: Part, other: Part) -> bool:
    """Whether two parts say the same, wherever each is written."""

    place = {"file", "line", "attr"}
    return one.model_dump(exclude=place) == other.model_dump(exclude=place)


class Reader:
    """What reading a class and reading folders share."""

    def __init__(self, source: PluginSource, modules: Modules) -> None:
        self.source = source
        self.modules = modules
        self.findings: list[Finding] = []
        self.parts: list[Part] = []
        self.maker = PartMaker(modules, "plugin")
        #: The fields of the declaration that are not parts.
        self.facts: dict[str, Any] = {}
        #: The ``ai.iowarp.clio`` object of a clio-coder library package, when it is one.
        self.library: dict[str, Any] | None = None

    def tried[**Given, Result](
        self, read: Callable[Given, Result], *args: Given.args, **kwargs: Given.kwargs
    ) -> Result | None:
        """What ``read(...)`` gives, or ``None`` with its findings kept."""

        try:
            return read(*args, **kwargs)
        except Unreadable as problem:
            self.findings.extend(problem.findings)
        except RecursionError:
            self.findings.append(
                Finding(
                    code=FindingCode.plugin_not_readable,
                    message="A value of this plugin is nested too deeply to read.",
                    file=self.source.class_file,
                    fix="Write it in fewer levels.",
                )
            )
        return None

    def declaration(self, plugin: str) -> PluginDeclaration:
        """The declaration of what was read, with one part per name and kind.

        Parts of two kinds may have one name. Where CLIO keeps two kinds in one place, that
        place says so: a tab and a viewer (:mod:`.manifest_parts` and the class reader), a
        command and a skill, both typed as ``/name`` (:mod:`.commands`), and a subagent and a
        peer, both what work is handed to (:mod:`.resolve`).
        """

        if link := self.source.outside_link():
            self.findings.append(link)
        kept: dict[tuple[PartKind, str], Part] = {}
        for part in self.parts:
            key = (part.kind, part.name)  # type: ignore[attr-defined]  # every part has a kind
            if (first := kept.setdefault(key, part)) is not part:
                self.findings.append(
                    Finding(
                        code=FindingCode.plugin_not_readable,
                        message=f"Two parts are called `{part.name}`, both a {_words(key[0])}, the other in "
                        f"{first.file}" + (f" on line {first.line}." if first.line else "."),
                        file=part.file,
                        line=part.line,
                        fix="Give one of them another name.",
                    )
                )
        self._mentions(kept)
        self._sources(kept)
        self._fill_servers(kept)
        return PluginDeclaration(
            id=plugin,
            **self.facts,
            parts=tuple(kept.values()),  # type: ignore[arg-type]  # each is one of AnyPart
            findings=tuple(dict.fromkeys(self.findings)),
        )

    def _mentions(self, kept: Mapping[tuple[PartKind, str], Part]) -> None:
        """Say which functions a mention names that are not data functions of the plugin."""

        for part in kept.values():
            if not isinstance(part, MentionPart):
                continue
            for name in dict.fromkeys((part.find, part.describe)):
                if (PartKind.data, name) not in kept:
                    self.findings.append(
                        Finding(
                            code=FindingCode.plugin_part_missing,
                            message=f"The mention `{part.name}` uses `{name}`, which is not in "
                            "`data`.",
                            file=part.file,
                            line=part.line,
                            fix="Add that function to `data`.",
                        )
                    )

    def _sources(self, kept: Mapping[tuple[PartKind, str], Part]) -> None:
        """Say which functions a tab names that are not data functions of the plugin."""

        for part in kept.values():
            if not isinstance(part, TabPart):
                continue
            for name in dict.fromkeys(part.sources.values()):
                if (PartKind.data, name) not in kept:
                    self.findings.append(
                        Finding(
                            code=FindingCode.plugin_part_missing,
                            message=f"The tab `{part.name}` uses `{name}`, which is not in `data`.",
                            file=part.file,
                            line=part.line,
                            fix="Add that function to `data`.",
                        )
                    )

    def _fill_servers(self, kept: dict[tuple[PartKind, str], Part]) -> None:
        """Leave out each MCP server with a ``${NAME}`` that nothing fills, and say so."""

        settings = [part.name for part in kept.values() if isinstance(part, SettingPart)]
        for key, part in [*kept.items()]:
            if not isinstance(part, McpServerPart):
                continue
            if unfilled := undeclared(part.entry, part.secrets, settings):
                message, fix = undeclared_message(part.name, unfilled)
                self.findings.append(
                    Finding(
                        code=FindingCode.plugin_variable_undeclared,
                        message=message,
                        file=part.file,
                        line=part.line,
                        fix=fix,
                    )
                )
                del kept[key]
            elif any(name in settings for name in part.secrets):
                secrets = tuple(name for name in part.secrets if name not in settings)
                kept[key] = part.model_copy(update={"secrets": secrets})

    # --------------------------------------------------------- the files of a package

    def manifest(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """The manifest and its ``ai.iowarp.clio`` object; both empty when they are not valid."""

        if self.source.manifest is None:
            return {}, {}
        try:
            manifest, _ = read_manifest(self.source.root)
            stated = (manifest.get("extensions") or {}).get(NAMESPACE) or {}
            if is_library_manifest(stated):  # clio-coder's dialect: it has none of CLIO's keys
                self.library = stated
                return manifest, {}
            return manifest, clio_extension(manifest, manifest["name"])
        except ManifestError as problem:
            self.findings.append(problem.finding)
            return {}, {}

    def manifest_facts(self, manifest: Mapping[str, Any], ext: Mapping[str, Any]) -> dict[str, Any]:
        """The fields of the declaration the manifest states."""

        parts = manifest_parts(ext, manifest.get("name", ""))
        author = manifest.get("author") or {}
        facts = {
            "title": str(ext.get("title") or "").strip(),
            "version": manifest.get("version", ""),
            "description": manifest.get("description", ""),
            "author": author.get("name") or author.get("email") or author.get("url") or "",
            "license": manifest.get("license", ""),
            "homepage": manifest.get("homepage", ""),
            "keywords": tuple(manifest.get("keywords") or ()),
            "category": str(ext.get("category") or manifest.get("category") or ""),
            "platforms": tuple(ext.get("platforms") or ()),
            "requires": tuple(str(PluginRef.parse(str(ref))) for ref in ext.get("requires") or ()),
            "members": tuple(str(PluginRef.parse(str(ref))) for ref in ext.get("members") or ()),
            "model": dict(ext.get("model") or {}),
            "prefers": dict(ext.get("prefers") or {}),
            "catalogs": tuple(ext.get("catalogs") or ()),
            "network": parts.network,
            "capabilities": parts.capabilities,
            "requirements": parts.requirements,
            "npm_requirements": parts.npm_requirements,
            "runtimes": parts.runtimes,
            "accounts": parts.accounts,
        }
        return {name: value for name, value in facts.items() if value}

    def package_parts(self, manifest: Mapping[str, Any], ext: Mapping[str, Any]) -> Iterator[Part]:
        """The parts of a package's manifest and text files."""

        plugin = manifest.get("name", "")
        root, clio_dir = self.source.root, self.source.root / NAMESPACE
        yield from self._skills(root / "skills")
        if self.library is not None:
            for row in library_skills(root, plugin, self.library)[0]:
                file = self.source.relative(Path(row.path))
                yield SkillPart(
                    name=row.id,
                    description=row.description,
                    path=self.source.relative(Path(row.path).parent),
                    file=file,
                )
        entries, _ = read_mcp_config(root, plugin)
        rows = ext.get("servers") or {}
        for name, entry in entries.items():
            yield McpServerPart(
                name=name,
                entry=entry,
                settings=dict(rows.get(name) or {}),
                secrets=secrets_of(entry),
                file="mcp.json",
            )
        for name, connection in (ext.get("connections") or {}).items():
            yield McpServerPart(
                name=name,
                entry={"type": "clio-connection", "connection": connection},
                settings=dict(rows.get(name) or {}),
                file=MANIFEST_FILE,
            )
        yield from self._hook_commands(plugin)
        for folder in self.source.command_folders:
            yield from self._commands(folder, plugin)
        yield from self._injections(clio_dir / "injections", plugin)
        declared = manifest_parts(ext, plugin)
        views: tuple[TabPart | ViewerPart, ...] = (*declared.tabs, *declared.viewers)
        for view in views:
            self._page_exists(view)
            yield view
        yield from (
            *declared.data,
            *declared.mentions,
            *declared.roles,
            *declared.settings,
            *declared.sign_ins,
        )
        for name, row in (ext.get("kernel_bindings") or {}).items():
            yield KernelBindingPart(
                name=name,
                requires=tuple(row.get("requires") or ()),
                host=str(row.get("host") or ""),
                file=str(row["source"]),
            )

    def package_catalogs(self) -> tuple[str, ...]:
        """The names of the A2UI catalogs a package ships."""

        folder = self.source.root / NAMESPACE / "a2ui"
        return tuple(sorted(path.parent.name for path in folder.glob("*/catalog.json")))

    def _page_exists(self, view: TabPart | ViewerPart) -> None:
        page = view.page
        if not page or view_file(self.source.base, page) is not None:
            return
        outside = (self.source.base / page).is_file()
        code = FindingCode.plugin_path_outside if outside else FindingCode.manifest_invalid
        why = "a link to a file outside the plugin's folder" if outside else ""
        self.findings.append(
            Finding(
                code=code,
                message=f"`{view.name}` shows `{page}`, "
                + (f"which is {why}." if why else "and there is no such file."),
                file=MANIFEST_FILE,
                fix="Put a copy there in place of the link."
                if outside
                else "Correct the path, or put the page there.",
            )
        )

    def _skills(self, folder: Path) -> Iterator[SkillPart]:
        for file in sorted(folder.glob(f"*/{SKILL_FILE}")):
            name, about, problem = read_skill(file)
            if not problem:
                path = self.source.relative(file.parent)
                yield SkillPart(
                    name=name, description=about, path=path, file=self.source.relative(file)
                )

    def _hook_commands(self, plugin: str) -> Iterator[HookPart]:
        from clio_agent.plugins.claude_code import _hooks  # noqa: PLC0415 - reads the loader

        for row in _hooks(self.source.root, plugin)[0]:
            yield hook_command(row, plugin, self.source.root)

    def _commands(self, folder: Path, plugin: str) -> Iterator[CommandPart]:
        from clio_agent.plugins.commands import read_commands  # noqa: PLC0415

        for row in read_commands(folder, plugin)[0]:
            yield CommandPart(
                name=row.id,
                description=row.description,
                aliases=row.aliases,
                file=self.source.relative(Path(row.path)),
            )

    def _injections(self, folder: Path, plugin: str) -> Iterator[ReminderPart]:
        from clio_agent.injections.declarations import read_dir  # noqa: PLC0415

        for row in read_dir(folder, plugin=plugin):
            yield ReminderPart(
                name=row.name.removeprefix(f"{plugin}."),
                title=row.title,
                description=row.description,
                event=row.event,
                text=row.text,
                file=self.source.relative(Path(row.path)),
            )


def hook_command(row: HookRecord, plugin: str, root: Path) -> HookPart:
    """The part of a command of a ``hooks.json``."""

    point = point_of(row.event)
    given = {action.power for action in point.released.values()} & set(point.actions)
    return HookPart(
        name=row.id.removeprefix(f"{plugin}."),
        point=Point(point.point.value),
        powers=tuple(power for power in Power if power.value in given),
        declares_powers=False,
        tool_pattern=row.tools,
        timeout_s=row.timeout_ms / 1000 if row.timeout_ms else None,
        command=tuple(
            text.replace(str(root), "${PLUGIN_ROOT}") for text in (row.command, *row.args)
        ),
        env=row.env,
        file="hooks/hooks.json",
    )


class FolderReader(Reader):
    """A package whose parts are found by the folders they are in."""

    def read(self) -> PluginDeclaration:
        """What the package declares."""

        manifest, ext = self.manifest()
        plugin = manifest.get("name") or id_of_folder(self.source.root.name)
        self.maker = PartMaker(self.modules, plugin)
        self.facts = self.manifest_facts(manifest, ext) if manifest else {}
        if catalogs := (*self.facts.get("catalogs", ()), *self.package_catalogs()):
            self.facts["catalogs"] = catalogs
        kind = str(ext.get("kind") or "plugin")
        own = self.source.root / NAMESPACE / CLASS_FILE
        if own.is_file() and (identity := self.tried(self._identity, own)):
            self._said_twice(identity, manifest, ext)
            identity.pop("id")
            kind = identity.pop("kind", "") or kind
            self.facts |= {name: value for name, value in identity.items() if value}
        self.facts["kind"] = PluginKind(kind)
        written = list(self._python_parts())
        if manifest:
            stated = list(self.package_parts(manifest, ext))
            self.parts.extend(self._without_data(stated, written))
        self.parts.extend(written)
        self.parts.extend(self._subagent_files(plugin))
        return self.declaration(plugin)

    def _without_data(self, stated: list[Part], written: list[Part]) -> Iterator[Part]:
        """``stated`` without the data functions: ``data`` of the manifest lists the names of
        functions in ``ai.iowarp.clio/data/``, and each function is the part."""

        functions = {part.name for part in written if isinstance(part, DataPart)}
        for part in stated:
            if not isinstance(part, DataPart):
                yield part
            elif part.name not in functions:
                folder = f"{NAMESPACE}/{_FOLDER_OF[PartKind.data]}"
                self.findings.append(
                    Finding(
                        code=FindingCode.plugin_part_missing,
                        message=f"`data` lists `{part.name}`, and no function in {folder}/ is it.",
                        file=MANIFEST_FILE,
                        fix=f'Write the function there under @view_data("{part.name}"), or '
                        "take the name out of `data`.",
                    )
                )

    def _said_twice(
        self, identity: Mapping[str, Any], manifest: Mapping[str, Any], ext: Mapping[str, Any]
    ) -> None:
        """What ``plugin.py`` and ``plugin.json`` both state must be the same."""

        stated = {
            "id": manifest.get("name"),
            "version": manifest.get("version"),
            "kind": ext.get("kind"),
            "requires": self.facts.get("requires"),
            "members": self.facts.get("members"),
        }
        for name, there in stated.items():
            here = identity.get(name)
            if name in ("requires", "members"):
                here, there = sorted(here or ()), sorted(there or ())
            elif name == "kind" and there:
                here = here or "plugin"
            if here and there and here != there:
                self.findings.append(
                    Finding(
                        code=FindingCode.manifest_invalid,
                        message=f"plugin.py and {MANIFEST_FILE} state different {name}: "
                        f"{here!r} and {there!r}.",
                        file=f"{NAMESPACE}/{CLASS_FILE}",
                        fix="Give both the same, or state it in one of them.",
                    )
                )

    def _python_parts(self) -> Iterator[Part]:
        found: list[tuple[Any, str]] = [
            (part, folder)
            for folder in PYTHON_FOLDERS
            for path in sorted((self.source.root / NAMESPACE / folder).glob("*.py"))
            if path.name != "__init__.py"
            for part in self.module(path)
        ]
        at_home = {
            (part.kind, part.name): part
            for part, folder in found
            if _FOLDER_OF.get(part.kind) == folder
        }
        for part, folder in found:
            home = at_home.get((part.kind, part.name))
            if home is None:
                self._in_its_folder(part, folder)
            elif home is not part and _FOLDER_OF.get(part.kind) != folder and _same(home, part):
                continue  # the part again where it is used, as a peer in the flow that asks it
            yield part

    def _in_its_folder(self, part: Any, folder: str) -> None:
        wanted = _FOLDER_OF.get(part.kind, "")
        what = f"`{part.name}` is a {_words(part.kind)}"
        self.findings.append(
            Finding(
                code=FindingCode.plugin_part_wrong_kind,
                message=f"{what}, and it is in {NAMESPACE}/{folder}/.",
                file=part.file,
                line=part.line,
                fix=f"Move it to a file in {NAMESPACE}/{wanted}/."
                if wanted
                else f"Write a Plugin class in {SOURCE_FOLDER}/{CLASS_FILE} that lists it.",
            )
        )

    def _subagent_files(self, plugin: str) -> Iterator[SubagentPart]:
        from clio_agent.plugins.subagent_files import read_subagents  # noqa: PLC0415

        folder = self.source.root / NAMESPACE
        for row in read_subagents(folder, plugin)[0]:
            told = row.describe()
            prompt = told.pop("prompt")
            file = prompt.get("file", "")
            yield SubagentPart(
                name=told.pop("id"),
                prompt=prompt.get("text", ""),
                prompt_file=f"{NAMESPACE}/{file}" if file else "",
                plugins=tuple(told.pop("plugins")),
                derive=told.pop("derive") or None,
                effects=told.pop("effects") or None,
                file=f"{NAMESPACE}/subagents/{row.id}.json",
                **told,
            )

    def _identity(self, path: Path) -> dict[str, Any]:
        """What the class or object in a released ``plugin.py`` says: identity, no parts."""

        module = self.modules.load(path)
        found: list[tuple[str, dict[str, Any], Mapping[str, ast.AST]]] = []
        for name, binding in module.bindings.items():
            node = binding.node
            if isinstance(node, ast.ClassDef):
                facts = class_facts(module.lookup(name, node), ("Plugin", "Pack"))
                if facts is None:
                    continue
                for problem in facts.unread.values():
                    raise problem
                values = {key: entry.value for key, entry in facts.fields.items()}
                nodes: Mapping[str, ast.AST] = {
                    key: entry.node for key, entry in facts.fields.items()
                }
                values["kind"] = "pack" if facts.base == "Pack" else values.get("kind", "")
                found.append((name, values, nodes))
            elif isinstance(node, ast.Call):
                made = module.what_is(node)
                if isinstance(made, Made) and made.path in ("Plugin", "Pack"):
                    kind = "pack" if made.path == "Pack" else ""
                    found.append((name, {**made.arguments, "kind": kind}, made.nodes))
        if len(found) != 1:
            raise not_one_class(module, [name for name, _, _ in found])
        _, values, nodes = found[0]
        for key in values:
            if key not in _IDENTITY and not key.startswith("_"):
                known = key in ATTRIBUTES
                raise Unreadable(
                    module.finding(
                        nodes[key],
                        f"`{key}` has no effect in {NAMESPACE}/{CLASS_FILE}."
                        if known
                        else f"`{key}` is not something a plugin can have.",
                        f"Put the class in {SOURCE_FOLDER}/{CLASS_FILE}."
                        if known
                        else near(key, ATTRIBUTES) or "Remove it.",
                        FindingCode.plugin_attribute_unknown,
                    )
                )
        identity = _identity_facts(self.maker, module, values, nodes)
        name = found[0][0]
        made = isinstance(module.bindings[name].node, ast.ClassDef)
        return {"id": str(values.get("id") or (id_from(name) if made else "")), **identity}

    # ------------------------------------------------------------------- one module

    def module(self, path: Path) -> Iterator[Part]:
        """The parts at the top level of the file at ``path``, in order."""

        module = self.tried(self.modules.load, path)
        if module is None:
            return
        for star in module.stars:
            self.findings.append(
                module.finding(
                    star,
                    "`import *` hides which names this file has.",
                    "Import each name that the file uses.",
                )
            )
        used: set[int] = set()
        for name, binding in module.bindings.items():
            node = binding.node
            if name.startswith("_") or not self.tried(self._may_be_part, module, name):
                continue
            used.update(id(part) for part in _makers(node))
            part = self.tried(self._part, module, name, node)
            if part is not None:
                yield part
        self.findings.extend(_unread_makers(module, used))

    def _may_be_part(
        self, module: SourceModule, name: str, seen: tuple[SourceModule, ...] = ()
    ) -> bool:
        """Whether what a name is bound to can be a part: other code is the author's own.

        Raises:
            Unreadable: It is imported from a file that cannot be read.
        """

        binding = module.bindings.get(name)
        node = binding.node if binding else None
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return any(module.part_decorator(decorator) for decorator in node.decorator_list)
        if isinstance(node, ast.Call):
            called = module.what_is(node.func)
            return isinstance(called, Name) and called.path in PART_MAKERS - PART_DECORATORS
        if isinstance(node, ast.ImportFrom) and binding is not None and binding.alias is not None:
            home = module.own_module(node)
            if home is None or home in seen:
                return False
            return self._may_be_part(home, binding.alias.name, (*seen, module))
        return isinstance(node, ast.ClassDef) and made_from(
            Definition(module, node), ("Flow", *PEER_BASES)
        )

    def _part(self, module: SourceModule, name: str, node: ast.AST | None) -> Part | None:
        value = module.lookup(name, node or module.tree)
        if isinstance(value, Made):
            if value.path == "native_tool":
                return self.maker.native_tool(value, name)
            return self.maker.subagent(value, name) if value.path == "Subagent" else None
        if not isinstance(value, Definition):
            return None
        if value.is_class:
            return self.maker.flow(value) or self.maker.peer(value)
        return self.maker.function(value) if decorator_of(value) else None


def id_of_folder(name: str) -> str:
    """An id for a plugin whose own cannot be read, from its file or folder."""

    plain = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64].strip("-")
    return plain or "plugin"


def _identity_facts(
    maker: PartMaker,
    module: SourceModule,
    values: Mapping[str, Any],
    nodes: Mapping[str, ast.AST],
) -> dict[str, Any]:
    """What a released ``plugin.py`` adds to the manifest."""

    facts: dict[str, Any] = {"kind": str(values.get("kind") or "")}
    if isinstance(values.get("version"), str):
        facts["version"] = values["version"]
    for name in ("requires", "members"):
        listed = values.get(name) or ()
        if not isinstance(listed, list | tuple):
            raise module.unreadable(nodes[name], f"`{name}` takes a list.", "")
        facts[name] = tuple(maker.reference(entry, module, nodes[name]) for entry in listed)
    for name in ("model", "prefers"):
        if values.get(name) is not None:
            made = Made(name, module, nodes[name], values, nodes)
            facts[name] = maker.preferences(values[name], made, name)
    return facts


def _makers(node: ast.AST | None) -> Iterator[ast.AST]:
    """What names the maker of a part in a definition at the top of a file."""

    if isinstance(node, ast.Call):
        yield node.func
    elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        for decorator in node.decorator_list:
            yield decorator.func if isinstance(decorator, ast.Call) else decorator


def _unread_makers(module: SourceModule, used: set[int]) -> Iterator[Finding]:
    """Each place that makes a part, or may, and is no plain definition at the top of the file."""

    apart = set(used)
    for statement in module.tree.body:
        if isinstance(statement, ast.Assign):
            apart.add(id(statement.value))  # another name for the maker, which lookups follow
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Attribute):
            apart.add(id(node.value))  # ``hook.deny``
        elif isinstance(node, ast.arg | ast.AnnAssign) and node.annotation is not None:
            apart.update(map(id, ast.walk(node.annotation)))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns is not None:
            apart.update(map(id, ast.walk(node.returns)))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("isinstance", "issubclass"):
                apart.update(id(inner) for argument in node.args for inner in ast.walk(argument))
    for node in ast.walk(module.tree):
        if id(node) in apart or not isinstance(node, ast.Name | ast.Attribute):
            continue
        made = module.what_is(node)
        if isinstance(made, Name) and made.path in PART_MAKERS - {"host_call"}:
            yield module.finding(
                node,
                f"A part is made here with {made.path} where CLIO cannot read it.",
                "Define it at the top level of the file, under a name that does not start with _.",
            )


def not_one_class(module: SourceModule, names: list[str]) -> Unreadable:
    if not names:
        return Unreadable(
            module.finding(
                0,
                f"There is no Plugin class in {module.file}.",
                "Write one that lists the parts: class LabSafety(Plugin): ...",
                FindingCode.plugin_class_missing,
            )
        )
    second = module.bindings.get(names[1])
    return Unreadable(
        module.finding(
            second.line if second else 0,
            f"{module.file} has {len(names)} Plugin classes: {', '.join(names)}.",
            "Keep one. Put each other one in a plugin of its own.",
            FindingCode.plugin_class_several,
        )
    )


__all__ = ["ATTRIBUTES", "FACTS", "FolderReader", "Reader", "id_of_folder", "not_one_class"]
