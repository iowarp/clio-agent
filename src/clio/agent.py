"""``Agent``: a flow, an identity and a set of plugins.

An agent is a class. What it is made of comes from plugins, and a subclass is a new
agent with an identity of its own::

    class Triage(Agent):
        '''A bug triager that reproduces a report, finds its root cause and fixes it.'''

        plugins = ["workspace", "shell"]        # added to what Agent carries

    class Careful(Triage):
        '''A bug triager that reads and proposes, and never runs a command.'''

        without = ["shell"]                     # dropped from what Triage carries

``plugins`` adds and ``without`` drops, along the whole class chain. A class is checked
when it is defined, so a mistake is a traceback at the ``class`` statement.

An instance is a configuration: ``Triage(model=..., max_turns=40)`` changes how the
agent runs, never what it is (:mod:`clio.settings`).

:meth:`Agent.spec` flattens the class chain into a frozen :class:`AgentSpec` with a
checksum. That spec, stored at install, is the runtime contract. Plugins are referenced
by id with a version range. :meth:`Agent.wire` is what a script sends to a server: the
spec, or, below a shipped agent, that agent plus the script's changes.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from clio import definition
from clio._rules import id_from
from clio.errors import AgentDefinitionError
from clio.flow import Flow
from clio.model import Prefers, Requires
from clio.settings import DEFINITION, check_settings, known_settings
from clio.versions import PluginRef, VersionRangeError, parse_version, valid_plugin_id

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from clio.running import AgentSession, AsyncAgentSession
    from clio.serve import Serving
    from clio_agent.client.aio import AsyncRunStream
    from clio_agent.client.control import RunStream
    from clio_agent.client.results import RunResult

CORE_PLUGIN = "core"
#: Long-term memory and session recall: carried by every agent, removable by a delta.
MEMORY_PLUGIN = "memory"
#: CLIO's own documentation for the installed version: carried by every agent, removable.
GUIDE_PLUGIN = "guide"
#: /capture and /optimize: sessions into the person's plugins; requires guide, removable.
BUILDER_PLUGIN = "builder"
#: The private package a marketplace's agent modules import under starts with this.
MARKETPLACE_MODULES = "_clio_marketplace_"
#: What CLIO ships, and the private packages it imports installed plugins and marketplaces
#: under. Their classes keep loading whatever they were written with.
_PACKAGED = ("clio.", "_clio_")


def _checksum(body: dict[str, Any]) -> str:
    """The sha256 of a record's canonical JSON; stored specs carry it."""

    blob = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PluginSelection:
    """One plugin the agent carries, with the class level that added it."""

    ref: PluginRef
    layer: str

    def to_dict(self) -> dict[str, Any]:
        return {"ref": str(self.ref), "layer": self.layer}


@dataclass(frozen=True)
class AgentSpec:
    """The frozen, flattened definition of an agent."""

    id: str
    version: str
    name: str
    role: str
    description: str
    flow: dict[str, Any]
    plugins: tuple[PluginSelection, ...]
    layers: tuple[str, ...]
    requires: dict[str, Any] = field(default_factory=dict)
    prefers: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    #: What a class dropped with ``without`` and carries no more, so that a plugin that
    #: requires one of them does not bring it back.
    dropped: tuple[str, ...] = ()

    def body(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "role": self.role,
            "description": self.description,
            "flow": self.flow,
            "plugins": [selection.to_dict() for selection in self.plugins],
            "layers": list(self.layers),
            "requires": self.requires,
            "prefers": self.prefers,
            "source": self.source,
            **({"dropped": list(self.dropped)} if self.dropped else {}),
        }

    @property
    def checksum(self) -> str:
        return _checksum(self.body())

    def to_dict(self) -> dict[str, Any]:
        return {**self.body(), "checksum": self.checksum}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentSpec":
        """Read a stored spec, checking its checksum.

        One stored with ``bare: true``, as CLIO 0.9.7 wrote some, is read as the
        agent that means the same now (:func:`from_bare`).

        Raises:
            AgentDefinitionError: The spec is not the one its checksum was taken from.
        """

        spec = cls(
            id=str(data["id"]),
            version=str(data.get("version") or ""),
            name=str(data.get("name") or ""),
            role=str(data.get("role") or ""),
            description=str(data.get("description") or ""),
            flow=dict(data.get("flow") or {"id": "react", "options": {}}),
            plugins=tuple(
                PluginSelection(PluginRef.parse(row["ref"]), str(row.get("layer") or ""))
                for row in data.get("plugins") or []
            ),
            layers=tuple(str(layer) for layer in data.get("layers") or []),
            requires=dict(data.get("requires") or {}),
            prefers=dict(data.get("prefers") or {}),
            source=str(data.get("source") or ""),
            dropped=tuple(str(plugin) for plugin in data.get("dropped") or []),
        )
        bare = {"bare": True} if data.get("bare") else {}
        expected = str(data.get("checksum") or "")
        if expected and expected != _checksum({**spec.body(), **bare}):
            raise AgentDefinitionError(f"agent spec {spec.id!r} checksum mismatch")
        return from_bare(spec) if bare else spec


