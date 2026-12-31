"""A part of a plugin, from what its file states about it.

Each function of :class:`PartMaker` takes what :mod:`clio_agent.plugins.source_values` read, a
decorated function, a class or a call to one of ``clio``'s types, and gives the part of the
declaration. A value of the wrong kind raises :class:`Unreadable` with the line it is on. The
rules for a tab, a viewer, a role, a setting and what a plugin reaches are the manifest's
(:mod:`clio_agent.plugins.manifest_parts`), so a class and a package are held to the same.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn, cast

from clio._rules import (
    NAMESPACE,
    SKILL_FILE,
    TOOL_NAME,
    id_from,
    skill_identity,
    skill_problem,
)
from clio.errors import ClioSDKError
from clio.external import A2aExternalAgent, AcpExternalAgent, card_problem
from clio.hooks import HOOK_EVENTS
from clio.marketplace.objects import MarketplacePlugin, ToolRef
from clio.mcp_server import McpServer, PluginPath
from clio.model import Prefers, Requires
from clio.names import Action
from clio.secret import Secret
from clio.subagent import Derive, Effects
from clio.tools import Callers
from clio.versions import PluginRef, valid_plugin_id
from clio_agent.hooks._points import point_of, released_powers
from clio_agent.plugins.declaration import (
    CommandPart,
    Connection,
    DataPart,
    FlowPart,
    HookPart,
    McpServerPart,
    Part,
    PeerPart,
    PeerProtocol,
    Point,
    Power,
    ReminderPart,
    RoleKind,
    Shows,
    SkillPart,
    SubagentPart,
    ToolPart,
)
from clio_agent.plugins.findings import FindingCode, ManifestError
from clio_agent.plugins.manifest import clio_extension, manifest_parts
from clio_agent.plugins.manifest_parts import ManifestParts
from clio_agent.plugins.source import SourceProblem
from clio_agent.plugins.source_values import (
    Definition,
    Made,
    Modules,
    Name,
    SourceModule,
    Unreadable,
    near,
    word_name,
)

_COMMAND_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
#: The classes a peer is made from, and how CLIO talks to each.
PEER_BASES: Mapping[str, tuple[type, PeerProtocol]] = {
    "AcpExternalAgent": (AcpExternalAgent, PeerProtocol.acp),
    "A2aExternalAgent": (A2aExternalAgent, PeerProtocol.a2a),
}
#: Where the manifest has what each of these makes.
_KEYS = {
    "Tab": "tabs",
    "Viewer": "viewers",
    "Mention": "mentions",
    "Setting": "settings",
    "SignIn": "sign_ins",
}
_FLOW_FIELDS = ("id", "description", "shape")


@dataclass(frozen=True)
class Field:
    """An attribute of a class: its value, and where it is written."""

    value: Any
    node: ast.AST


@dataclass(frozen=True)
class ClassFacts:
    """A class as its file states it."""

    definition: Definition
    #: The class of ``clio`` it is made from.
    base: str
    #: Its own attributes, and those of the plugin's classes it extends.
    fields: Mapping[str, Field]
    #: Its attributes whose value cannot be read, with why.
    unread: Mapping[str, Unreadable] = field(default_factory=dict)

    def text(self, name: str, default: str = "") -> str:
        """The attribute ``name``, which is text.

        Raises:
            Unreadable: It cannot be read, or is something else.
        """

        value = self.get(name)
        if value is None:
            return default
        if not isinstance(value, str):
            raise self.definition.module.unreadable(
                self.fields[name].node, f"`{name}` takes text.", f'Write {name} = "...".'
            )
        return str(value)

    def get(self, name: str) -> Any:
        """The attribute ``name``, or ``None``.

        Raises:
            Unreadable: It cannot be read.
        """

        if name in self.unread:
            raise self.unread[name]
        return self.fields[name].value if name in self.fields else None

    @property
    def doc(self) -> str:
        """Its docstring."""

        return (ast.get_docstring(self.definition.node) or "").strip()


def class_fields(definition: Definition) -> tuple[dict[str, ast.expr], list[ast.stmt]]:
    """What the body of a class assigns, by name, and its statements that are more than that.

    A docstring, a method, ``pass`` and an attribute with only a type are neither.
    """

    assigned: dict[str, ast.expr] = {}
    other: list[ast.stmt] = []
    for statement in definition.node.body:
        match statement:
            case ast.Assign() if all(isinstance(t, ast.Name) for t in statement.targets):
                for target in statement.targets:
                    assigned[cast(ast.Name, target).id] = statement.value
            case ast.AnnAssign(target=ast.Name(id=name)):
                if statement.value is not None:
                    assigned[name] = statement.value
            case ast.Expr(value=ast.Constant()) | ast.Pass():
                pass
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                pass
            case _:
                other.append(statement)
    return assigned, other


def made_from(
    definition: Definition, bases: Collection[str], seen: tuple[ast.AST, ...] = ()
) -> bool:
    """Whether a class extends one of ``bases`` of ``clio``, itself or through another class."""

    assert isinstance(definition.node, ast.ClassDef)
    for base in definition.node.bases:
        value = definition.module.what_is(base)
        if isinstance(value, Name) and value.path in bases:
            return True
        if isinstance(value, Definition) and value.is_class and value.node not in seen:
            if made_from(value, bases, (*seen, definition.node)):
                return True
    return False


def class_facts(
    definition: Definition, bases: Iterable[str], only: Iterable[str] = ()
) -> ClassFacts | None:
    """What the class says, or ``None`` when it is not made from one of ``bases``.

    Args:
        definition: The class.
        bases: The classes of ``clio`` it may be made from.
        only: The attributes that matter; the rest of the class is free. Default: all.

    Raises:
        Unreadable: The class says something of itself that only running it would tell.
    """

    module, node = definition.module, definition.node
    assert isinstance(node, ast.ClassDef)
    if not node.bases:
        return None
    first = module.what_is(node.bases[0])
    inherited: ClassFacts | None = None
    if isinstance(first, Definition) and first.is_class and first.node is not node:
        inherited = class_facts(first, bases, only)
        base = inherited.base if inherited else ""
    else:
        base = first.path if isinstance(first, Name) else ""
    if base not in bases:
        return None
    if len(node.bases) > 1 or node.keywords or node.decorator_list:
        raise module.unreadable(
            (node.decorator_list or [k.value for k in node.keywords] or node.bases[1:])[0],
            f"`{node.name}` is made from more than `{base}`, so what it has cannot be read.",
            f"Write class {node.name}({base}): with nothing else.",
        )
    if node.name in module.changed:
        raise module.unreadable(
            node,
            f"`{node.name}` is changed on line {module.changed[node.name]}, after it was defined.",
            "Write everything it has inside the class.",
        )
    assigned, other = class_fields(definition)
    for statement in other:
        if only and not _sets(statement) & set(only):
            continue
        raise module.unreadable(
            statement,
            f"`{node.name}` has a statement that must run to know what the class has.",
            "Write each attribute out as name = value.",
        )
    earlier: set[str] = set()
    fields = dict(inherited.fields) if inherited else {}
    unread = dict(inherited.unread) if inherited else {}
    for name, value in assigned.items():
        fields.pop(name, None)
        unread.pop(name, None)
        try:
            fields[name] = Field(class_value(module, value, earlier), value)
        except Unreadable as problem:
            unread[name] = problem
        earlier.add(name)
    return ClassFacts(definition, base, fields, unread)


def _sets(statement: ast.stmt) -> set[str]:
    """The names a statement binds."""

    return {
        node.id
        for node in ast.walk(statement)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    }


def class_value(module: SourceModule, node: ast.expr, earlier: Iterable[str]) -> Any:
    """The value of an attribute of a class whose body has set ``earlier`` before it.

    Raises:
        Unreadable: It cannot be read, or is a name the class itself sets.
    """

    names = set(earlier)
    for found in ast.walk(node):
        if isinstance(found, ast.Name) and found.id in names:
            raise module.unreadable(
                found,
                f"`{found.id}` is an attribute of the class here, so what it is cannot be read.",
                "Write the value out, or give the value a name of its own above the class.",
            )
    return module.value(node)


class _Arguments:
    """The arguments of a call, each checked for its kind."""

    def __init__(self, made: Made) -> None:
        self.made = made
        self.given = made.arguments

    def refuse(self, name: str, message: str, fix: str) -> NoReturn:
        """Raise that ``name`` is wrong, at its line."""

        node = self.made.nodes.get(name, self.made.node)
        raise self.made.module.unreadable(node, message, fix)

    def text(self, name: str, *, required: bool = False) -> str:
        """Text; empty when it is not given."""

        value = self.given.get(name)
        if value is None and not required:
            return ""
        if not isinstance(value, str) or (required and not value.strip()):
            shown = f"`{self.made.path}` needs `{name}`" if value is None else f"`{name}` is"
            self.refuse(
                name,
                f"{shown}, which is text." if value is None else f"`{name}` takes text.",
                f'Write {name}="...".',
            )
        return str(value)

    def flag(self, name: str) -> bool:
        """``True`` or ``False``, which is the default."""

        return bool(self.choice(name))

    def choice(self, name: str) -> bool | None:
        """``True``, ``False``, or ``None`` when the author did not say."""

        value = self.given.get(name)
        if value is not None and not isinstance(value, bool):
            self.refuse(name, f"`{name}` takes True or False.", f"Write {name}=True.")
        return value

    def seconds(self, name: str) -> float | None:
        """A time limit, or ``None``."""

        value = self.given.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 1e9:
            self.refuse(name, f"`{name}` takes a number of seconds above 0.", f"Write {name}=30.")
        return float(value)

    def count(self, name: str) -> int:
        """A whole number, 0 when it is not given."""

        value = self.given.get(name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            self.refuse(name, f"`{name}` takes a whole number.", f"Write {name}=20.")
        return int(value or 0)

    def word[Word: StrEnum](
        self, name: str, kind: type[Word], *, text: bool = False
    ) -> Word | None:
        """A name of ``kind``, or ``None``. ``text``: released plugins write it as text."""

        value = self.given.get(name)
        if value is None or (text and value == ""):
            return None
        return self.as_word(name, value, kind, text=text)

    def as_word[Word: StrEnum](
        self, name: str, value: Any, kind: type[Word], *, text: bool = False
    ) -> Word:
        """``value`` as a name of ``kind``."""

        if isinstance(value, kind):
            return value
        known = word_name(kind)
        if isinstance(value, str) and value in kind._value2member_map_:
            if text:
                return kind(value)
            self.refuse(
                name,
                f"`{name}` takes a name, not text.",
                f"Write {known}.{kind(value).name}, and import {known} from clio.",
            )
        suggestion = near(value, kind.__members__) if isinstance(value, str) else ""
        self.refuse(
            name,
            f"`{name}` takes a name of {known}.",
            suggestion or f"Use {', '.join(f'{known}.{word.name}' for word in kind)}.",
        )

    def listed(self, name: str) -> list[Any]:
        """The entries of a list or a tuple."""

        value = self.given.get(name)
        if value is None:
            return []
        if not isinstance(value, list | tuple):
            self.refuse(name, f"`{name}` takes a list.", f"Write {name}=[...].")
        return list(value)

    def texts(self, name: str, *, one: bool = False) -> tuple[str, ...]:
        """A list of text; ``one``: text alone is a list of one."""

        value = self.given.get(name)
        if one and isinstance(value, str):
            return (str(value),)
        values = self.listed(name)
        if not all(isinstance(entry, str) for entry in values):
            self.refuse(name, f"`{name}` takes a list of text.", f'Write {name}=["...", "..."].')
        return tuple(str(entry) for entry in values)

    def data(self, name: str) -> dict[str, Any]:
        """A mapping of plain values."""

        value = self.given.get(name)
        if value is None:
            return {}
        if not isinstance(value, dict) or not _plain(value):
            self.refuse(
                name, f"`{name}` takes a mapping of plain values.", f"Write {name}={{...}}."
            )
        return value


def _plain(value: Any) -> bool:
    if isinstance(value, dict):
        return all(isinstance(key, str) and _plain(entry) for key, entry in value.items())
    if isinstance(value, list | tuple):
        return all(map(_plain, value))
    return value is None or isinstance(value, bool | int | float | str)


def summary(doc: str) -> str:
    """The first paragraph of a docstring, as one line."""

    return " ".join(doc.strip().split("\n\n")[0].split())


def describe(value: Any) -> str:
    """What ``value`` is, for a message; never the value."""

    match value:
        case Definition():
            kind = decorator_of(value)
            if kind:
                return f"`{value.name}`, which is a function with @{kind}"
            return f"the {'class' if value.is_class else 'function'} `{value.name}`"
        case Made(path=path):
            return f"a {path}(...)"
        case Name(path=path):
            return f"`{path}`"
        case MarketplacePlugin(id=name):
            return f"the plugin `{name}`"
        case ToolRef(name=name):
            return f"the tool `{name}` of another plugin"
        case bool():
            return "True or False"
        case StrEnum():
            return f"{word_name(type(value))}.{value.name}"
        case str():
            return "text"
        case int() | float():
            return "a number"
        case list() | tuple() | dict():
            return "a list or a mapping"
    return "something else"


def decorator_of(definition: Definition) -> str:
    """The part decorator on a function; empty for none."""

    for decorator in definition.node.decorator_list:
        if name := definition.module.part_decorator(decorator):
            return name
    return ""


@dataclass(frozen=True)
class PartMaker:
    """Makes the parts of one plugin."""

    modules: Modules
    #: The plugin's id: what the messages and a server's variables name.
    plugin: str

    # ----------------------------------------------------------------- functions

    def function(self, definition: Definition) -> Part | None:
        """The part a function with one of the part decorators is; ``None`` for a host call.

        Raises:
            Unreadable: What its decorator says cannot be read, or is not right.
        """

        module, node = definition.module, definition.node
        kind = decorator_of(definition)
        decorator = node.decorator_list[0]
        if len(node.decorator_list) > 1:
            raise module.unreadable(
                node.decorator_list[1],
                f"`{node.name}` has a second decorator beside @{kind}, which can change it.",
                f"Keep @{kind} only, and call the other inside the function.",
            )
        if isinstance(decorator, ast.Call):
            made = module.value(decorator)
            assert isinstance(made, Made)
        else:
            made = Made(kind, module, decorator)
        made = replace(made, node=node, nodes={**made.nodes})
        given = _Arguments(made)
        doc = (ast.get_docstring(node) or "").strip()
        facts: dict[str, Any] = {"file": module.file, "line": node.lineno, "attr": node.name}
        match kind:
            case "tool":
                return self._tool(given, node, doc, facts)
            case "hook":
                return self._hook(given, node.name, summary(doc), facts)
            case "command":
                name = given.text("name", required=True)
                if not _COMMAND_NAME.fullmatch(name):
                    given.refuse(
                        "name",
                        "This is not a name for a command.",
                        "Use lowercase letters, digits, - and _, such as read-log.",
                    )
                return CommandPart(
                    name=name,
                    title=given.text("title"),
                    description=summary(doc),
                    arguments=given.text("arguments"),
                    **facts,
                )
            case "view_data":
                name = given.text("name", required=True)
                self.checked({"data": [name]}, module, node)
                if not _reads_for_a_page(module, node):
                    raise module.unreadable(
                        node,
                        f"`{node.name}` cannot be called by a page.",
                        f"Write async def {node.name}(request, host: PluginHost).",
                    )
                return DataPart(name=name, description=summary(doc), **facts)
        return None

    def _tool(
        self,
        given: _Arguments,
        node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        doc: str,
        facts: Mapping[str, Any],
    ) -> ToolPart:
        subject, names = given.text("subject"), []
        if not isinstance(node, ast.ClassDef):
            takes = node.args
            names = [arg.arg for arg in (*takes.posonlyargs, *takes.args, *takes.kwonlyargs)]
        if subject and subject not in names:
            given.refuse(
                "subject",
                f"`{node.name}` has no parameter `{subject}`.",
                "Name the parameter that says what a call is about, or leave subject out.",
            )
        replaces = given.given.get("replaces")
        if isinstance(replaces, ToolRef):
            replaces = f"{replaces.plugin}.{replaces.name}"
        owner, _, own = str(replaces or "").rpartition(".")
        if replaces and not (valid_plugin_id(owner) and TOOL_NAME.fullmatch(own)):
            given.refuse(
                "replaces",
                "`replaces` takes the tool this one stands in for.",
                "Write the tool itself, such as workspace.tools.fs_read_file.",
            )
        return self._named_tool(
            given,
            ToolPart(
                name=given.text("name") or node.name,
                title=given.text("title"),
                description=given.text("description").strip() or doc,
                read_only=given.choice("read_only"),
                bookkeeping=given.flag("bookkeeping"),
                permission=given.word("permission", Action, text=True),
                callers=given.word("callers", Callers, text=True),
                defer=given.choice("defer"),
                timeout_s=given.seconds("timeout"),
                replaces=replaces or "",
                subject=subject,
                **facts,
            ),
        )

    def native_tool(self, made: Made, attr: str = "") -> ToolPart:
        """The tool of CLIO's own that ``native_tool(...)`` claims."""

        given = _Arguments(made)
        return self._named_tool(
            given,
            ToolPart(
                name=given.text("name", required=True),
                title=given.text("title"),
                native=True,
                permission=given.word("permission", Action, text=True),
                callers=given.word("callers", Callers, text=True),
                defer=given.choice("defer"),
                file=made.module.file,
                line=made.line,
                attr=attr,
            ),
        )

    @staticmethod
    def _named_tool(given: _Arguments, tool: ToolPart) -> ToolPart:
        if not TOOL_NAME.fullmatch(tool.name):
            given.refuse(
                "name",
                "This is not a name for a tool.",
                "Use letters, digits, _ and -, at most 64.",
            )
        return tool

    def _hook(self, given: _Arguments, name: str, doc: str, facts: Mapping[str, Any]) -> HookPart:
        event = given.given.get("event")
        if (
            not isinstance(event, str)
            or event not in HOOK_EVENTS
            or (isinstance(event, StrEnum) and not isinstance(event, Point))
        ):
            meant = near(event, Point.__members__) if isinstance(event, str) else ""
            given.refuse(
                "event",
                "@hook needs the moment it runs at, and this is none."
                if event is not None
                else "@hook needs the moment it runs at.",
                meant or "Write it first, such as @hook(On.tool_call, ...).",
            )
        point = Point(event)
        row = point_of(point.value)
        may = given.given.get("may")
        if may is None:
            allowed = {power.value for power in released_powers(row)}
            powers = tuple(power for power in Power if power.value in allowed)
        else:
            items = [may] if isinstance(may, str) else given.listed("may")
            powers = tuple(dict.fromkeys(given.as_word("may", item, Power) for item in items))
            for power in powers:
                if power.value not in row.actions:
                    can = ", ".join(f"Power.{p.name}" for p in Power if p.value in row.actions)
                    given.refuse(
                        "may",
                        f"A hook on On.{point.name} cannot use Power.{power.name}.",
                        f"It can use {can}." if can else "It can only look: write may=[].",
                    )
        names, pattern = self._hook_tools(given)
        shows = given.word("shows", Shows)
        closed = given.choice("fail_closed")
        if shows is Shows.live and closed:
            given.refuse(
                "shows",
                "fail_closed=True holds the reply back, so it cannot be shown as it comes.",
                "Write shows=Shows.after, or leave fail_closed out.",
            )
        return HookPart(
            name=given.text("id") or name,
            title=given.text("title"),
            description=doc,
            point=point,
            powers=powers,
            declares_powers=may is not None,
            tools=names,
            tool_pattern=pattern,
            purposes=given.texts("purposes", one=True),
            shows=shows,
            fail_closed=closed,
            timeout_s=given.seconds("timeout"),
            before=given.texts("before", one=True),
            after=given.texts("after", one=True),
            **facts,
        )

    def _hook_tools(self, given: _Arguments) -> tuple[tuple[str, ...], str]:
        """The tools a hook is for: their names, or a pattern the author wrote."""

        value = given.given.get("tools")
        if not value:
            return (), ""
        if isinstance(value, str):
            try:
                re.compile(value)
            except re.error:
                given.refuse(
                    "tools",
                    "`tools` is not a regular expression.",
                    "Write the tools themselves, such as [shell.tools.shell_bash].",
                )
            return (), str(value)
        items = list(value) if isinstance(value, list | tuple) else [value]
        names = [self._tool_name(item) for item in items]
        if not all(names):
            given.refuse(
                "tools",
                "`tools` takes the tools a hook is for.",
                "Write the tools themselves, such as [shell.tools.shell_bash], or one regular "
                "expression over their names.",
            )
        return tuple(dict.fromkeys(names)), ""

    def _tool_name(self, value: Any) -> str:
        """The name of a tool given as an object; empty when it is none."""

        if isinstance(value, ToolRef):
            return value.name
        if isinstance(value, Made) and value.path == "native_tool":
            return self.native_tool(value).name
        if isinstance(value, Definition) and decorator_of(value) == "tool":
            part = self.function(value)
            return part.name if part else ""
        return ""

    # --------------------------------------------------------------------- calls

    def skill(self, made: Made) -> SkillPart:
        """``Skill.dir(...)`` or ``Skill.text(...)``."""

        given = _Arguments(made)
        where: dict[str, Any] = {"file": made.module.file, "line": made.line}
        if made.path == "Skill.text":
            name = given.text("name", required=True)
            about = " ".join(given.text("description").split())
            if problem := skill_problem(name, about):
                given.refuse(
                    "name",
                    f"This skill cannot be used: {problem.replace(SKILL_FILE, 'it')}.",
                    "Give it a name of lowercase letters, digits and single hyphens, and a "
                    "description of when to use it.",
                )
            body = given.text("text", required=True)
            return SkillPart(name=name, description=about, text=body, **where)
        key = "path" if made.path == "Skill.dir" else "folder"
        written = given.text(key, required=True)
        folder = self.path(written, made.module, made.nodes.get(key, made.node))
        file = folder / SKILL_FILE
        if not file.is_file():
            raise made.module.missing(
                made.nodes.get(key, made.node),
                f"There is no {SKILL_FILE} in `{written}`.",
                f"Write {written}/{SKILL_FILE}, or correct the path.",
            )
        name, about, problem = read_skill(file)
        if problem:
            given.refuse(key, f"The skill in `{written}` cannot be used: {problem}.", SKILL_FIX)
        return SkillPart(
            name=name, description=about, path=self.modules.source.relative(folder), **where
        )

    def reminder(self, made: Made) -> ReminderPart:
        """``Reminder(name, event, text)``."""

        from clio_agent.injections.events import GENERAL, events  # noqa: PLC0415 - core's files

        given = _Arguments(made)
        event = given.given.get("event")
        if isinstance(event, Point) or event in GENERAL:
            event = given.as_word("event", event, Point).value
        if not isinstance(event, str) or event not in events():
            given.refuse(
                "event",
                "This is not something a reminder can follow.",
                "Use On.turn_start, On.tool_result, or the name of a reminder CLIO itself gives.",
            )
        return ReminderPart(
            name=given.text("name", required=True),
            event=event,
            text=given.text("text", required=True),
            file=made.module.file,
            line=made.line,
        )

    def subagent(self, made: Made, attr: str = "") -> SubagentPart:
        """``Subagent(...)``."""

        given = _Arguments(made)
        name = given.text("id", required=True)
        prompt, prompt_file = given.given.get("prompt", ""), ""
        if isinstance(prompt, Made) and prompt.path == "PromptFile":
            path = _Arguments(prompt).text("path", required=True)
            node = prompt.nodes["path"]
            file = self.path(path, prompt.module, node, start=self.modules.top)
            if not file.is_file():
                raise prompt.module.missing(node, f"There is no file `{path}` in the plugin.")
            prompt, prompt_file = "", self.modules.source.relative(file)
        elif not isinstance(prompt, str):
            given.refuse("prompt", "`prompt` takes text or a PromptFile.", 'Write prompt="...".')
        derive = given.word("derive", Derive, text=True)
        plugins = tuple(
            self.reference(entry, made.module, made.nodes["plugins"])
            for entry in given.listed("plugins")
        )
        if derive and plugins:
            given.refuse(
                "plugins",
                "This subagent takes the plugins of its caller, and names some too.",
                "Leave out plugins, or derive.",
            )
        tools: tuple[str, ...] | None = None
        if given.given.get("tools") is not None:
            tools = tuple(
                str(entry) if isinstance(entry, str) else self._tool_name(entry)
                for entry in given.listed("tools")
            )
            if not all(tools):
                given.refuse(
                    "tools",
                    "`tools` takes the tools of the subagent's plugins.",
                    'Write their names, such as ["fs_read_file"].',
                )
        return SubagentPart(
            name=name,
            description=given.text("description"),
            prompt=str(prompt),
            prompt_file=prompt_file,
            plugins=plugins,
            tools=tools,
            prefers=self.preferences(given.given.get("prefers"), made, "prefers"),
            flow=given.text("flow") or "react",
            max_iters=given.count("max_iters"),
            structured_outputs=given.data("structured_outputs"),
            internal=given.flag("internal"),
            derive=derive,
            effects=given.word("effects", Effects, text=True),
            file=made.module.file,
            line=made.line,
            attr=attr,
        )

    def server(self, made: Made) -> McpServerPart:
        """``McpServer.stdio(...)`` or ``McpServer.http(...)``. A secret is named, never read."""

        given = _Arguments(made)
        files = []
        for name in given.texts("files"):
            path = self.path(name, made.module, made.nodes["files"])
            files.append(path.relative_to(self.modules.source.base).as_posix())
            if not path.exists():
                raise made.module.missing(
                    made.nodes["files"], f"There is no `{name}` in the plugin's folder."
                )
        given.texts("tools")
        given.flag("optional")
        given.seconds("start_timeout")
        given.seconds("timeout")
        for entry in given.listed("args"):
            if isinstance(entry, Made) and entry.path.startswith("Secret"):
                given.refuse(
                    "args",
                    "A secret cannot be an argument, which other programs can read.",
                    "Pass it in env, and have the server read it there.",
                )
            if not isinstance(entry, str | PluginPath):
                given.refuse("args", "`args` takes text.", 'Write args=["...", "..."].')
        call = {key: value for key, value in made.arguments.items() if key != "files"}
        for key in ("env", "headers"):
            if made.arguments.get(key) is not None:
                call[key] = self._server_values(given, key)
        make = McpServer.stdio if made.path == "McpServer.stdio" else McpServer.http
        try:
            server = make(**call)
        except (TypeError, ValueError, ClioSDKError) as exc:
            reason = re.sub(r"^McpServer '[^']*': ", "", str(exc))
            raise made.module.unreadable(
                made.node,
                f"This MCP server cannot be used: {reason}.".replace("..", "."),
                "Correct it.",
            ) from None
        entry = server.entry(self.plugin)
        return McpServerPart(
            name=server.name,
            entry=entry,
            settings=server.limits(),
            secrets=tuple(dict.fromkeys(s.variable for s in server.secrets.values())),
            files=tuple(files),
            file=made.module.file,
            line=made.line,
        )

    def _server_values(self, given: _Arguments, key: str) -> dict[str, Any]:
        values = given.given[key]
        if not isinstance(values, dict):
            given.refuse(key, f"`{key}` takes a mapping.", f'Write {key}={{"NAME": "..."}}.')
        found: dict[str, Any] = {}
        for name, value in values.items():
            if isinstance(value, Made):
                value = self.secret(value, given, key)
            elif not isinstance(value, str | PluginPath):
                given.refuse(key, f"`{key}` holds something that is not text.", "Write text.")
            found[name] = value
        return found

    @staticmethod
    def secret(value: Made, given: _Arguments, key: str) -> Secret:
        """The secret of the person's that ``Secret.env(NAME)`` names."""

        if value.path != "Secret.env" or not isinstance(value.arguments.get("name"), str):
            given.refuse(
                key,
                "A plugin names a secret, and the person gives its value."
                if value.path.startswith("Secret")
                else f"`{key}` holds something that is not text.",
                'Write Secret.env("DOCS_TOKEN"), with a name of your own.',
            )
        return Secret.env(value.arguments["name"])

    # ------------------------------------------------------------------- classes

    def flow(self, definition: Definition) -> FlowPart | None:
        """The flow a class is, or ``None``."""

        facts = class_facts(definition, ("Flow",), _FLOW_FIELDS)
        if facts is None:
            return None
        name, about, shape = (facts.text(key) for key in _FLOW_FIELDS)
        if not name:
            raise definition.module.unreadable(
                definition.node,
                f"The flow `{definition.name}` has no id.",
                'Write id = "..." in the class.',
            )
        return FlowPart(
            name=name,
            description=about or facts.doc,
            shape=shape,
            file=definition.module.file,
            line=definition.node.lineno,
            attr=definition.name,
        )

    def peer(self, definition: Definition) -> PeerPart | None:
        """The peer a class is, or ``None``."""

        facts = class_facts(definition, PEER_BASES)
        if facts is None:
            return None
        module, node = definition.module, definition.node
        base, protocol = PEER_BASES[facts.base]
        for name, entry in facts.fields.items():
            if not name.startswith("_") and not hasattr(base, name):
                raise Unreadable(
                    module.finding(
                        entry.node,
                        f"`{name}` is not something a peer can have.",
                        near(name, vars(base)) or "Remove it.",
                        FindingCode.plugin_attribute_unknown,
                    )
                )
        for problem in facts.unread.values():
            raise problem

        def refuse(name: str, message: str, fix: str) -> NoReturn:
            raise module.unreadable(facts.fields[name].node, message, fix)

        name = facts.text("id") or id_from(definition.name)
        if not valid_plugin_id(name):
            raise module.unreadable(
                facts.fields["id"].node if "id" in facts.fields else node,
                "This is not an id for a peer.",
                "Use lowercase letters, digits and single hyphens.",
            )
        args = facts.get("args") or ()
        if not isinstance(args, list | tuple) or not all(isinstance(a, str) for a in args):
            refuse("args", "`args` takes text.", 'Write args = ("acp",).')
        program, launcher = facts.text("command").strip(), facts.get("launcher") or {}
        if not isinstance(launcher, dict) or not all(
            isinstance(launcher.get(key, ""), str) for key in ("module", "attr")
        ):
            refuse(
                "launcher",
                "`launcher` takes a mapping with module and attr.",
                'Write launcher = {"module": "launchers/peer.py", "attr": "Launcher"}.',
            )
        started = str(launcher.get("module") or "")
        if started.endswith(".py"):
            at = facts.fields["launcher"].node
            if not self.path(started, module, at, start=self.modules.top).is_file():
                raise module.missing(at, f"There is no `{started}` in the plugin.")
        if protocol is PeerProtocol.acp and not program and not started:
            raise module.unreadable(
                node,
                f"`{definition.name}` does not say which program it is.",
                'Write command = "...", the name of the program.',
            )
        auth, address = facts.get("auth"), facts.text("card").strip()
        if address and (problem_text := card_problem(address, with_token=auth is not None)):
            refuse(
                "card",
                f"`card` {problem_text}.",
                'Write card = "https://host/agent", the address of the agent or of its card.',
            )
        secrets: tuple[str, ...] = ()
        if auth is not None:
            made = auth if isinstance(auth, Made) else Made("", module, facts.fields["auth"].node)
            given = _Arguments(replace(made, nodes={"auth": facts.fields["auth"].node}))
            secrets = (self.secret(made, given, "auth").variable,)
        named = facts.get("env") or ()
        if not isinstance(named, list | tuple) or not all(
            isinstance(entry, str) and entry.isidentifier() for entry in named
        ):
            refuse("env", "`env` takes names of variables.", 'Write env = ("NOTEBOOK_KEY",).')
        secrets = tuple(dict.fromkeys((*secrets, *named)))
        return PeerPart(
            name=name,
            title=facts.text("title"),
            description=facts.text("description") or facts.doc,
            protocol=protocol,
            address=address,
            command=(program, *args) if program else (),
            launcher=f"{started}:{launcher.get('attr') or ''}" if started else "",
            secrets=secrets,
            file=module.file,
            line=node.lineno,
            attr=definition.name,
        )

    # --------------------------------------------------------- what the manifest checks

    def view(self, made: Made) -> Part:
        """``Tab(...)``, ``Viewer(...)``, ``Mention(...)``, ``Setting(...)`` or ``SignIn(...)``, by
        the manifest's rules."""

        key = _KEYS[made.path]
        _Arguments(made).word("connection", Connection)
        row = {name: value for name, value in made.arguments.items() if value is not None}
        for name, value in row.items():
            if isinstance(value, tuple):
                row[name] = list(value)
            elif key == "mentions" and name in ("find", "describe"):
                row[name] = self._data_function(value, made, name)
            elif key == "tabs" and name == "sources" and isinstance(value, Mapping):
                row[name] = {
                    scheme: self._data_function(rows, made, name) for scheme, rows in value.items()
                }
        navigation = _Arguments(made).flag("navigation")
        row.pop("navigation", None)
        parts = self.checked(
            {"navigation": row} if navigation else {key: [row]}, made.module, made.node, made.nodes
        )
        part: Part = getattr(parts, key)[0]
        if page := getattr(part, "page", ""):
            node = made.nodes["page"]
            if not self.path(page, made.module, node).is_file():
                raise made.module.missing(node, f"There is no file `{page}` in the plugin.")
        return part.model_copy(update={"file": made.module.file, "line": made.line})

    def _data_function(self, value: Any, made: Made, name: str) -> str:
        """The name of the data function a ``Mention`` was given."""

        if isinstance(value, Definition) and decorator_of(value) == "view_data":
            part = self.function(value)
            assert part is not None
            return part.name
        raise made.module.unreadable(
            made.nodes[name],
            f"`{name}` takes a function with @view_data, not {describe(value)}.",
            f"Write the function in this plugin, and {name}=<its name>.",
        )

    def role(self, name: Any, value: Any, module: SourceModule, node: ast.AST) -> Part:
        """One entry of ``roles``: a name and its ``Role(...)``."""

        if not isinstance(name, str) or not isinstance(value, Made) or value.path != "Role":
            raise module.unreadable(
                node,
                "`roles` takes a Role for each name.",
                'Write roles = {"summary": Role("Writes the summary")}.',
            )
        given = _Arguments(value)
        row: dict[str, Any] = {"description": given.text("description", required=True)}
        row |= {"title": given.text("title")} if given.given.get("title") else {}
        row["kind"] = (given.word("kind", RoleKind) or RoleKind.text).value
        row["prefers"] = self.preferences(given.given.get("prefers"), value, "prefers")
        parts = self.checked({"roles": {name: row}}, value.module, value.node, value.nodes)
        return parts.roles[0].model_copy(update={"file": value.module.file, "line": value.line})

    def checked(
        self,
        ext: Mapping[str, Any],
        module: SourceModule,
        node: ast.AST,
        nodes: Mapping[str, ast.AST] | None = None,
    ) -> ManifestParts:
        """``ext``, one key of the manifest, held to the manifest's rules.

        Raises:
            Unreadable: A value is not right.
        """

        try:
            return manifest_parts(
                clio_extension({"extensions": {NAMESPACE: dict(ext)}}, self.plugin), self.plugin
            )
        except ManifestError as problem:
            found = problem.finding
            message = found.message.removeprefix(f"{self.plugin}: ").removeprefix(f"{NAMESPACE}.")
            message = re.sub(r"\[\d+\]", "", message)
            code = FindingCode.plugin_not_readable
            if found.code is FindingCode.plugin_path_outside:
                code = found.code
            about = re.match(r"[a-z]+\.(\w+)", message)
            at = (nodes or {}).get(about.group(1), node) if about else node
            fix = found.fix or "Correct the value."
            raise Unreadable(module.finding(at, f"{message}.", f"{fix}.", code)) from None

    # --------------------------------------------------------------------- values

    @staticmethod
    def word[Word: StrEnum](
        name: str, value: Any, kind: type[Word], module: SourceModule, node: ast.AST
    ) -> Word:
        """``value``, an entry of the attribute ``name``, which must be a name of ``kind``."""

        given = _Arguments(Made(name, module, node, {name: value}, {name: node}))
        return given.as_word(name, value, kind)

    def reference(self, value: Any, module: SourceModule, node: ast.AST) -> str:
        """A plugin another one names: its reference as text."""

        if isinstance(value, MarketplacePlugin):
            return value.ref
        try:
            if isinstance(value, str) and value.strip():
                return str(PluginRef.parse(value))
        except ValueError:
            pass
        raise module.unreadable(
            node,
            f"This takes plugins, and {describe(value)} is none.",
            'Write a plugin of clio.marketplace.default, or its id, such as "pdf@^1".',
        )

    @staticmethod
    def preferences(value: Any, made: Made | None, key: str = "") -> dict[str, Any]:
        """What ``Prefers(...)`` or ``Requires(...)`` says, as :mod:`clio.model` writes it."""

        if value is None:
            return {}
        assert made is not None
        kinds = {"Prefers": Prefers, "Requires": Requires}
        wanted = "Requires" if key == "model" else "Prefers"
        if not isinstance(value, Made) or value.path != wanted:
            raise made.module.unreadable(
                made.nodes.get(key, made.node),
                f"`{key}` takes {wanted}(...).",
                f"Write {key}={wanted}(...).",
            )
        given = _Arguments(value)
        if wanted == "Requires":
            for name in ("tool_calling", "vision"):
                given.flag(name)
            for name in ("context_tokens", "output_tokens"):
                given.count(name)
        else:
            for name in ("model", "provider", "effort", "role"):
                given.text(name)
        row = kinds[wanted](**value.arguments).to_dict()
        return {k: str(v) if isinstance(v, str) else v for k, v in row.items()}

    def path(
        self, written: str, module: SourceModule, node: ast.AST, *, start: Path | None = None
    ) -> Path:
        """The file or folder of the plugin an author named.

        Args:
            written: The path as written.
            module: The file it is written in.
            node: Where it is written.
            start: The folder it starts in. Default: the plugin's own.

        Raises:
            Unreadable: It is outside the plugin's folder.
        """

        source = self.modules.source
        base = start or source.base
        prefix = base.relative_to(source.base).as_posix() if base != source.base else ""
        try:
            return source.resolve(
                f"{prefix}/{written}" if prefix else written,
                file=module.file,
                line=getattr(node, "lineno", 0),
            )
        except SourceProblem as problem:
            raise Unreadable(problem.finding) from None


