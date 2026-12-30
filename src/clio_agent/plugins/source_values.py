"""The values a plugin's Python file states, read from its syntax tree. Nothing is run.

:class:`Modules` parses the files of one plugin, and :meth:`SourceModule.value` gives what an
expression is, when the file says so plainly:

* a literal, or an f-string made of these;
* a name the file binds once, at its top level, to one of these, a function or a class;
* a call to one of ``clio``'s own types (:data:`SIGNATURES`), which gives a :class:`Made`;
* a name of ``clio`` or of a marketplace module: a fixed word becomes the member of its enum,
  a marketplace's plugin or tool the object ``clio.marketplace`` has for it;
* any of these from another module of the plugin's own folder.

Anything else raises :class:`Unreadable`, whose findings say where and what to write. It is
never guessed and never imported. A message names no value of the file, because a value may be
a key.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import importlib
import importlib.util
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, Final

from clio._rules import NAMESPACE
from clio.marketplace.objects import MarketplacePlugin, Names, ToolRef
from clio.mcp_server import PluginData, PluginPath, PluginRoot
from clio_agent.plugins import declaration as words
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.source import PluginSource, SourceForm

#: The parameters of what ``clio`` offers, in order; ``*`` starts those given by name only.
SIGNATURES: Final[Mapping[str, str]] = {
    # decorators
    "tool": "* name description title read_only defer callers permission timeout replaces",
    "hook": "event * id before after tools fail_closed title may timeout purposes shows",
    "command": "name * title arguments",
    "view_data": "name",
    "host_call": "name",
    # parts and what they are made of
    "native_tool": "name * title defer callers permission",
    "Skill": "folder",
    "Skill.dir": "path",
    "Skill.text": "name description text",
    "Reminder": "name event text",
    "Role": "description * title prefers kind",
    "Setting": "name title default * description",
    "Subagent": (
        "id prompt plugins description tools prefers flow max_iters structured_outputs internal "
        "derive effects"
    ),
    "PromptFile": "path",
    "McpServer.stdio": "name command args * env files tools optional start_timeout timeout",
    "McpServer.http": "name url * headers transport tools optional start_timeout timeout",
    "Tab": "id * title titles icon page resource server navigation",
    "Viewer": "id * title titles icon files companions page edits default",
    "Secret": "value",
    "Secret.env": "name",
    "Secret.vault": "name",
    "Secret.file": "path",
    "Requires": "tool_calling vision context_tokens output_tokens",
    "Prefers": "model provider effort role",
    # a released plugin.py may make its declaration instead of defining a class
    "Plugin": "id * version requires model prefers",
    "Pack": "id members * version requires",
}
#: The decorators that make a function a part.
PART_DECORATORS = frozenset({"tool", "hook", "command", "view_data", "host_call"})
#: Everything a call of which, or a decorator, makes a part of its own.
PART_MAKERS = PART_DECORATORS | {"native_tool", "Subagent"}


class Platform(StrEnum):
    """The systems a plugin can name (``clio.Platform``)."""

    linux = "linux"
    darwin = "darwin"
    windows = "windows"


#: Fixed words the server has its own copy of, by their name in ``clio``.
_WORDS: Final[Mapping[str, type[StrEnum]]] = {
    "On": words.Point,
    "Power": words.Power,
    "Shows": words.Shows,
    "Capability": words.Capability,
    "Runtime": words.RuntimeId,
    "RoleKind": words.RoleKind,
    "PeerProtocol": words.PeerProtocol,
    "Platform": Platform,
}
_WORD_NAMES = {enum: name for name, enum in _WORDS.items()}
_PATHS = {"PluginRoot": PluginRoot, "PluginData": PluginData}
_MARKETPLACE = "clio.marketplace"
#: The names this SDK had before ``clio``.
_EARLIER = "clio_agent.sdk"
#: What changes a list, a set or a mapping in place.
_CHANGERS = frozenset(
    {"append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse", "add", "discard"}
    | {"update", "setdefault", "popitem", "__setitem__", "__delitem__"}
)
_WRITE_OUT = "Write the value itself, or a name this file sets once."


class Unreadable(ValueError):
    """An expression that cannot be read without running the file."""

    def __init__(self, *findings: Finding) -> None:
        super().__init__("; ".join(finding.message for finding in findings))
        self.findings = findings


@dataclass(frozen=True)
class Name:
    """Something of ``clio`` that is no value by itself: ``tool``, ``McpServer.http``."""

    path: str


@dataclass(frozen=True)
class Outside:
    """Something from a package that is neither ``clio`` nor the plugin's own."""

    module: str