def from_bare(spec: AgentSpec) -> AgentSpec:
    """The agent a ``bare = True`` definition means now: no plugins and no role.

    ``bare`` stripped an agent's plugins and prompt when it ran. It is gone, since an
    agent may carry no plugins; stored definitions and marketplaces that still use it
    are read through here, so their model keeps seeing only the conversation.
    """

    return replace(spec, plugins=(), role="")


def _flow_selection(value: Any) -> dict[str, Any]:
    if isinstance(value, Flow):
        return value.reference()
    if isinstance(value, type) and issubclass(value, Flow):
        return {"id": value.id, "options": {}}
    text = str(value or "").strip()
    if not text:
        raise AgentDefinitionError("agent flow must name a flow id")
    return {"id": text, "options": {}}


def _first_sentence(doc: str) -> str:
    """A docstring's first sentence, ready to follow "You are {name}, "."""

    paragraph = " ".join(doc.strip().split("\n\n", 1)[0].split())
    sentence = re.split(r"(?<=[.!?])\s+(?=[A-Z])", paragraph, maxsplit=1)[0].rstrip(".")
    # An acronym keeps its case: "HDF5 reader", never "hDF5 reader".
    if sentence[1:2].isupper():
        return sentence
    return sentence[:1].lower() + sentence[1:]


def _refs(klass: type, attribute: str) -> list[PluginRef]:
    """The parsed references of ``klass``'s own ``plugins`` or ``without``.

    An entry is a string reference, or a plugin object or ``Plugin`` class, which carries its
    own as ``ref``.
    """

    where = f"{klass.__name__}.{attribute}"
    declared = klass.__dict__.get(attribute)
    if declared is None:
        return []
    if not isinstance(declared, (list, tuple)):
        raise AgentDefinitionError(f"{where} must be a list of plugins; got {declared!r}")
    refs: dict[str, PluginRef] = {}
    for entry in declared:
        text = entry if isinstance(entry, str) else getattr(entry, "ref", None)
        if not isinstance(text, str) or not text:
            raise AgentDefinitionError(
                f"{where} holds {entry!r}; name a plugin by id, import it from "
                "clio.marketplace.default, or list a Plugin class. Of a Pack, list the members"
            )
        try:
            ref = PluginRef.parse(text)
        except VersionRangeError as exc:
            raise AgentDefinitionError(f"{where}: {exc}") from exc
        if ref.id in refs:
            raise AgentDefinitionError(f"{where} lists {ref.id!r} more than once")
        refs[ref.id] = ref
    return list(refs.values())


