"""Read a marketplace's agent classes, ``agents/*.py``, without running them.

What an agent is made of is written in its class: names, texts, and lists such as
``StandardAgent.plugins + ["shell"]``. :func:`read_agent_classes` takes those values from the
syntax tree and makes each class again on ``clio``'s own :class:`~clio.agent.Agent`, so its
rules, its mistakes and its spec are those of a class a script defines. A value that only
running the file would tell is a diagnostic with its line.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Any, cast

import clio
from clio import definition
from clio.agent import MARKETPLACE_MODULES, Agent, AgentSpec, from_bare
from clio.errors import AgentDefinitionError
from clio_agent.plugins.class_parts import class_fields
from clio_agent.plugins.findings import Finding
from clio_agent.plugins.record_parts import clio_value
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.source import PluginSource, SourceForm
from clio_agent.plugins.source_values import Definition, Modules, Name, SourceModule, Unreadable

FOLDER = "agents"


def read_agent_classes(root: Path, marketplace: str) -> tuple[list[type[Agent]], list[Diagnostic]]:
    """The agent classes of the marketplace at ``root``, and what is wrong with the others.

    They are in the order of the files' names and of the lines in each. A class without an
    ``id`` of its own is a base for others, and is not listed.
    """

    return _Agents(root, marketplace).read()


def load_agent_specs(root: Path, marketplace: str) -> tuple[list[AgentSpec], list[Diagnostic]]:
    """The spec of every agent class of the marketplace at ``root``."""

    classes, diagnostics = read_agent_classes(root, marketplace)
    specs: dict[str, AgentSpec] = {}
    for klass in classes:
        file = f"{klass.__module__.partition('.')[2].replace('.', '/')}.py"
        try:
            spec = klass.spec()
        except AgentDefinitionError as exc:
            problem = f"{klass.__name__}: {exc}"
            diagnostics.append(
                Diagnostic("error", "agent_invalid", problem, marketplace, file, 0, _CORRECT)
            )
            continue
        if getattr(klass, "bare", False):  # written for CLIO 0.9.7
            spec = from_bare(spec)
        if spec.id in specs:
            problem = f"agent id {spec.id!r} is defined twice"
            fix = "Give one of them another id."
            diagnostics.append(
                Diagnostic("error", "agent_duplicate", problem, marketplace, file, 0, fix)
            )
            continue
        specs[spec.id] = spec
    return list(specs.values()), diagnostics


_CORRECT = "Correct the class."


class _Agents:
    def __init__(self, root: Path, marketplace: str) -> None:
        self.root = root.resolve()
        self.marketplace = marketplace
        self.modules = Modules(PluginSource(self.root, SourceForm.folder))
        digest = hashlib.sha256(str(self.root).encode("utf-8")).hexdigest()[:16]
        #: Names the classes apart from a script's own (:mod:`clio.agent`).
        self.package = f"{MARKETPLACE_MODULES}{digest}"
        self.diagnostics: list[Diagnostic] = []
        self.made: dict[int, type[Agent] | Unreadable] = {}

    def read(self) -> tuple[list[type[Agent]], list[Diagnostic]]:
        found: list[type[Agent]] = []
        for path in sorted((self.root / FOLDER).glob("*.py")):
            if path.name == "__init__.py":
                continue
            try:
                module = self.modules.load(path)
            except Unreadable as problem:
                self._wrong(problem)
                continue
            top = {id(node) for node in module.tree.body}
            for node in ast.walk(module.tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                own = Definition(module, node)
                if not self._is_agent(own):
                    continue
                try:
                    if id(node) not in top:
                        raise module.unreadable(
                            node,
                            f"The agent `{node.name}` is inside another statement.",
                            "Define it at the top level of the file.",
                        )
                    klass = self.build(own)
                except Unreadable as problem:
                    self._wrong(problem)
                    continue
                if klass.__dict__.get("id") and not klass.__derived_id__:
                    found.append(klass)
        return found, self.diagnostics

    def _wrong(self, problem: Unreadable) -> None:
        for finding in problem.findings:
            row = finding.diagnostic(self.marketplace)
            self.diagnostics.append(
                Diagnostic(
                    "error", "agent_invalid", row.message, row.plugin, row.file, row.line, row.fix
                )
            )

    # --------------------------------------------------------------------- classes

    def _is_agent(self, klass: Definition, seen: tuple[ast.AST, ...] = ()) -> bool:
        assert isinstance(klass.node, ast.ClassDef)
        for base in klass.node.bases:
            value = klass.module.what_is(base)
            if isinstance(value, Definition):
                if value.is_class and value.node not in seen:
                    if self._is_agent(value, (*seen, klass.node)):
                        return True
            elif _agent_class(value) is not None:
                return True
        return False

    def build(self, klass: Definition) -> type[Agent]:
        """The class, made from the values it states.

        Raises:
            Unreadable: It states one that cannot be read, or is not a right agent.
        """

        key = id(klass.node)
        if key not in self.made:
            node = klass.node
            self.made[key] = klass.module.unreadable(node, f"`{klass.name}` is made from itself.")
            try:
                self.made[key] = self._build(klass)
            except Unreadable as problem:
                self.made[key] = problem
        made = self.made[key]
        if isinstance(made, Unreadable):
            raise made
        return made

    def _build(self, klass: Definition) -> type[Agent]:
        module, node = klass.module, klass.node
        assert isinstance(node, ast.ClassDef)
        if node.keywords or node.decorator_list or klass.name in module.changed:
            raise module.unreadable(
                node,
                f"`{klass.name}` is more than the values in it, so what it is cannot be read.",
                "Write a plain class with everything it has inside.",
            )
        bases = tuple(self._base(module, base) for base in node.bases)
        assigned, other = class_fields(klass)
        if other:
            raise module.unreadable(
                other[0],
                f"`{klass.name}` has a statement that must run to know what the class has.",
                "Write each attribute out as name = value.",
            )
        parts = definition.attributes(definition.Owner.agent)
        values: dict[str, Any] = {}
        problems: list[Finding] = []
        for name, written in assigned.items():
            if name.startswith("_"):
                continue
            if name in parts:
                self.diagnostics.append(
                    module.finding(
                        written,
                        f"`{name}` has no effect on an agent of a marketplace.",
                        "List it on a Plugin class, and name that plugin in plugins.",
                    ).diagnostic(self.marketplace, "warning")
                )
                continue
            try:
                values[name] = self._value(module, written)
            except Unreadable as problem:
                problems.extend(problem.findings)
        if problems:
            raise Unreadable(*problems)
        where = Path(module.file).with_suffix("").parts
        values["__module__"] = ".".join((self.package, *where))
        if doc := ast.get_docstring(node):
            values["__doc__"] = doc
        try:
            return cast("type[Agent]", type(klass.name, bases, values))
        except (AgentDefinitionError, TypeError, ValueError) as exc:
            raise Unreadable(module.finding(node, f"{klass.name}: {exc}", _CORRECT)) from None

    def _base(self, module: SourceModule, node: ast.expr) -> type[Agent]:
        value = module.value(node)
        if isinstance(value, Definition) and value.is_class:
            return self.build(value)
        found = _agent_class(value)
        if found is None:
            raise module.unreadable(
                node, "This is no agent class CLIO can read.", "Build on Agent, or an agent of it."
            )
        return found

    # ---------------------------------------------------------------------- values

    def _value(self, module: SourceModule, node: ast.AST) -> Any:
        """The value of an attribute: also a sum of lists, and an attribute of another agent."""

        match node:
            case ast.BinOp(op=ast.Add()):
                left, right = self._value(module, node.left), self._value(module, node.right)
                for kind in (list, str):
                    if isinstance(left, kind) and isinstance(right, kind):
                        return left + right  # type: ignore[operator]
            case ast.Attribute():
                owner = module.what_is(node.value)
                made = self.build(owner) if self._is_class(owner) else _agent_class(owner)
                if made is not None and hasattr(made, node.attr):
                    return getattr(made, node.attr)
            case ast.Name():
                binding = module.bindings.get(node.id)
                if (
                    binding is not None
                    and isinstance(binding.node, ast.BinOp | ast.Attribute)
                    and binding.top
                    and binding.count == 1
                    and node.id not in module.changed
                ):
                    return self._value(module, binding.node)
        return clio_value(module.value(node))

    def _is_class(self, value: Any) -> bool:
        return isinstance(value, Definition) and value.is_class and self._is_agent(value)


def _agent_class(value: Any) -> type[Agent] | None:
    """The agent class of ``clio`` or of its marketplace module that ``value`` is, if any."""

    if isinstance(value, Name) and value.path in clio.__all__:
        value = getattr(clio, value.path)
    return value if isinstance(value, type) and issubclass(value, Agent) else None


__all__ = ["load_agent_specs", "read_agent_classes"]
