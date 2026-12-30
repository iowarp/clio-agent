"""Read what a plugin declares from its files, without running any of them.

:class:`PluginClassReader` gives the :class:`PluginDeclaration` of a :class:`PluginSource`:

* of a class, what each of its attributes lists, in the order they are written. The functions
  may be in the class's file or in another file of the plugin's folder;
* of a released package with no class, what is in its folders: each decorated function, flow or
  peer class, and each ``native_tool(...)`` or ``Subagent(...)`` at the top of a file counts as
  listed.

A package's manifest and text files (skills, commands, reminders, MCP servers, hook commands)
are read with the loader's own readers, so what those find wrong is in the loader's
diagnostics. Everything else that cannot be read or used is a :class:`Finding`, and is left out
of the declaration. A name of ``clio`` is told by its import, whatever it is called in the file.
"""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from clio._rules import NAMESPACE, SKILL_FILE, id_from, words_of
from clio.host import LISTED_FOR_DATA, READ_ONLY
from clio.runtime import Platform
from clio.versions import PluginRef, parse_version, valid_plugin_id
from clio_agent.plugins.class_parts import (
    PEER_BASES,
    ClassFacts,
    PartMaker,
    class_facts,
    class_fields,
    decorator_of,
    describe,
    host_parameters,
    made_from,
    summary,
)
from clio_agent.plugins.declaration import (
    Capability,
    FlowPart,
    McpServerPart,
    Part,
    PartKind,
    PeerPart,
    PluginDeclaration,
    PluginKind,
    RuntimeId,
    SkillPart,
    TabPart,
    ViewerPart,
)
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode
from clio_agent.plugins.manifest import read_mcp_config
from clio_agent.plugins.package_reader import (
    ATTRIBUTES,
    FACTS,
    FolderReader,
    Reader,
    id_of_folder,
    not_one_class,
)
from clio_agent.plugins.source import (
    CLASS_FILE,
    PYTHON_FOLDERS,
    SOURCE_FOLDER,
    PluginSource,
    SourceForm,
)
from clio_agent.plugins.source_values import (
    Definition,
    Made,
    Modules,
    SourceModule,
    Unreadable,
    near,
)

#: Each attribute that lists parts: the kind it lists, and what an entry is.
_LISTS: Mapping[str, tuple[PartKind, str]] = {
    "tools": (PartKind.tool, "a function with @tool"),
    "hooks": (PartKind.hook, "a function with @hook"),
    "commands": (PartKind.command, "a function with @command"),
    "data": (PartKind.data, "a function with @view_data"),
    "skills": (PartKind.skill, 'Skill.dir("skills/report") or Skill.text(...)'),
    "reminders": (PartKind.reminder, "Reminder(...)"),
    "subagents": (PartKind.subagent, "Subagent(...)"),
    "flows": (PartKind.flow, "a Flow class"),
    "peers": (PartKind.peer, "a class made from AcpExternalAgent or A2aExternalAgent"),
    "mcp": (PartKind.mcp_server, "McpServer.http(...) or McpServer.stdio(...)"),
    "tabs": (PartKind.tab, "Tab(...)"),
    "viewers": (PartKind.viewer, "Viewer(...)"),
    "settings": (PartKind.setting, "Setting(...)"),
    "sign_ins": (PartKind.sign_in, "SignIn(...)"),
}
_LIST_OF = {kind: name for name, (kind, _) in _LISTS.items()} | {PartKind.role: "roles"}
#: The kind of part each decorator makes.
_DECORATED = {
    "tool": PartKind.tool,
    "hook": PartKind.hook,
    "command": PartKind.command,
    "view_data": PartKind.data,
}