def host_parameters(
    module: SourceModule, function: ast.FunctionDef | ast.AsyncFunctionDef
) -> set[str]:
    """The parameters of ``function`` that are a ``PluginHost``."""

    found = set()
    arguments = function.args
    for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
        note = argument.annotation
        if isinstance(note, ast.Constant) and note.value == "PluginHost":
            found.add(argument.arg)
        elif isinstance(note, ast.Name | ast.Attribute):
            if module.what_is(note) == Name("PluginHost"):
                found.add(argument.arg)
    return found


def _reads_for_a_page(module: SourceModule, node: ast.AST) -> bool:
    """Whether a data function is ``async`` and takes a request and a ``PluginHost``."""

    if not isinstance(node, ast.AsyncFunctionDef):
        return False
    arguments = node.args
    count = len(arguments.posonlyargs) + len(arguments.args) + len(arguments.kwonlyargs)
    return count == 2 and len(host_parameters(module, node)) == 1


SKILL_FIX = (
    f"Start {SKILL_FILE} with a block between two --- lines that gives its name and description."
)


def read_skill(file: Path) -> tuple[str, str, str]:
    """``(name, description, problem)`` of a ``SKILL.md``."""

    from clio_agent.plugins.frontmatter import FrontmatterError, split_frontmatter  # noqa: PLC0415

    try:
        meta, _ = split_frontmatter(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
        return "", "", str(exc)
    name, about = skill_identity(meta)
    return name, about, skill_problem(name, about)


__all__ = [
    "PEER_BASES",
    "SKILL_FIX",
    "ClassFacts",
    "Field",
    "PartMaker",
    "class_facts",
    "class_fields",
    "class_value",
    "decorator_of",
    "describe",
    "host_parameters",
    "made_from",
    "read_skill",
    "summary",
]