@dataclass(frozen=True)
class _Module:
    """A module of ``clio``."""

    path: str


@dataclass(frozen=True, eq=False)
class Definition:
    """A function or a class at the top of a file."""

    module: SourceModule
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef

    @property
    def name(self) -> str:
        """Its name."""

        return self.node.name

    @property
    def is_class(self) -> bool:
        """It is a class."""

        return isinstance(self.node, ast.ClassDef)


@dataclass(frozen=True, eq=False)
class Made:
    """A call to one of ``clio``'s types: which, with what, and where."""

    path: str
    module: SourceModule
    node: ast.AST
    arguments: Mapping[str, Any] = field(default_factory=dict)
    #: Where each argument is written.
    nodes: Mapping[str, ast.AST] = field(default_factory=dict)

    @property
    def line(self) -> int:
        """Its line."""

        return getattr(self.node, "lineno", 0)


@dataclass
class _Binding:
    """What binds a name at the top of a file."""

    #: An import, a definition or the value assigned; ``None`` for a name bound another way.
    node: ast.AST | None
    line: int
    alias: ast.alias | None = None
    #: It is at the top level itself, not in an ``if``, ``try``, ``with`` or loop.
    top: bool = True
    count: int = 1


class Modules:
    """The Python files of one plugin, each parsed once."""

    def __init__(self, source: PluginSource, *, any_marketplace_name: bool = False) -> None:
        """Read the files of ``source``.

        Args:
            source: The plugin.
            any_marketplace_name: Take a plugin or tool this CLIO's marketplace module does not
                have as written. For what makes that module.
        """

        self.source = source
        self.any_marketplace_name = any_marketplace_name
        #: Where a relative import may reach: a released package's parts live a folder down.
        self.top = source.root / NAMESPACE if source.form is SourceForm.released else source.base
        self._loaded: dict[Path, SourceModule] = {}

    def load(self, path: Path) -> SourceModule:
        """The module at ``path``.

        Raises:
            Unreadable: It is not a Python file that can be parsed.
        """

        path = path.absolute()
        if path not in self._loaded:
            self._loaded[path] = SourceModule(self, path)
        return self._loaded[path]

    @property
    def loaded(self) -> tuple[SourceModule, ...]:
        """The modules read so far."""

        return tuple(self._loaded.values())