class PluginClassReader:
    """Reads plugins. It keeps nothing between two reads."""

    def __init__(self, *, any_marketplace_name: bool = False) -> None:
        """Make a reader.

        Args:
            any_marketplace_name: Take a plugin or tool that ``clio.marketplace.default`` does
                not have as it is written. Only what generates that module needs this.
        """

        self._any_name = any_marketplace_name

    def read(self, source: PluginSource) -> PluginDeclaration:
        """What the plugin declares, with what is wrong with it."""

        modules = Modules(source, any_marketplace_name=self._any_name)
        if source.form is SourceForm.released:
            return FolderReader(source, modules).read()
        return _Class(source, modules).read()

    def module(self, source: PluginSource, relative: str) -> tuple[list[Part], list[Finding]]:
        """The parts one Python file makes, whether or not anything lists them.

        Args:
            source: The plugin.
            relative: The file, from the plugin's root.
        """

        released = FolderReader(source, Modules(source, any_marketplace_name=self._any_name))
        parts = list(released.module(source.root / relative))
        return parts, released.findings

    def peers(self, source: PluginSource) -> list[ClassFacts]:
        """The peer classes the plugin declares, as their files state them.

        Raises:
            Unreadable: One of them cannot be read.
        """

        reader = FolderReader(source, Modules(source, any_marketplace_name=self._any_name))
        found = []
        for part in self.read(source).of(PeerPart):
            module = reader.modules.load(source.locate(part.file))
            facts = class_facts(module.lookup(part.attr, module.tree), PEER_BASES)
            assert facts is not None
            found.append(facts)
        return found


def read_flows(path: Path, relative: str) -> tuple[FlowPart, ...] | None:
    """The flows the module at ``path`` declares; ``None`` when it cannot be read.

    Args:
        path: The file.
        relative: Its path in ``ai.iowarp.clio/``.
    """

    root = path.resolve().parents[len(Path(relative).parts)]
    source = PluginSource(root, SourceForm.released)
    parts, findings = PluginClassReader().module(source, f"{NAMESPACE}/{relative}")
    if findings:
        return None
    return tuple(part for part in parts if isinstance(part, FlowPart))