def _flatten(chain: list[type]) -> tuple[dict[str, PluginSelection], list[str]]:
    """The plugins a class chain (base first) carries by id, and its layers."""

    carried: dict[str, PluginSelection] = {}
    layers: list[str] = []
    for klass in chain:
        own = klass.__dict__
        if own.get("plugins") is None and own.get("without") is None:
            continue
        # A derived id is not a layer name: stored specs name such a class by its name.
        named = "" if own.get("__derived_id__") else own.get("id")
        layer = str(named or ("agent" if klass is Agent else klass.__name__))
        layers.append(layer)
        for ref in _refs(klass, "without"):
            carried.pop(ref.id, None)
        for ref in _refs(klass, "plugins"):
            previous = carried.get(ref.id)
            if previous is None:
                carried[ref.id] = PluginSelection(ref, layer)
            elif ref.range or ref.marketplace:
                # Restating a plugin with a range or marketplace narrows it; bare adds nothing.
                carried[ref.id] = PluginSelection(ref, previous.layer)
    return carried, layers


def _dropped(chain: list[type], carried: dict[str, PluginSelection]) -> tuple[str, ...]:
    """What the classes of ``chain`` drop, less what one of them added again."""

    ids = {ref.id for klass in chain for ref in _refs(klass, "without")}
    return tuple(sorted(ids - set(carried)))


def _provider(cls: type, attribute: str) -> type:
    """The class in ``cls``'s chain that gives ``attribute`` its value."""

    return next(klass for klass in cls.__mro__ if attribute in klass.__dict__)


_DEFAULTS_LOCK = threading.Lock()


def _default_instance(cls: type[Agent]) -> Agent:
    """The instance a call on the class itself uses, made once per class."""

    with _DEFAULTS_LOCK:
        existing = cls.__dict__.get("_default_instance")
        if existing is None:
            existing = cls()
            cls._default_instance = existing
        return cast(Agent, existing)


class _Running[Returned]:
    """``Agent.run`` and its siblings: usable on the class and on an instance.

    Forwards to the function of the same name in ``module``, imported on call so that
    defining an agent loads nothing that runs one.
    """

    def __init__(self, name: str, module: str = "clio.running") -> None:
        self._name, self._module = name, module

    def __get__(self, instance: Agent | None, owner: type[Agent]) -> Callable[..., Returned]:
        name, module = self._name, self._module

        def call(*args: Any, **kwargs: Any) -> Returned:
            does = getattr(importlib.import_module(module), name)
            agent = instance if instance is not None else _default_instance(owner)
            return cast("Returned", does(agent, *args, **kwargs))

        call.__name__ = name
        call.__qualname__ = f"{owner.__name__}.{name}"
        return call


