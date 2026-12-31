"""``Plugin``: a class that lists what a plugin brings, and ``Pack``: a list of plugins.

::

    class LabSafety(Plugin):
        "Hides patient ids, and asks before deleting files."

        instructions = "Raw data is in raw/ and is never edited."
        tools = [list_runs]
        hooks = [hide_patient_ids, confirm_delete]

That is a whole plugin. Its id comes from the class name (``lab-safety``) and its description
from the docstring; a version is needed only to share it. Every attribute it may set belongs to
a module of :mod:`clio.definition`, which an ``Agent`` lists its own parts with too. Any other
is an error at the ``class`` statement, unless its name starts with an underscore.

CLIO reads such a class from its file and does not run it. :func:`declaration` gives the same of
a class that is here already.

A pack is a plugin whose content is only membership in other plugins::

    documents = Pack("documents", ["pdf", "docx", "xlsx", "pptx"])

Pack membership is removable; ``requires`` is a hard requirement whose removal also removes the
plugin that declares it.
"""

from __future__ import annotations

import sys
from typing import Any, ClassVar

from clio import definition
from clio._paths import Place, place, place_of
from clio._rules import SCRIPT_MARKETPLACE, id_from
from clio.definition import Owner, _lists, facts
from clio.errors import PluginDefinitionError, PluginProblem
from clio.model import Prefers, Requires
from clio.versions import PluginRef

#: The attributes whose lists hold decorated functions.
_FUNCTIONS = {"tools": "tool", "hooks": "hook", "commands": "command", "data": "view_data"}


class Plugin:
    """What a plugin brings, as class attributes: ``tools``, ``hooks``, ``skills``, ``tabs``
    and the others of the table below.

    Its ``id`` comes from the class name and its description from the docstring. An attribute no
    plugin has is an error, with the nearest name; one that starts with an underscore is the
    author's own.
    """

    id: ClassVar[str] = ""
    version: ClassVar[str] = ""
    requires: ClassVar[list[Any]] = []
    model: ClassVar[Requires | None] = None
    prefers: ClassVar[Prefers | None] = None
    kind: ClassVar[str] = "plugin"
    #: What an agent of a script that lists the class names it by.
    ref: ClassVar[str] = ""

    __definition_owner__: ClassVar[Owner] = Owner.plugin
    #: The line of the ``class`` statement; the folder of its file is the plugin's.
    __definition_place__: ClassVar[Place] = Place()

    def __init__(
        self,
        id: str | None = None,  # noqa: A002 - the design's public field name
        *,
        version: str | None = None,
        requires: list[str] | None = None,
        model: Requires | None = None,
        prefers: Prefers | None = None,
    ) -> None:
        # Instance form overrides the class attributes; the class form needs no call.
        if id is not None:
            self.__dict__["id"] = id
        if version is not None:
            self.__dict__["version"] = version
        if requires is not None:
            self.__dict__["requires"] = list(requires)
        if model is not None:
            self.__dict__["model"] = model
        if prefers is not None:
            self.__dict__["prefers"] = prefers

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.__module__ == __name__:
            return  # Pack
        cls.__definition_place__ = Place(place().file, getattr(cls, "__firstlineno__", 0))
        if "id" not in cls.__dict__:
            cls.id = id_from(cls.__name__)
        known = facts.ATTRIBUTES if cls.kind == "pack" else definition.attributes(Owner.plugin)
        definition.check_names(cls, cls.__dict__, known)
        definition.check(cls)
        cls.ref = f"{SCRIPT_MARKETPLACE}/{cls.id}" if cls.kind == "plugin" else ""

    def describe(self) -> dict[str, Any]:
        """The declaration as data, read by the loader."""

        return declaration(self)