class _Class(Reader):
    """A plugin with a ``Plugin`` class."""

    def __init__(self, source: PluginSource, modules: Modules) -> None:
        super().__init__(source, modules)
        #: The decorated functions, flows and peers a list names.
        self.listed: set[int] = set()
        #: What each part was made from, for the rule that some need a file of their own.
        self.made_from: list[tuple[Part, Definition]] = []
        #: The plugins that bring the marketplace peers it lists.
        self.brought: set[str] = set()
        #: The attributes that cannot be read.
        self.unread: set[str] = set()

    def read(self) -> PluginDeclaration:
        """What the class and the files around it declare."""

        manifest, ext = self.manifest()
        written = self.source.name.removesuffix(".py") if self.source.name else ""
        fallback = manifest.get("name") or id_of_folder(written or self.source.root.name)
        module = self.tried(self.modules.load, self.source.base / self.source.class_file)
        facts = self.tried(self._the_class, module) if module else None
        plugin = fallback
        if facts is not None:
            plugin = self._id(facts) or fallback
            self.maker = PartMaker(self.modules, plugin)
            self._attributes(facts)
            requires = self.facts.get("requires", ())
            have = {PluginRef.parse(ref).id for ref in requires}
            more = sorted(ref for ref in self.brought if PluginRef.parse(ref).id not in have)
            self.facts["requires"] = (*requires, *more)
            self._views()
            self.facts["kind"] = PluginKind.pack if facts.base == "Pack" else PluginKind.plugin
            self._forgotten(facts)
            self._own_modules()
            self._capabilities()
        if self.source.form is not SourceForm.file:
            self._unusable_files(plugin)
            self._merge(plugin, facts, manifest, ext)
        if self.source.form is SourceForm.folder:
            self._ignored_files()
        return self.declaration(plugin)

    # -------------------------------------------------------------------- the class

    def _the_class(self, module: SourceModule) -> ClassFacts:
        for star in module.stars:
            self.findings.append(
                module.finding(
                    star,
                    "`import *` hides which names this file has.",
                    "Import each name that the file uses.",
                )
            )
        found = _plugin_classes(module)
        if len(found) != 1:
            raise not_one_class(module, [definition.name for definition in found])
        facts = class_facts(found[0], ("Plugin", "Pack"))
        assert facts is not None
        for name, problem in facts.unread.items():
            self.unread.add(name)
            if name in ATTRIBUTES or name == "members":
                self.findings.extend(problem.findings)
        return facts

    def _id(self, facts: ClassFacts) -> str:
        written = self.tried(facts.text, "id") if "id" not in facts.unread else ""
        plugin = written or id_from(facts.definition.name)
        if plugin and valid_plugin_id(plugin):
            return plugin
        module = facts.definition.module
        node = facts.fields["id"].node if written else facts.definition.node
        self.findings.append(
            module.finding(
                node,
                "This plugin has no id that can be used.",
                'Write id = "..." in lowercase letters, digits and single hyphens, at most 64.',
            )
        )
        return ""

    def _attributes(self, facts: ClassFacts) -> None:
        """Read each attribute, in the order of the class."""

        module = facts.definition.module
        known = ATTRIBUTES | {"members"} if facts.base == "Pack" else ATTRIBUTES
        assigned, _ = class_fields(facts.definition)
        names = [*assigned, *(n for n in _functions(facts.definition) if n not in assigned)]
        for name in names:
            if name not in known and not name.startswith("_"):
                node: ast.AST = assigned.get(name) or _functions(facts.definition)[name]
                self.findings.append(
                    module.finding(
                        node,
                        f"`{name}` is not something a plugin can have.",
                        near(name, known)
                        or "Remove it, or start its name with _ if it is your own.",
                        FindingCode.plugin_attribute_unknown,
                    )
                )
        about = summary(facts.doc)
        self.facts["description"] = about
        self.facts["title"] = words_of(facts.definition.name)
        for name, node in assigned.items():
            if name not in known or name == "id":
                continue
            if name in _LISTS or name == "roles":
                self._list(facts, name, node)
            elif name in facts.fields and facts.fields[name].value is not None:
                self.tried(self._fact, facts, name)

    def _fact(self, facts: ClassFacts, name: str) -> None:
        """An attribute that is no part."""

        module, entry = facts.definition.module, facts.fields[name]
        value, node = entry.value, entry.node
        if name == "instructions":
            self.facts[name] = textwrap.dedent(facts.text(name)).strip()
        elif name in FACTS:
            text = facts.text(name).strip()
            if name == "version" and text:
                try:
                    parse_version(text)
                except ValueError:
                    raise module.unreadable(
                        node, "This is not a version.", 'Write one such as "1.0.0".'
                    ) from None
            self.facts[name] = text
        elif name in ("model", "prefers"):
            made = Made(name, module, node, {name: value}, {name: node})
            self.facts[name] = self.maker.preferences(value, made, name)
        else:
            self.facts[name] = self._entries(module, name, value, node)

    def _entries(
        self, module: SourceModule, name: str, value: Any, node: ast.AST
    ) -> tuple[Any, ...]:
        """The entries of a list that holds no parts, without the ones that are not right."""

        if not isinstance(value, list | tuple):
            raise module.unreadable(node, f"`{name}` takes a list.", f"Write {name} = [...].")
        kept: list[Any] = []
        nodes = node.elts if isinstance(node, ast.List | ast.Tuple) else [node] * len(value)
        for entry, at in zip(value, nodes, strict=True):
            read = self.tried(self._entry, module, name, entry, at)
            if read is None:
                continue
            if read in kept:
                self.findings.append(
                    module.finding(at, f"`{name}` names one twice.", "Remove one of them.")
                )
            else:
                kept.append(read)
        return tuple(kept)

    def _entry(self, module: SourceModule, name: str, entry: Any, node: ast.AST) -> Any:
        if name in ("requires", "members"):
            return self.maker.reference(entry, module, node)
        if name == "capabilities":
            return self.maker.word(name, entry, Capability, module, node)
        if name == "runtimes":
            return self.maker.word(name, entry, RuntimeId, module, node)
        if name == "platforms":
            return self.maker.word(name, entry, Platform, module, node).value
        if not isinstance(entry, str) or not entry.strip():
            raise module.unreadable(
                node, f"`{name}` takes text, not {describe(entry)}.", 'Write it as "...".'
            )
        if name == "catalogs":
            return self._catalog(module, str(entry), node)
        if name in ("network", "requirements"):
            checked = self.maker.checked({name: [str(entry)]}, module, node)
            return getattr(checked, name)[0]
        return str(entry)

    def _catalog(self, module: SourceModule, written: str, node: ast.AST) -> str:
        from clio_agent.gact.a2ui_catalogs.builtin import load_builtin_catalogs  # noqa: PLC0415

        known = {name for row in load_builtin_catalogs() for name in (row.name, row.catalog_id)}
        if written in known:
            return written
        if not (self.maker.path(written, module, node) / "catalog.json").is_file():
            raise module.missing(
                node,
                f"There is no catalog.json in `{written}`.",
                "Write the path of the folder that holds it, or the name of a catalog of CLIO's.",
            )
        return written

    # ------------------------------------------------------------------- the lists

    def _list(self, facts: ClassFacts, name: str, node: ast.AST) -> None:
        """An attribute that lists parts. What is wrong with an entry leaves out that one."""

        module = facts.definition.module
        written = node.elts if isinstance(node, ast.List | ast.Tuple) else []
        if name in facts.unread:
            # One entry that cannot be read does not hide the others, nor their mistakes.
            entries = [(module.what_is(item), item) for item in written]
            for value, at in entries:
                if value is not None:
                    self._add(name, value, module, at)
            return
        value = facts.fields[name].value
        if value is None:
            return
        if name == "roles":
            for key, role in value.items() if isinstance(value, dict) else [(None, value)]:
                if part := self.tried(self.maker.role, key, role, module, node):
                    self.parts.append(part)
            return
        if not isinstance(value, list | tuple):
            self.unread.add(name)
            wanted = _LISTS[name][1]
            self.findings.append(
                module.finding(
                    node,
                    f"`{name}` takes a list.",
                    f"Write {name} = [...]. Each entry is {wanted}.",
                )
            )
            return
        for index, entry in enumerate(value):
            self._add(name, entry, module, written[index] if written else node)

    def _add(self, name: str, value: Any, module: SourceModule, node: ast.AST) -> None:
        part = self.tried(self._listed, name, value, module, node)
        if part is not None:
            self.parts.append(part)
            if isinstance(value, Definition):
                self.made_from.append((part, value))

    def _listed(self, name: str, value: Any, module: SourceModule, node: ast.AST) -> Part | None:
        """The part an entry of the list ``name`` is.

        Raises:
            Unreadable: It is another kind of part, or none.
        """

        kind, wanted = _LISTS[name]
        if isinstance(value, Definition):
            self.listed.add(id(value.node))
            if value.is_class:
                make = {PartKind.flow: self.maker.flow, PartKind.peer: self.maker.peer}.get(kind)
                if make is not None and (made := make(value)) is not None:
                    return made
            else:
                is_a = _DECORATED.get(decorator_of(value))
                if is_a is kind:
                    return self.maker.function(value)
                if is_a is not None:
                    raise self._wrong(
                        module,
                        node,
                        f"`{value.name}` is a {is_a.value}, and `{name}` lists others.",
                        f"List it in {_LIST_OF[is_a]}.",
                    )
                for decorator in value.node.decorator_list:
                    # One behind a name that cannot be followed says so itself.
                    value.module.value(
                        decorator.func if isinstance(decorator, ast.Call) else decorator
                    )
                raise self._wrong(
                    module,
                    node,
                    f"`{value.name}` is a function with no decorator of clio.",
                    f"`{name}` lists {wanted}. Write the decorator above the function.",
                )
        elif isinstance(value, Made):
            if (part := self._made(kind, value)) is not None:
                return part
        elif kind is PartKind.peer and (brings := getattr(value, "plugins", None)):
            # A peer of a marketplace: its plugin brings it.
            refs = {str(getattr(ref, "ref", ref)) for ref in brings}
            self.brought.update(refs)
            return None
        raise self._wrong(
            module,
            node,
            f"`{name}` holds {_shown(value)}, which it does not list.",
            f"Each entry is {wanted}.",
        )

    def _made(self, kind: PartKind, value: Made) -> Part | None:
        makers: Mapping[tuple[PartKind, str], Callable[[Made], Part]] = {
            (PartKind.tool, "native_tool"): self.maker.native_tool,
            (PartKind.skill, "Skill"): self.maker.skill,
            (PartKind.skill, "Skill.dir"): self.maker.skill,
            (PartKind.skill, "Skill.text"): self.maker.skill,
            (PartKind.reminder, "Reminder"): self.maker.reminder,
            (PartKind.subagent, "Subagent"): self.maker.subagent,
            (PartKind.mcp_server, "McpServer.http"): self.maker.server,
            (PartKind.mcp_server, "McpServer.stdio"): self.maker.server,
            (PartKind.tab, "Tab"): self.maker.view,
            (PartKind.viewer, "Viewer"): self.maker.view,
            (PartKind.setting, "Setting"): self.maker.view,
            (PartKind.sign_in, "SignIn"): self.maker.view,
        }
        make = makers.get((kind, value.path))
        return make(value) if make else None

    @staticmethod
    def _wrong(module: SourceModule, node: ast.AST, message: str, fix: str) -> Unreadable:
        return Unreadable(module.finding(node, message, fix, FindingCode.plugin_part_wrong_kind))

    # ----------------------------------------------------------- the rest of the files

    def _files(self) -> list[SourceModule]:
        """The class's file, the Python files beside it and those they import."""

        base = self.source.base
        first = self.modules.load(base / self.source.class_file)
        waiting = [first]
        if self.source.form is not SourceForm.file:
            for path in sorted(base.glob("*.py")):
                if module := self.tried(self.modules.load, path):
                    waiting.append(module)
        seen: list[SourceModule] = []
        while waiting:
            module = waiting.pop(0)
            if module in seen:
                continue
            seen.append(module)
            for node in ast.walk(module.tree):
                if isinstance(node, ast.ImportFrom) and node.level:
                    if found := self.tried(module.own_module, node):
                        waiting.append(found)
        return seen

    def _forgotten(self, facts: ClassFacts) -> None:
        """A decorated function no list names, and a second ``Plugin`` class."""

        for module in self._files():
            if module is not facts.definition.module and (others := _plugin_classes(module)):
                self.findings.append(
                    module.finding(
                        others[0].node,
                        f"`{others[0].name}` is a second Plugin class of this plugin.",
                        "Keep one. Put the other in a plugin of its own.",
                        FindingCode.plugin_class_several,
                    )
                )
            top = {id(node) for node in module.tree.body}
            for node in ast.walk(module.tree):
                if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                kind = decorator_of(Definition(module, node))
                if not kind or kind == "host_call" or id(node) in self.listed:
                    continue
                name = _LIST_OF[_DECORATED[kind]]
                if name in self.unread:
                    continue  # it may be listed: what is wrong there is said already
                self.findings.append(
                    module.finding(
                        node,
                        f"`{node.name}` has @{kind}, and `{facts.definition.name}` does not "
                        "list it."
                        if id(node) in top
                        else f"`{node.name}` has @{kind} inside another statement, where a list "
                        "cannot name it.",
                        f"Add it: {name} = [{node.name}]."
                        if id(node) in top
                        else f"Move it to the top level of the file, and add it to {name}.",
                        FindingCode.plugin_part_not_listed,
                    )
                )

    def _views(self) -> None:
        """One id for each tab and viewer, and one page in the left bar."""

        seen: dict[str, Part] = {}
        pages = 0
        for part in self.parts:
            if not isinstance(part, TabPart | ViewerPart):
                continue
            pages += isinstance(part, TabPart) and part.navigation
            other = seen.setdefault(part.name, part)
            problem = ""
            if type(other) is not type(part):
                problem = f"A tab and a viewer have the id `{part.name}`."
            elif pages > 1 and isinstance(part, TabPart) and part.navigation:
                problem = "This is a second page for the left bar, and a plugin has one."
            if problem:
                self.findings.append(
                    Finding(
                        code=FindingCode.plugin_not_readable,
                        message=problem,
                        file=part.file,
                        line=part.line,
                        fix="Give it another id." if "id" in problem else "Remove navigation=True.",
                    )
                )

    def _own_modules(self) -> None:
        """A flow, a launcher and an ``@host_call`` function run in the server: alone in a file."""

        server: dict[str, tuple[str, SourceModule, int]] = {}
        others: dict[str, str] = {self.source.class_file: "the Plugin class"}
        for part, definition in self.made_from:
            module = definition.module
            if isinstance(part, FlowPart):
                server[module.file] = (f"The flow `{definition.name}`", module, part.line)
            else:
                others.setdefault(module.file, f"`{definition.name}`")
            launcher = getattr(part, "launcher", "").partition(":")[0]
            if launcher.endswith(".py"):
                own = self.tried(self.modules.load, self.modules.top / launcher)
                if own is not None:
                    server[own.file] = (f"The launcher of `{definition.name}`", own, 0)
        for module in self.modules.loaded:
            for node in module.tree.body:
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    if decorator_of(Definition(module, node)) == "host_call":
                        server[module.file] = (f"`{node.name}`", module, node.lineno)
        packages = self._packages()
        for file, (what, module, line) in server.items():
            why = ""
            if file in others:
                why = f"it is in the file of {others[file]}"
            elif found := self._imports(module, packages):
                why = f"its file imports `{found[0]}`, a package only the plugin has"
                module, line = found[1], found[2]
            if why:
                self.findings.append(
                    module.finding(
                        line,
                        f"{what} runs in CLIO's server, and {why}.",
                        "Move it to a file of its own beside plugin.py that imports only what "
                        "CLIO has.",
                        FindingCode.part_needs_own_module,
                    )
                )

    def _packages(self) -> frozenset[str]:
        names = {Requirement(text).name for text in self.facts.get("requirements", ())}
        return frozenset(canonicalize_name(name) for name in names)

    def _imports(
        self, module: SourceModule, packages: frozenset[str], seen: tuple[SourceModule, ...] = ()
    ) -> tuple[str, SourceModule, int] | None:
        """The first of ``packages`` that ``module``, or what it imports of the plugin, imports."""

        for node in ast.walk(module.tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level:
                own = self.tried(module.own_module, node)
                if own is not None and own is not module and own not in seen:
                    if found := self._imports(own, packages, (*seen, module)):
                        return found
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                top = name.partition(".")[0]
                if canonicalize_name(top) in packages:
                    return top, module, getattr(node, "lineno", 0)
        return None

    def _capabilities(self) -> None:
        """What the code uses of its ``PluginHost`` and the class does not list."""

        if "capabilities" in self.unread:
            return
        listed = set(self.facts.get("capabilities", ()))
        told: set[tuple[str, bool]] = set()
        for module in self.modules.loaded:
            for function in ast.walk(module.tree):
                if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                reads = decorator_of(Definition(module, function)) == "view_data"
                allowed = listed | (READ_ONLY.keys() - LISTED_FOR_DATA if reads else set())
                hosts = host_parameters(module, function)
                for node in ast.walk(function):
                    if (
                        isinstance(node, ast.Attribute)
                        and isinstance(node.value, ast.Name)
                        and node.value.id in hosts
                        and node.attr in Capability.__members__
                        and node.attr not in allowed
                        and (node.attr, reads) not in told
                    ):
                        told.add((node.attr, reads))
                        self.findings.append(
                            module.finding(
                                node,
                                f"`{function.name}` uses {node.value.id}.{node.attr}, which "
                                "the plugin does not list.",
                                f"Add Capability.{node.attr} to capabilities on the class.",
                                FindingCode.capability_not_listed,
                            )
                        )

    # ----------------------------------------------------------- the files around it

    def _merge(
        self,
        plugin: str,
        facts: ClassFacts | None,
        manifest: Mapping[str, Any],
        ext: Mapping[str, Any],
    ) -> None:
        """Add what only the manifest and the files beside the class say. The class comes first.

        A folder needs no manifest for its ``skills/``, ``commands/``, ``hooks/hooks.json`` and
        ``mcp.json`` to count. The person wrote both sides there, so what is in both is a
        mistake. In a package the manifest was made from the class (``manifest_out_of_date``
        when it is another). A class that lists skills lists all of a folder's.
        """

        by_hand = self.source.form is SourceForm.folder
        stated = set(self.facts) if facts is not None else set()
        if facts is not None:
            stated -= {"title"} if "title" not in facts.fields else set()
            stated -= {"description"} if not facts.doc else set()
        if by_hand and facts is not None and manifest and manifest["name"] != plugin:
            self._both("name", f"`name` is {manifest['name']!r}, and the class is {plugin!r}.")
        for name, value in self.manifest_facts(manifest, ext).items():
            if name not in stated or not self.facts.get(name):
                self.facts[name] = value
            elif by_hand:
                self._both(name, f"`{name}` is in the class and in {MANIFEST_FILE}.")
        if catalogs := () if by_hand else self.package_catalogs():
            own = [Path(name).name for name in self.facts.get("catalogs", ())]
            more = tuple(name for name in catalogs if name not in own)
            self.facts["catalogs"] = (*self.facts.get("catalogs", ()), *more)
        rows = ext.get("servers") or {}
        self.parts = [
            part.model_copy(update={"settings": {**part.settings, **rows[part.name]}})
            if isinstance(part, McpServerPart) and part.name in rows
            else part
            for part in self.parts
        ]
        have = {(part.kind, part.name) for part in self.parts}  # type: ignore[attr-defined]
        listed = "skills" in self.unread or (facts is not None and "skills" in facts.fields)
        for part in self.package_parts(manifest, ext):
            if by_hand and listed and isinstance(part, SkillPart):
                continue  # _ignored_files says which one the class does not list
            if (part.kind, part.name) not in have:  # type: ignore[attr-defined]
                self.parts.append(part)
                if not by_hand:  # a package has a command in up to three places
                    have.add((part.kind, part.name))  # type: ignore[attr-defined]
            elif by_hand:
                list_name = _LIST_OF[part.kind]  # type: ignore[attr-defined]
                message = f"`{part.name}` is in the class and in {part.file}."
                self._both(list_name, message, part.file)
        if not by_hand:
            self._released_folders()

    def command_folders(self) -> tuple[Path, ...]:
        """``commands/`` too: another host reads it, so an author may write it."""

        starts = (self.source.base, self.source.root / NAMESPACE, self.source.root)
        return tuple(dict.fromkeys(start / "commands" for start in starts))

    def _unusable_files(self, plugin: str) -> None:
        """What is wrong with the files beside the class, where nobody could use them."""

        from clio_agent.plugins.claude_code import _hooks  # noqa: PLC0415 - reads the loader
        from clio_agent.plugins.commands import read_commands  # noqa: PLC0415

        root = self.source.root
        rows = [("mcp.json", row) for row in read_mcp_config(root, plugin)[1]]
        rows += [
            ("hooks/hooks.json", row) for row in _hooks(root, plugin)[1] if row.severity == "error"
        ]
        for folder in self.command_folders():
            name = self.source.relative(folder)
            rows += [(name, row) for row in read_commands(folder, plugin)[1]]
        self.findings.extend(
            Finding(
                code=FindingCode.manifest_invalid,
                message=f"{row.message.removesuffix('.')}.",
                file=file,
                fix="Correct it, or remove it.",
            )
            for file, row in rows
        )

    def _both(self, name: str, message: str, file: str = MANIFEST_FILE) -> None:
        self.findings.append(
            Finding(
                code=FindingCode.manifest_invalid,
                message=message,
                file=file,
                fix=f"Say it in one of the two. The class is the place for {name}."
                if name != "name"
                else "Give both the same id.",
            )
        )

    def _released_folders(self) -> None:
        """A package with a class has no Python parts outside it."""

        for folder in PYTHON_FOLDERS:
            for path in sorted((self.source.root / NAMESPACE / folder).glob("*.py")):
                if path.name != "__init__.py":
                    self._not_listed(path, f"Move it into {SOURCE_FOLDER}/, and list its parts.")

    def _ignored_files(self) -> None:
        """A skill folder no list names, and the folders of a released package."""

        have = {self.source.locate(part.path) for part in self._skill_folders()}
        for file in sorted((self.source.root / "skills").glob(f"*/{SKILL_FILE}")):
            if file.parent not in have and "skills" not in self.unread:
                written = self.source.relative(file.parent)
                self._not_listed(file, f'Add it: skills = [Skill.dir("{written}")].')
        for folder in PYTHON_FOLDERS:
            for path in sorted((self.source.root / NAMESPACE / folder).glob("*.py")):
                self._not_listed(path, f"Move it beside {CLASS_FILE}, and list its parts.")

    def _skill_folders(self) -> list[SkillPart]:
        return [part for part in self.parts if isinstance(part, SkillPart) and part.path]

    def _not_listed(self, path: Path, fix: str) -> None:
        file = self.source.relative(path)
        self.findings.append(
            Finding(
                code=FindingCode.plugin_part_not_listed,
                message=f"The class does not list what is in {file}, so CLIO does not use it.",
                file=file,
                fix=fix,
            )
        )


# --------------------------------------------------------------------------- small rules


def _shown(value: Any) -> str:
    return "nothing (None)" if value is None else describe(value)


def _functions(definition: Definition) -> dict[str, ast.stmt]:
    """The methods and classes in the body of a class."""

    return {
        node.name: node
        for node in definition.node.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    }


def _plugin_classes(module: SourceModule) -> list[Definition]:
    """Every class of the file made from ``Plugin`` or ``Pack``, wherever it is."""

    return [
        Definition(module, node)
        for node in ast.walk(module.tree)
        if isinstance(node, ast.ClassDef)
        and made_from(Definition(module, node), ("Plugin", "Pack"))
    ]


__all__ = ["ATTRIBUTES", "PluginClassReader", "read_flows"]
