"""What an agent or a plugin class may list. To add a kind of part, add a module here.

:class:`clio.agent.Agent` and :class:`clio.plugin.Plugin` list what they bring as class
attributes (``tools``, ``hooks``, ``skills``, ...). Each attribute belongs to one module of this
package. No list of them is kept: :func:`modules` finds every module, and the two classes
consult them. A module is plain constants and functions::

    # src/clio/definition/commands.py
    ATTRIBUTES = {"commands": "functions a person runs by typing their name"}  # name: meaning
    APPLIES_TO = PLUGIN                           # AGENT, PLUGIN or BOTH
    HOLDS = (CommandSpec,)                        # what its list holds, for "put it in commands"

    def check(owner, name, value): ...            # raise at the class statement
    def declare(owner, name): ...                 # what a plugin's declaration says of it
    def content(owner, sink): ...                 # the files a script sends for it
    def record(owner): ...                        # fields added to an agent's record
    def describe(owner): ...                      # "1 command", for the banner; or ""

``ATTRIBUTES`` and ``APPLIES_TO`` are required, and so is ``declare`` where a plugin has the
attribute, so that nothing a plugin lists can be left out of what a person is shown. ``owner``
is the class, of either kind.

``check(owner, name, value)``
    Runs when a class that sets the attribute itself is defined. It raises :func:`refuse`,
    which is an ``AgentDefinitionError`` or a ``PluginDefinitionError`` as the owner is.
``declare(owner, name)``
    The fields of ``PluginDeclaration`` (``clio_agent/plugins/declaration.py``) that the
    attribute gives: its own, or rows of ``parts``, ``findings`` and ``requires``, to which
    every attribute may add. A field left out has its
    default. :func:`clio.plugin.declaration` puts them together, and the server's class reader
    gives the same from the file alone.
``content(owner, sink)``
    Puts files into the plugin that travels with a script (:class:`Sink`). A part CLIO calls
    the script for goes as data, its function staying there. A part that a script cannot bring
    is refused here.
``record(owner)``
    Fields added to the record of an agent before its checksum is taken, whichever form it
    has (a whole spec, or a shipped agent plus changes); ``{}`` for none. It cannot replace
    a field the record already has. The server refuses a field it does not know, so its side
    comes with the module.

:func:`declared` reads an attribute along the class chain. An attribute that no module has is
an error that names the nearest one (:func:`check_names`).

A folder with a ``SKILL.md`` imports as a skill once this package is loaded, which
``import clio`` does (:mod:`clio._skill_imports`).

Changing one of these attributes makes a different agent, so an instance or a run that
names one is a ``TypeError`` that says to subclass.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from enum import StrEnum
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

from clio import _skill_imports
from clio._discovery import load_modules
from clio.errors import AgentDefinitionError, PluginDefinitionError, PluginProblem

HOOKS = frozenset({"check", "content", "declare", "describe", "record"})

_skill_imports.install()


class Owner(StrEnum):
    """The kind of class that lists something."""

    agent = "agent"
    plugin = "plugin"


AGENT = frozenset({Owner.agent})
PLUGIN = frozenset({Owner.plugin})
BOTH = AGENT | PLUGIN


class Sink(Protocol):
    """The files that travel with a script (:class:`clio.script_plugin.ScriptPlugin`)."""

    #: The id of the agent or plugin they are of.
    agent_id: str
    #: What the manifest says about each MCP server.
    servers: dict[str, dict[str, Any]]

    def add(self, path: str, data: str | bytes, *, executable: bool = False) -> None:
        """Add one file at ``path``."""

    def add_tree(self, source: Path, to: str) -> None:
        """Add a file, or a folder with everything in it."""


def owner_of(cls: type) -> Owner:
    """Whether ``cls`` is an agent or a plugin."""

    return Owner(cls.__definition_owner__)  # type: ignore[attr-defined]


def refuse(
    owner: type, message: str, *, problem: PluginProblem | None = None, fix: str = ""
) -> Exception:
    """The error of a mistake in ``owner``, to raise: each kind of class has its own."""

    if owner_of(owner) is Owner.plugin:
        return PluginDefinitionError(message, problem=problem, fix=fix)
    return AgentDefinitionError(f"{message} {fix}" if fix else message)


@cache
def modules(owner: Owner = Owner.agent) -> tuple[ModuleType, ...]:
    """The modules of this package whose attributes ``owner`` can have, in name order."""

    found = load_modules(__name__, "ATTRIBUTES", HOOKS)
    for module in found:
        applies = getattr(module, "APPLIES_TO", None)
        if applies not in (AGENT, PLUGIN, BOTH):
            raise TypeError(f"{module.__name__} must define APPLIES_TO: AGENT, PLUGIN or BOTH")
        if Owner.plugin in applies and not hasattr(module, "declare"):
            raise TypeError(f"{module.__name__} must define declare, since a plugin can have it")
    return tuple(module for module in found if owner in module.APPLIES_TO)


def attributes(owner: Owner) -> dict[str, ModuleType]:
    """Every attribute registered here that ``owner`` can have, with its module."""

    return {name: module for module in modules(owner) for name in module.ATTRIBUTES}


def check(cls: type) -> None:
    """Raise what is wrong with the attributes ``cls`` itself sets."""

    own = cls.__dict__
    for name, module in attributes(owner_of(cls)).items():
        if name in own and hasattr(module, "check"):
            module.check(cls, name, own[name])


#: What an author may write for an attribute that has another name, and what to do instead.
_INSTEAD = {
    Owner.plugin: {
        "description": "Write it as the docstring of the class.",
        "mcp_servers": "Write `mcp`.",
        "name": "Write `title`, or leave it out: it comes from the name of the class.",
        "plugins": "Write `requires` for the plugins it needs.",
        "role": "Write `instructions` for text the agent reads.",
        "servers": "Write `mcp`.",
        "without": "Only an agent drops a plugin.",
    },
    Owner.agent: {},
}


def check_names(cls: type, names: Iterable[str], known: Iterable[str]) -> None:
    """Refuse the first of ``names`` that is not in ``known``: nothing would read it.

    Args:
        cls: The class that sets them.
        names: The attributes to look at. One that starts with ``_`` is the author's own.
        known: What a class of its kind can have.
    """

    known = set(known)
    kind = owner_of(cls)
    for name in names:
        if name in known or name.startswith("_"):
            continue
        shown = "an agent" if kind is Owner.agent else "a plugin"
        fix = _INSTEAD[kind].get(name, "")
        near = difflib.get_close_matches(name, sorted(known), n=1)
        if not fix and near:
            fix = f"Did you mean `{near[0]}`?"
        elif not fix and kind is Owner.agent and name in attributes(Owner.plugin):
            fix = "List it on a Plugin class, and name that plugin in `plugins`."
        elif not fix:
            fix = f"A name of your own starts with an underscore: `_{name}`."
        raise refuse(
            cls,
            f"{cls.__name__}: `{name}` is not something {shown} can have.",
            problem=PluginProblem.plugin_attribute_unknown,
            fix=fix,
        )


def added(cls: type) -> dict[str, Any]:
    """The fields the modules here add to the record of the agent ``cls``."""

    from clio import script_plugin  # noqa: PLC0415 - it packs what these modules give it

    content = script_plugin.record(cls)
    fields: dict[str, Any] = {"content": content} if content else {}
    for module in modules(Owner.agent):
        if hasattr(module, "record"):
            for key, value in module.record(cls).items():
                if key in fields:
                    raise TypeError(f"{module.__name__} adds {key!r}, which another module adds")
                fields[key] = value
    return fields


def described(cls: type) -> list[str]:
    """What the banner says ``cls`` itself brings."""

    found = [module for module in modules(owner_of(cls)) if hasattr(module, "describe")]
    return [text for module in found if (text := module.describe(cls))]


def declared(cls: type, name: str) -> list[tuple[type, Any]]:
    """Every class of ``cls``'s chain that sets ``name`` itself, base first, with its value."""

    chain = reversed(cls.__mro__)
    return [(klass, klass.__dict__[name]) for klass in chain if name in klass.__dict__]


__all__ = [
    "AGENT",
    "BOTH",
    "HOOKS",
    "PLUGIN",
    "Owner",
    "Sink",
    "added",
    "attributes",
    "check",
    "check_names",
    "declared",
    "described",
    "modules",
    "owner_of",
    "refuse",
]