class SourceModule:
    """One parsed file."""

    def __init__(self, modules: Modules, path: Path) -> None:
        self.modules = modules
        self.path = path
        self.file = modules.source.relative(path)
        try:
            self.tree = ast.parse(path.read_bytes(), filename=self.file)
        except SyntaxError as exc:
            raise Unreadable(
                Finding(
                    code=FindingCode.plugin_not_readable,
                    message=f"Python cannot read this file: {exc.msg}.",
                    file=self.file,
                    line=exc.lineno or 0,
                    fix="Correct the line. The mistake may be on the line above it.",
                )
            ) from None
        except (OSError, ValueError, RecursionError) as exc:
            reason = getattr(exc, "strerror", None) or "it is not a Python file"
            raise Unreadable(
                Finding(
                    code=FindingCode.plugin_not_readable,
                    message=f"{self.file} cannot be read: {reason}.",
                    file=self.file,
                    fix="Save it as Python text in UTF-8.",
                )
            ) from None
        self.bindings: dict[str, _Binding] = {}
        #: The lines of ``from x import *``.
        self.stars: list[ast.ImportFrom] = []
        #: The names whose value is changed after it was made, with the line.
        self.changed: dict[str, int] = {}
        self._reading: set[str] = set()
        for statement in self.tree.body:
            self._bind(statement, top=True)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Global):
                for name in node.names:
                    self._add(name, None, node.lineno)
        for name, line in _changes(self.tree):
            self.changed[name] = min(line, self.changed.get(name, line))

    @property
    def _limit(self) -> Path:
        """The folder a relative import of this file stays in."""

        top = self.modules.top
        return top if self.path.is_relative_to(top) else self.modules.source.root

    # ------------------------------------------------------------------- findings

    def finding(
        self,
        node: ast.AST | int,
        message: str,
        fix: str = "",
        code: FindingCode = FindingCode.plugin_not_readable,
    ) -> Finding:
        """A finding at ``node`` of this file."""

        line = node if isinstance(node, int) else getattr(node, "lineno", 0)
        return Finding(code=code, message=message, file=self.file, line=line, fix=fix)

    def unreadable(self, node: ast.AST, message: str, fix: str = _WRITE_OUT) -> Unreadable:
        """An :class:`Unreadable` at ``node``."""

        return Unreadable(self.finding(node, message, fix))

    def missing(self, node: ast.AST, message: str, fix: str = "Correct the path.") -> Unreadable:
        """That a file the plugin names at ``node`` is not there."""

        return Unreadable(self.finding(node, message, fix, FindingCode.plugin_part_missing))

    # -------------------------------------------------------------------- bindings

    def _add(
        self,
        name: str,
        node: ast.AST | None,
        line: int,
        *,
        alias: ast.alias | None = None,
        top: bool = True,
    ) -> None:
        known = self.bindings.get(name)
        if known is not None:
            known.count += 1
        else:
            self.bindings[name] = _Binding(node, line, alias, top)

    def _bind(self, node: ast.stmt, *, top: bool) -> None:
        """Record every name ``node`` binds in the file's own namespace."""

        line = node.lineno
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.partition(".")[0]
                again = self.bindings.get(name)
                if again is not None and isinstance(again.node, ast.Import) and not alias.asname:
                    continue  # ``import a.b`` and ``import a.c`` bind one ``a``
                self._add(name, node, line, alias=alias, top=top)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    self.stars.append(node)
                else:
                    self._add(alias.asname or alias.name, node, line, alias=alias, top=top)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            self._add(node.name, node, line, top=top)
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            for target in node.targets:
                assert isinstance(target, ast.Name)
                self._add(target.id, node.value, line, top=top)
            self._names(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is not None:
                self._add(node.target.id, node.value, line, top=top)
                self._names(node.value)
        elif isinstance(node, ast.TypeAlias):
            self._add(node.name.id, None, line, top=top)
        else:
            inner = [child for child in ast.iter_child_nodes(node) if _holds_statements(child)]
            for child in inner:
                if isinstance(child, ast.stmt):
                    self._bind(child, top=False)
                else:  # an ``except`` or a ``case``
                    self._names(child, skip_statements=True)
                    for statement in getattr(child, "body", []):
                        self._bind(statement, top=False)
            for child in ast.iter_child_nodes(node):
                if child not in inner:
                    self._names(child)

    def _names(self, node: ast.AST, *, skip_statements: bool = False) -> None:
        """Record the names an expression, a loop target or a pattern binds."""

        for found in _own_nodes(node, statements=not skip_statements):
            line = getattr(found, "lineno", 0)
            if isinstance(found, ast.Name) and not isinstance(found.ctx, ast.Load):
                self._add(found.id, None, line, top=False)
            elif isinstance(found, ast.ExceptHandler | ast.MatchAs | ast.MatchStar) and found.name:
                self._add(found.name, None, line, top=False)
            elif isinstance(found, ast.MatchMapping) and found.rest:
                self._add(found.rest, None, line, top=False)

    # ---------------------------------------------------------------------- lookup

    def lookup(self, name: str, node: ast.AST) -> Any:
        """What the name ``name`` of this file is, asked at ``node``.

        Raises:
            Unreadable: The file does not say, or says it more than once.
        """

        binding = self.bindings.get(name)
        if binding is None and hasattr(builtins, name):
            return Outside("builtins")
        if binding is None:
            if self.stars:
                raise self.unreadable(
                    node,
                    f"`{name}` is not set in this file, and may come from `import *`.",
                    f"Import it by name: from ... import {name}.",
                )
            raise self.unreadable(
                node, f"`{name}` is not set in this file.", "Set it above, or correct the name."
            )
        if binding.count > 1:
            raise self.unreadable(
                node, f"`{name}` is set more than once in this file.", "Set it once."
            )
        what = binding.node
        if isinstance(what, ast.Import | ast.ImportFrom):
            assert binding.alias is not None
            return self._imported(what, binding.alias, node)
        if not binding.top or what is None:
            raise self.unreadable(
                node,
                f"`{name}` is set inside another statement, on line {binding.line}.",
                "Set it at the top level of the file, to a value written out.",
            )
        if isinstance(what, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            return Definition(self, what)
        if name in self.changed:
            raise self.unreadable(
                node,
                f"`{name}` is changed on line {self.changed[name]}, after it was set.",
                "Write the whole value where it is set.",
            )
        if name in self._reading:
            raise self.unreadable(node, f"`{name}` is made from itself.")
        self._reading.add(name)
        try:
            return self.value(what)
        finally:
            self._reading.discard(name)

    def _imported(
        self, statement: ast.Import | ast.ImportFrom, alias: ast.alias, node: ast.AST
    ) -> Any:
        if isinstance(statement, ast.Import):
            path = alias.name if alias.asname else alias.name.partition(".")[0]
            return self._package(path)
        module = statement.module or ""
        if statement.level:
            return self._own(statement, alias.name, node)
        if module.partition(".")[0] == "clio" or _within(module, _EARLIER):
            return self._of_clio(_modern(module), alias.name, node)
        if module.partition(".")[0] == "clio_agent" and alias.name == "sdk":
            return _Module("clio")
        beside = self.modules.top / f"{module.partition('.')[0]}.py"
        if beside.is_file() and beside != self.path:
            raise self.unreadable(
                node,
                f"`{alias.name}` is imported from `{module}`, a file of this plugin, as if it "
                "were a package.",
                f"Write from .{module} import {alias.name}.",
            )
        return Outside(module)

    @staticmethod
    def _package(path: str) -> Any:
        if path == "clio" or path.startswith("clio."):
            return _Module(path)
        return _Module(_modern(path)) if _within(path, _EARLIER) else Outside(path)

    def _own(self, statement: ast.ImportFrom, name: str, node: ast.AST) -> Any:
        """``name`` of another module of the plugin."""

        found = self.own_module(statement)
        if found is not None and found is not self and name in found.bindings:
            return found.lookup(name, node)
        parts = statement.module.split(".") if statement.module else []
        beside = _module_file(self._folder(statement).joinpath(*parts, name))
        if beside is not None:
            return self.modules.load(beside)
        written = f"{'.' * statement.level}{statement.module or ''}"
        raise self.unreadable(
            statement,
            f"There is no `{name}` in `{written}` of this plugin.",
            "Correct the name, or add it there.",
        )

    def _folder(self, statement: ast.ImportFrom) -> Path:
        """The folder a relative import starts in.

        Raises:
            Unreadable: It is outside the plugin's folder.
        """

        if self.modules.source.form is SourceForm.file:
            raise Unreadable(
                self.finding(
                    statement,
                    "This imports another file, and this plugin is a single file with no folder.",
                    "Make a folder for the plugin, put this file in it as plugin.py, and put the "
                    "other file beside it.",
                    FindingCode.plugin_path_outside,
                )
            )
        folder = self.path.parent
        for _ in range(statement.level - 1):
            folder = folder.parent
        if not folder.is_relative_to(self._limit):
            raise Unreadable(
                self.finding(
                    statement,
                    "This imports a file outside the plugin's folder.",
                    "Copy the file into the plugin's folder.",
                    FindingCode.plugin_path_outside,
                )
            )
        return folder

    def own_module(self, statement: ast.ImportFrom) -> SourceModule | None:
        """The plugin's own module that ``statement`` imports from, if there is one.

        Raises:
            Unreadable: It is outside the plugin's folder, or cannot be parsed.
        """

        if not statement.level:
            return None
        folder = self._folder(statement)
        if statement.module:
            path = _module_file(folder.joinpath(*statement.module.split(".")))
        else:
            path = folder / "__init__.py" if (folder / "__init__.py").is_file() else None
        if path is None:
            return None
        if not path.resolve().is_relative_to(self._limit.resolve()):
            raise Unreadable(
                self.finding(
                    statement,
                    "This imports a file outside the plugin's folder, through a link.",
                    "Put a copy there in place of the link.",
                    FindingCode.plugin_path_outside,
                )
            )
        return self.modules.load(path)

    # ------------------------------------------------------------------ the names of clio

    def _of_clio(self, module: str, name: str, node: ast.AST) -> Any:
        """``name`` of the module ``module`` of ``clio``."""

        if _within(module, _MARKETPLACE):
            return self._of_marketplace(module, name, node)
        if name in _PATHS:
            return _PATHS[name]
        if name in SIGNATURES or name in _WORDS or name in _clio_names():
            return Name(name)
        if _is_clio_module(f"{module}.{name}"):
            return _Module(f"{module}.{name}")
        return Name(name)

    def _of_marketplace(self, module: str, name: str, node: ast.AST) -> Any:
        if _is_clio_module(f"{module}.{name}"):
            return _Module(f"{module}.{name}")
        if not _is_clio_module(module):
            raise self.unreadable(node, f"`{module}` is not a module of clio.", "Correct the name.")
        home = importlib.import_module(module)
        if name in getattr(home, "__all__", ()):
            return getattr(home, name)
        if self.modules.any_marketplace_name:
            return MarketplacePlugin(name.replace("_", "-"), "")
        known = getattr(home, "__all__", ())
        raise self.unreadable(
            node, f"`{module}` has no `{name}`.", near(name, known) or "Correct the name."
        )

    def _attribute(self, node: ast.Attribute) -> Any:
        owner = self.value(node.value)
        name = node.attr
        if isinstance(owner, _Module):
            return self._of_clio(owner.path, name, node)
        if isinstance(owner, SourceModule):
            if name in owner.bindings:
                return owner.lookup(name, node)
            raise self.unreadable(node, f"{owner.file} has no `{name}`.", "Correct the name.")
        if isinstance(owner, Name):
            words_of = word_class(owner.path)
            if words_of is None:
                return Name(f"{owner.path}.{name}")
            if name in words_of.__members__:
                return words_of[name]
            raise self.unreadable(
                node,
                f"`{owner.path}` has no `{name}`.",
                near(name, words_of.__members__)
                or f"Use one of {', '.join(words_of.__members__)}.",
            )
        if isinstance(owner, Outside):
            return Outside(owner.module)
        if isinstance(owner, MarketplacePlugin) and name in ("ref", "id", "tools", "subagents"):
            return getattr(owner, name)
        if isinstance(owner, Names):
            if self.modules.any_marketplace_name and name not in dir(owner):
                return ToolRef(name, "")
            try:
                return getattr(owner, name)
            except AttributeError as exc:
                raise self.unreadable(node, f"{exc}", "Correct the name.") from None
        raise self.unreadable(node, f"`.{name}` cannot be read here.")

    # ---------------------------------------------------------------------- values

    def value(self, node: ast.AST) -> Any:
        """What the expression ``node`` is.

        Raises:
            Unreadable: It cannot be said without running the file.
        """

        match node:
            case ast.Constant():
                if isinstance(node.value, bytes | complex) or node.value is Ellipsis:
                    raise self.unreadable(node, "This value is not text, a number or a list.")
                return node.value
            case ast.JoinedStr():
                return self._text(node)
            case ast.Name():
                return self.lookup(node.id, node)
            case ast.Attribute():
                return self._attribute(node)
            case ast.List() | ast.Tuple() | ast.Set():
                values = tuple(self._each(node.elts))
                return list(values) if isinstance(node, ast.List) else values
            case ast.Dict():
                if any(key is None for key in node.keys):
                    raise self.unreadable(node, "`**` in a mapping cannot be read.")
                keys = self._each([key for key in node.keys if key is not None])
                values = tuple(self._each(node.values))
                try:
                    return dict(zip(keys, values, strict=True))
                except TypeError:
                    raise self.unreadable(node, "A key of this mapping is a list.") from None
            case ast.Call():
                return self._call(node)
            case ast.UnaryOp(op=ast.USub() | ast.UAdd(), operand=ast.Constant(value=number)) if (
                isinstance(number, int | float) and not isinstance(number, bool)
            ):
                return -number if isinstance(node.op, ast.USub) else number
            case ast.BinOp(op=ast.Div()):
                left, right = self.value(node.left), self.value(node.right)
                if isinstance(left, PluginPath) and isinstance(right, str):
                    return left / right
            case ast.Compare(ops=[ast.GtE()]):
                left, right = self.value(node.left), self.value(node.comparators[0])
                if isinstance(left, MarketplacePlugin) and isinstance(right, str):
                    return self._at(node, left, f">={right}")
        raise self.unreadable(node, *_why(node))

    def _each(self, nodes: Sequence[ast.AST]) -> list[Any]:
        """The value of every node, or every problem with them at once."""

        values: list[Any] = []
        problems: list[Finding] = []
        for node in nodes:
            try:
                values.append(self.value(node))
            except Unreadable as problem:
                problems.extend(problem.findings)
        if problems:
            raise Unreadable(*problems)
        return values

    def _text(self, node: ast.JoinedStr) -> str:
        parts = []
        for piece in node.values:
            if isinstance(piece, ast.Constant):
                parts.append(str(piece.value))
                continue
            assert isinstance(piece, ast.FormattedValue)
            if piece.conversion != -1 or piece.format_spec is not None:
                raise self.unreadable(piece, "The format of a value in this text cannot be read.")
            value = self.value(piece.value)
            if not isinstance(value, str | int | float):
                raise self.unreadable(
                    piece, "This text holds something that is not text or a number."
                )
            parts.append(str(value))
        return "".join(parts)

    def _at(self, node: ast.AST, plugin: MarketplacePlugin, version: str) -> MarketplacePlugin:
        try:
            return plugin.at(version)
        except ValueError:
            raise self.unreadable(
                node, "This is not a range of versions.", 'Write one such as "^1" or ">=1.2,<2".'
            ) from None

    def _call(self, node: ast.Call) -> Any:
        if isinstance(node.func, ast.Attribute) and node.func.attr == "at":
            owner = self.value(node.func.value)
            if isinstance(owner, MarketplacePlugin) and len(node.args) == 1 and not node.keywords:
                return self._at(node, owner, str(self.value(node.args[0])))
        called = self.value(node.func)
        if isinstance(called, Name) and called.path in SIGNATURES:
            return self._make(called.path, node)
        shown = _written(node.func)
        if isinstance(called, MarketplacePlugin):
            raise self.unreadable(
                node,
                f"`{shown}(...)` gives the plugin the settings of one run, and a plugin has none.",
                f"Write {shown} alone.",
            )
        if isinstance(called, Name) and word_class(called.path) is not None:
            raise self.unreadable(
                node, f"`{shown}(...)` cannot be read.", f"Write the name: {shown}.<name>."
            )
        raise self.unreadable(node, f"`{shown}(...)` would have to run to know what it gives.")

    def _make(self, path: str, node: ast.Call) -> Made:
        positional, _, named = SIGNATURES[path].partition("*")
        names = positional.split()
        known = [*names, *named.split()]
        given: dict[str, ast.AST] = {}
        problems: list[Finding] = []
        for index, argument in enumerate(node.args):
            if isinstance(argument, ast.Starred):
                problems.append(self.finding(argument, *_why(argument)))
            elif index >= len(names):
                problems.append(
                    self.finding(
                        argument,
                        f"`{path}` does not take this value without its name.",
                        f"Write its name before it. `{path}` takes {', '.join(known)}.",
                    )
                )
            else:
                given[names[index]] = argument
        for keyword in node.keywords:
            if keyword.arg is None:
                problems.append(self.finding(keyword.value, "`**` cannot be read.", _WRITE_OUT))
            elif keyword.arg not in known:
                problems.append(
                    self.finding(
                        keyword.value,
                        f"`{path}` has no `{keyword.arg}`.",
                        near(keyword.arg, known) or f"It takes {', '.join(known)}.",
                    )
                )
            else:
                given[keyword.arg] = keyword.value
        arguments: dict[str, Any] = {}
        for name, written in given.items():
            try:
                arguments[name] = self.value(written)
            except Unreadable as problem:
                problems.extend(problem.findings)
        if problems:
            raise Unreadable(*problems)
        return Made(path, self, node, arguments, given)

    # ------------------------------------------------------------------- decorators

    def what_is(self, node: ast.AST) -> Any:
        """:meth:`value`, or ``None`` for what cannot be read."""

        try:
            return self.value(node)
        except (Unreadable, RecursionError):
            return None

    def part_decorator(self, node: ast.expr) -> str:
        """The name of the part decorator of ``clio`` that ``node`` is; empty for any other."""

        found = self.what_is(node.func if isinstance(node, ast.Call) else node)
        return found.path if isinstance(found, Name) and found.path in PART_DECORATORS else ""


# ------------------------------------------------------------------------------- names


def word_class(name: str) -> type[StrEnum] | None:
    """The fixed words ``clio`` exports as ``name``."""

    if name in _WORDS:
        return _WORDS[name]
    if name not in _clio_names():
        return None
    found = getattr(importlib.import_module("clio"), name)
    return found if isinstance(found, type) and issubclass(found, StrEnum) else None


def word_name(kind: type[StrEnum]) -> str:
    """The name an author imports ``kind`` by."""

    return _WORD_NAMES.get(kind, kind.__name__)


@cache
def _clio_names() -> frozenset[str]:
    return frozenset(importlib.import_module("clio").__all__)


@cache
def _is_clio_module(path: str) -> bool:
    try:
        return importlib.util.find_spec(path) is not None
    except ImportError:
        return False


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _modern(module: str) -> str:
    return f"clio{module.removeprefix(_EARLIER)}" if _within(module, _EARLIER) else module


def _module_file(path: Path) -> Path | None:
    """The file of the module at ``path``, written without its suffix."""

    for found in (path.with_name(f"{path.name}.py"), path / "__init__.py"):
        if found.is_file():
            return found
    return None


def near(name: str, known: Iterable[str]) -> str:
    """``Did you mean `x`?`` for the known name nearest to ``name``, or nothing."""

    match = difflib.get_close_matches(name, list(known), n=1)
    return f"Did you mean `{match[0]}`?" if match else ""


# -------------------------------------------------------------------------- syntax trees


def _own_nodes(node: ast.AST, *, statements: bool = True) -> Iterator[ast.AST]:
    """``node`` and what is in it, without the inside of functions, classes and comprehensions."""

    stack: list[ast.AST] = [node]
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        if isinstance(current, ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp):
            continue
        stack.extend(
            child
            for child in ast.iter_child_nodes(current)
            if statements or not isinstance(child, ast.stmt)
        )


def _holds_statements(node: ast.AST) -> bool:
    return isinstance(node, ast.stmt | ast.ExceptHandler | ast.match_case)


def _locals(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> frozenset[str]:
    """The names a function has of its own."""

    arguments = node.args
    names = {
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            *filter(None, (arguments.vararg, arguments.kwarg)),
        )
    }
    if isinstance(node, ast.Lambda):
        return frozenset(names)
    shared: set[str] = set()
    for statement in node.body:
        for found in _own_nodes(statement):
            if isinstance(found, ast.Global):
                shared.update(found.names)
            elif isinstance(found, ast.Name) and isinstance(found.ctx, ast.Store):
                names.add(found.id)
    return frozenset(names - shared)


def _changes(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """The names of the file whose value something in it changes in place, with the line."""

    stack: list[tuple[ast.AST, frozenset[str]]] = [(tree, frozenset())]
    while stack:
        node, hidden = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            hidden |= _locals(node)
        target: ast.AST | None = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in _CHANGERS:
                target = node.func.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
            if node.func.id in ("setattr", "delattr"):
                target = node.args[0]
        elif isinstance(node, ast.Attribute | ast.Subscript) and not isinstance(node.ctx, ast.Load):
            target = node.value
        while isinstance(target, ast.Attribute | ast.Subscript):
            target = target.value
        if isinstance(target, ast.Name) and target.id not in hidden:
            yield target.id, getattr(node, "lineno", 0)
        stack.extend((child, hidden) for child in ast.iter_child_nodes(node))


def _written(node: ast.AST) -> str:
    """A name as it is written, for a message; never a value."""

    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_written(node.value)}.{node.attr}"
    return "..."


def _why(node: ast.AST) -> tuple[str, str]:
    """Why ``node`` cannot be read, and what to write."""

    match node:
        case ast.ListComp() | ast.SetComp() | ast.GeneratorExp() | ast.DictComp():
            return "This is made in a loop.", "Write the list out, one entry after the other."
        case ast.Starred():
            return "`*` in a list cannot be read.", "Write the entries of both lists out."
        case ast.BinOp() | ast.UnaryOp() | ast.BoolOp() | ast.Compare():
            return "This is worked out when the file runs.", _WRITE_OUT
        case ast.IfExp():
            return "This depends on a condition.", _WRITE_OUT
        case ast.Subscript():
            return "This is looked up when the file runs.", _WRITE_OUT
        case ast.Lambda():
            return "This is a function without a name.", "Define it with def, at the top level."
    return "This cannot be read without running the file.", _WRITE_OUT