class Pack(Plugin):
    """A plugin whose content is only membership in other plugins."""

    members: ClassVar[list[Any]] = []
    kind: ClassVar[str] = "pack"

    def __init__(
        self,
        id: str | None = None,  # noqa: A002 - the design's public field name
        members: list[str] | None = None,
        *,
        version: str | None = None,
        requires: list[str] | None = None,
    ) -> None:
        super().__init__(id, version=version, requires=requires)
        if members is not None:
            self.__dict__["members"] = list(members)


def declaration(plugin: type[Plugin] | Plugin) -> dict[str, Any]:
    """What ``plugin`` declares, as the JSON form of ``PluginDeclaration``
    (``clio_agent/plugins/declaration.py``), which the server checks.

    CLIO's class reader gives the same from the plugin's file, without importing it. The parts
    are in the order of the class: its attributes, and what each lists. What is wrong with the
    files the class names, and a decorated function that no list has, are in ``findings``; what
    only the text of a file shows is for the reader and ``plugin check`` to say.

    Raises:
        PluginDefinitionError: ``plugin`` is neither a plugin class nor one's instance.
    """

    cls = plugin if isinstance(plugin, type) else type(plugin)
    if not issubclass(cls, Plugin) or plugin is Plugin or plugin is Pack:
        raise PluginDefinitionError(f"{plugin!r} is not a plugin")
    found: dict[str, Any] = {"kind": cls.kind, "description": _description(cls)}
    for name in facts.ATTRIBUTES:
        found |= facts.declare(plugin, name)
    parts: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    needs: list[str] = []
    attributes = definition.attributes(Owner.plugin)
    listed = [name for klass in reversed(cls.__mro__) for name in klass.__dict__]
    for name in dict.fromkeys(listed):
        module = attributes.get(name)
        if module is None or module is facts:
            continue
        said = dict(module.declare(cls, name))
        parts += said.pop("parts", [])
        findings += said.pop("findings", [])
        needs += said.pop("requires", [])
        found |= said
    have = {PluginRef.parse(ref).id for ref in found["requires"]}
    more = sorted(ref for ref in set(needs) if PluginRef.parse(ref).id not in have)
    found["requires"] = [*found["requires"], *more]
    return {**found, "parts": parts, "findings": [*findings, *_not_listed(cls)]}


def _description(cls: type) -> str:
    """The first paragraph of the class's own docstring."""

    if cls.__module__ == __name__:  # Pack("documents", [...])
        return ""
    return " ".join((cls.__dict__.get("__doc__") or "").strip().split("\n\n")[0].split())


def _not_listed(cls: type) -> list[dict[str, Any]]:
    """A finding for each decorated function of the class's module that no class there lists."""

    module = sys.modules.get(cls.__module__)
    names = vars(module) if module is not None else {}
    attributes = definition.attributes(Owner.plugin)
    kinds = {name: attributes[name].HOLDS for name in _FUNCTIONS}
    listed = {
        id(entry)
        for value in names.values()
        if isinstance(value, type)
        for name in _FUNCTIONS
        for _klass, entries in definition.declared(value, name)
        if isinstance(entries, list | tuple)
        for entry in entries
    }
    found = []
    for value in names.values():
        function: Any = getattr(value, "function", None)
        if id(value) in listed or getattr(function, "__module__", None) != cls.__module__:
            continue
        for name, holds in kinds.items():
            if isinstance(value, holds):
                where = _lists.at(cls, place_of(function))
                found.append(
                    {
                        "code": PluginProblem.plugin_part_not_listed.value,
                        "message": f"`{function.__name__}` has @{_FUNCTIONS[name]} and is in no "
                        "list, so nothing uses it.",
                        "fix": f"Add it to `{name}` of the class.",
                        **where,
                    }
                )
    return found


def declaration_of(value: Any) -> Plugin | None:
    """Return the :class:`Plugin` declared by ``value`` (a subclass or an instance)."""

    if isinstance(value, Plugin):
        return value
    if isinstance(value, type) and issubclass(value, Plugin) and value not in (Plugin, Pack):
        return value()
    return None


__all__ = ["Pack", "Plugin", "declaration", "declaration_of"]
