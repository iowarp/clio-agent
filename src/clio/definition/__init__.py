"""What an agent class may define beyond its plugins. To add an attribute, add a module here.

This is where a capability registers a definition attribute (``instructions``,
``skills``, ``tools``, ...) and what it adds to the record a script sends to the server.
No list is kept: :func:`modules` finds every module of this package, and
:class:`clio.agent.Agent` consults them. A module is plain constants and functions; only ``ATTRIBUTES`` is required::

    # src/clio/definition/skills.py
    ATTRIBUTES = {"skills": "knowledge the script brings itself"}     # name: meaning

    def check(cls, name, value): ...    # raise AgentDefinitionError at the class statement
    def content(cls, plugin): ...       # files added to the plugin the script brings
    def record(cls): ...                # a dict added to what PUT /v1/agents/script gets
    def describe(cls): ...              # "1 skill", for the banner's agent line; or ""

``check(cls, name, value)``
    Runs when a class that sets the attribute itself is defined.
``content(cls, plugin)``
    Puts files into the script plugin (:class:`clio.script_plugin.ScriptPlugin`), which
    travels in the record's ``content``. For what a plugin can hold as files.
``record(cls)``
    Fields added to the record of ``cls`` before its checksum is taken, whichever form it
    has (a whole spec, or a shipped agent plus changes); ``{}`` for none. It cannot replace
    a field the record already has. :func:`declared` reads an attribute along the class
    chain. The server refuses a field it does not know, so its side comes with the module.

A folder with a ``SKILL.md`` imports as a skill once this package is loaded, which
``import clio`` does (:mod:`clio._skill_imports`).

Changing one of these attributes makes a different agent, so an instance or a run that
names one is a ``TypeError`` that says to subclass.
"""

from __future__ import annotations

from functools import cache
from types import ModuleType
from typing import Any

from clio import _skill_imports
from clio._discovery import load_modules

HOOKS = frozenset({"check", "content", "describe", "record"})

_skill_imports.install()

#: Attributes the SDK's plan names that no module here handles yet. Setting one is an
#: error, not a definition that silently does nothing. A module that registers one of
#: these names takes it over; leave this set as it is.
PLANNED = frozenset({"instructions", "skills", "tools", "hooks", "mcp", "subagents"})


@cache
def modules() -> tuple[ModuleType, ...]:
    """The modules of this package, in name order."""

    return load_modules(__name__, "ATTRIBUTES", HOOKS)


def attributes() -> set[str]:
    """Every definition attribute registered here, or planned."""

    return {name for module in modules() for name in module.ATTRIBUTES} | PLANNED


def problem(cls: type) -> str:
    """What is wrong with the attributes ``cls`` itself sets; empty when nothing is.

    A module's own ``check`` raises instead.
    """

    own = cls.__dict__
    handled: set[str] = set()
    for module in modules():
        handled |= set(module.ATTRIBUTES)
        for name in module.ATTRIBUTES:
            if name in own and hasattr(module, "check"):
                module.check(cls, name, own[name])
    early = sorted((PLANNED - handled) & set(own))
    if not early:
        return ""
    return (
        f"{cls.__name__} sets {early[0]!r}, which this version of CLIO does not support in a "
        "script yet. Put it in a plugin, and name the plugin in plugins."
    )


def added(cls: type) -> dict[str, Any]:
    """The fields the modules here add to the record of ``cls``."""

    from clio import script_plugin  # noqa: PLC0415 - it packs what these modules give it

    content = script_plugin.record(cls)
    fields: dict[str, Any] = {"content": content} if content else {}
    for module in modules():
        if hasattr(module, "record"):
            for key, value in module.record(cls).items():
                if key in fields:
                    raise TypeError(f"{module.__name__} adds {key!r}, which another module adds")
                fields[key] = value
    return fields


def described(cls: type) -> list[str]:
    """What the banner says the script itself brings to ``cls``."""

    texts = [module.describe(cls) for module in modules() if hasattr(module, "describe")]
    return [text for text in texts if text]


def declared(cls: type, name: str) -> list[tuple[type, Any]]:
    """Every class of ``cls``'s chain that sets ``name`` itself, base first, with its value."""

    chain = reversed(cls.__mro__)
    return [(klass, klass.__dict__[name]) for klass in chain if name in klass.__dict__]


__all__ = [
    "HOOKS",
    "PLANNED",
    "added",
    "attributes",
    "declared",
    "described",
    "modules",
    "problem",
]