class Agent:
    """Base class of every agent: ``core``, ``memory``, ``guide`` and ``builder``.

    A subclass may drop any of them with ``without``. Without ``core`` the agent has none
    of CLIO's guidelines, tools or context additions; with no plugins at all its system
    prompt is its role alone, and with ``role = ""`` too it has no system message.

    A subclass gets an ``id`` from its class name, and a ``role`` from its docstring's
    first sentence, unless it sets them. A shipped agent (:mod:`clio.marketplace.default`)
    carries ``__shipped__ = "<marketplace>/<id>"``, the reference it already has on a
    server.
    """

    id: ClassVar[str] = ""
    version: ClassVar[str] = "0.0.0"
    name: ClassVar[str] = ""
    role: ClassVar[str] = ""
    description: ClassVar[str] = ""
    flow: ClassVar[Any] = "react"
    #: Added to what the parent class carries: ids, references or imported plugins.
    plugins: ClassVar[list[Any]] = [CORE_PLUGIN, MEMORY_PLUGIN, GUIDE_PLUGIN, BUILDER_PLUGIN]
    #: Dropped from what the parent class carries.
    without: ClassVar[list[Any]] = []
    requires: ClassVar[Requires] = Requires()
    prefers: ClassVar[Prefers] = Prefers()

    __definition_owner__: ClassVar[definition.Owner] = definition.Owner.agent
    #: Whether ``id`` came from the class name; a marketplace registers written ids only.
    __derived_id__: ClassVar[bool] = False
    _default_instance: ClassVar[Agent | None] = None

    #: How to run it: see the function of the same name in :mod:`clio.running`.
    run: _Running[RunResult] = _Running("run")
    stream: _Running[RunStream] = _Running("stream")
    session: _Running[AgentSession] = _Running("session")
    close: _Running[None] = _Running("close")
    arun: _Running[Coroutine[Any, Any, RunResult]] = _Running("arun")
    astream: _Running[AsyncRunStream] = _Running("astream")
    asession: _Running[Coroutine[Any, Any, AsyncAgentSession]] = _Running("asession")
    #: How to offer it to others, over A2A or ACP: see :mod:`clio.serve`.
    serve: _Running[Serving] = _Running("serve", "clio.serve")
    aserve: _Running[Coroutine[Any, Any, Serving]] = _Running("aserve", "clio.serve")

    def __init__(self, **settings: Any) -> None:
        """Configure the agent.

        Args:
            **settings: Any setting ``clio.settings.known_settings()`` lists.

        Raises:
            TypeError: A name is part of the agent's definition, or is not a setting.
        """

        check_settings(type(self).__name__, settings)
        vars(self).update(settings)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._complete_identity()
        cls._check_definition()
        cls._check_names()

    @classmethod
    def _complete_identity(cls) -> None:
        """Fill in what the class did not write, from its name and docstring."""

        own = cls.__dict__
        derived = "id" not in own
        cls.__derived_id__ = derived
        if derived:
            cls.id = id_from(cls.__name__)
            if "name" not in own:
                cls.name = cls.__name__
        doc = (own.get("__doc__") or "").strip()
        if "role" not in own and doc:
            cls.role = _first_sentence(doc)
        if "__shipped__" in own:
            return
        # A shipped agent's name, version and description are its own, not a subclass's.
        if "__shipped__" in _provider(cls, "name").__dict__:
            cls.name = str(cls.id)
        if "__shipped__" in _provider(cls, "version").__dict__:
            cls.version = Agent.version
        if doc and "__shipped__" in _provider(cls, "description").__dict__:
            cls.description = doc

    @classmethod
    def _check_definition(cls) -> None:
        """Raise what is wrong with this class that can be known without a server."""

        name = cls.__name__
        if cls.id and not valid_plugin_id(str(cls.id)):
            raise AgentDefinitionError(
                f"{name}.id is {cls.id!r}; an agent id is lowercase letters and digits, "
                "joined by single hyphens or dots, at most 64 characters"
            )
        added = {ref.id for ref in _refs(cls, "plugins")}
        dropped = [ref.id for ref in _refs(cls, "without")]
        both = [plugin for plugin in dropped if plugin in added]
        if both:
            raise AgentDefinitionError(
                f"{name} lists {both[0]!r} in both plugins and without; keep it in one"
            )
        # A marketplace written before ``bare`` was removed is read by its loader.
        if "bare" in cls.__dict__ and not cls.__module__.startswith(MARKETPLACE_MODULES):
            carried = ", ".join(repr(str(plugin)) for plugin in Agent.plugins)
            raise AgentDefinitionError(
                f"{name} sets bare, which is gone. For a model that sees only the "
                f'conversation, write without = [{carried}] and role = "", or subclass '
                "clio.marketplace.default.BareboneAgent"
            )
        definition.check(cls)
        inherited, _layers = _flatten(cls._chain()[:-1])
        for plugin in dropped:
            if plugin not in inherited:
                raise AgentDefinitionError(
                    f"{name}.without names {plugin!r}, which {name} does not inherit. "
                    f"It inherits: {', '.join(inherited)}."
                )

    @classmethod
    def _check_names(cls) -> None:
        """Raise an attribute nothing reads, such as ``tolls``. A method, a class and a name
        that starts with an underscore are the author's own."""

        if cls.__module__.startswith(_PACKAGED):
            return
        odd = [
            name
            for name, value in cls.__dict__.items()
            if not name.startswith("_")
            and name not in DEFINITION
            and not callable(value)
            and not hasattr(type(value), "__get__")
            and not any(hasattr(base, name) for base in cls.__bases__)
        ]
        known = {*definition.attributes(definition.Owner.agent), *DEFINITION}
        if not set(odd) - known:
            return
        try:
            known |= set(known_settings())
        except ModuleNotFoundError:
            return  # a plugin's own process has no clio_agent, and runs no agent
        definition.check_names(cls, odd, known)

    @classmethod
    def _chain(cls) -> list[type]:
        """The agent classes this one is built from, base first."""

        return [klass for klass in reversed(cls.__mro__) if issubclass(klass, Agent)]

    @classmethod
    def spec(cls) -> AgentSpec:
        """Flatten the class chain into a frozen :class:`AgentSpec`."""

        if cls is Agent or not cls.id:
            raise AgentDefinitionError(f"{cls.__name__} must set a non-empty id")
        carried, layers = _flatten(cls._chain())
        requires = cls.requires if isinstance(cls.requires, Requires) else Requires()
        prefers = cls.prefers if isinstance(cls.prefers, Prefers) else Prefers()
        return AgentSpec(
            id=str(cls.id),
            version=str(cls.version or "0.0.0"),
            name=str(cls.name or cls.id),
            role=str(cls.role or ""),
            description=str(cls.description or (cls.__doc__ or "").strip()),
            flow=_flow_selection(cls.flow),
            plugins=tuple(carried.values()),
            layers=tuple(layers),
            requires=requires.to_dict(),
            prefers=prefers.to_dict(),
            source=_source_name(cls),
            dropped=_dropped(cls._chain(), carried),
        )

    @classmethod
    def wire(cls) -> dict[str, Any]:
        """The record a script sends to a server to define this agent there.

        A class built only from the script's own classes is sent whole: its spec. A class
        below a shipped agent is sent as that agent plus the script's changes, so the
        server applies them to its own, possibly newer, copy of the agent.

        Raises:
            AgentDefinitionError: The class is itself a shipped agent, which the server
                already has, or sets what cannot be sent as a change.
        """

        shipped = next((klass for klass in cls.__mro__ if "__shipped__" in klass.__dict__), None)
        if shipped is None:
            return _signed(cls, cls.spec().body())
        parent = cast("type[Agent]", shipped)
        reference = str(shipped.__dict__["__shipped__"])
        if shipped is cls:
            raise AgentDefinitionError(
                f"{cls.__name__} is a shipped agent: the server has it as {reference!r}"
            )
        spec, base = cls.spec(), parent.spec()
        carried = {str(selection.ref) for selection in base.plugins}
        kept = {selection.ref.id for selection in spec.plugins}
        body: dict[str, Any] = {
            "id": spec.id,
            "version": spec.version,
            "name": spec.name,
            "role": spec.role,
            "description": spec.description,
            "extends": f"{reference}@^{parse_version(base.version)[0]}",
            "add": [str(row.ref) for row in spec.plugins if str(row.ref) not in carried],
            "remove": [row.ref.id for row in base.plugins if row.ref.id not in kept],
            "source": "script",
        }
        for attribute in ("flow", "requires", "prefers"):
            provider = _provider(cls, attribute)
            if provider is not Agent and "__shipped__" not in provider.__dict__:
                body[attribute] = getattr(spec, attribute)
        return _signed(cls, body)


def _signed(cls: type[Agent], body: dict[str, Any]) -> dict[str, Any]:
    """The record ``body`` of ``cls`` with what :mod:`clio.definition` adds, and its checksum."""

    more = definition.added(cls)
    if taken := sorted(set(more) & set(body)):
        raise TypeError(f"a module of clio.definition replaces {taken[0]!r} of an agent's record")
    body = {**body, **more}
    return {**body, "checksum": _checksum(body)}


def _source_name(cls: type) -> str:
    """``agents.<module>.<Class>``: where in its marketplace an agent is defined.

    A marketplace's agent modules import under a private package named after
    the install location; that prefix is not part of the agent's identity.
    """

    module = cls.__module__
    if module.startswith(MARKETPLACE_MODULES):
        module = module.split(".", 1)[1] if "." in module else module
    return f"{module}.{cls.__qualname__}"
