"""Pages a plugin shows: a :class:`Tab`, a :class:`Viewer` for files, and what they read.

::

    @view_data("structures")
    async def structures(request: dict, host: PluginHost):
        "The structures of the conversation."
        return [record.body for record in (await host.records.query("structure")).records]

    class Crystals(Plugin):
        "Shows crystal structures and their bond lengths."

        tabs = [Tab("structures", title="Structures", icon="box", page="views/structures.html")]
        viewers = [Viewer("crystal", title="Crystal", files=["*.cif"], page="views/crystal.html",
                          edits=True)]
        data = [structures]

A page is one HTML file of the plugin, in a frame that reaches CLIO by messages alone. A data
function gives it values: it reads and changes nothing, so it runs without asking.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import Any

from clio._paths import Place, placed
from clio._rules import path_problem
from clio.errors import PluginDefinitionError, PluginProblem
from clio.host import host_parameter
from clio.setting import NAME

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


@dataclass(frozen=True)
class Tab:
    """A tab beside the conversation, or the plugin's page in the left bar.

    It shows a ``page`` of the plugin, or a ``resource`` of one of its MCP servers.

    A page opens in a new conversation before its first message too, where it reads what the
    plugin kept in the workspace and calls no tools. There it can already follow the answer,
    which has nothing to say yet, and have CLIO listen: what the person says becomes the first
    message. When the class lists a capability of :data:`clio.host.WAITS_FOR_CONVERSATION`,
    such as ``calls``, the tab says that it starts with the first message.

    Attributes:
        id: Its name in the plugin: lowercase letters, digits and ``-``, at most 32.
        title: What the tab says, at most 40 characters.
        icon: The name of an icon.
        page: An HTML file, from the plugin's folder.
        resource: The address of an MCP server's own view, in place of a page.
        server: The server that has ``resource``; not needed when the plugin has one.
        titles: The title in other languages, such as ``{"es": "Estructuras"}``.
        navigation: ``True``: it is the plugin's page in the left bar, not a tab. A plugin
            has one.
        links: The schemes of the plugin's own links. ``[Run 3](bench://run-3)`` in a message or
            a file opens the tab with ``run-3`` as the place to show (``clio/focus``):
            ``["bench"]``.
        sources: The rows of a chart or table by the scheme of its ``dataUri``, each given by a
            data function of the plugin: ``{"bench": bench_rows}``. The function gets
            ``{"uri": "bench://runs"}`` and returns a list of rows. A view that shows them reads
            them again when they change.
    """

    id: str
    _: KW_ONLY
    title: str
    icon: str = ""
    page: str = ""
    resource: str = ""
    server: str = ""
    titles: Mapping[str, str] = field(default_factory=dict, hash=False)
    navigation: bool = False
    links: Sequence[str] = ()
    sources: Mapping[str, DataSpec] = field(default_factory=dict, hash=False)
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = checked_labels(self)
        if bool(self.page) == bool(self.resource):
            raise PluginDefinitionError(f"{where} shows a page or a resource: give one of the two")
        if self.server and not self.resource:
            raise PluginDefinitionError(f"{where}: server is where a resource is, and it has none")
        if self.page:
            _checked_page(where, self.page)
        if (self.links or self.sources) and (self.navigation or not self.page):
            raise PluginDefinitionError(f"{where}: links and sources are of a tab with a page")
        object.__setattr__(self, "links", checked_schemes(where, "links", self.links))
        checked_schemes(where, "sources", tuple(self.sources))
        for scheme, rows in self.sources.items():
            if not isinstance(rows, DataSpec):
                raise PluginDefinitionError(
                    f"{where}: sources: {scheme} is given by a function with @view_data; "
                    f"got {rows!r}"
                )


@dataclass(frozen=True)
class Viewer:
    """A page that opens files.

    Attributes:
        id: Its name in the plugin: lowercase letters, digits and ``-``, at most 32.
        title: Its name under **Open with**, at most 40 characters.
        files: The names of the files it opens, as patterns: ``["*.cif"]``.
        page: An HTML file, from the plugin's folder.
        companions: The files beside the open one that it reads too, as patterns.
        edits: ``True``: it can change the file, which the person saves.
        icon: The name of an icon.
        titles: The title in other languages, such as ``{"es": "Cristal"}``.
        default: ``True``: it asks to open its files before the person picks a viewer. CLIO
            heeds that from its own plugins; any other is under **Open with** until picked.
    """

    id: str
    _: KW_ONLY
    title: str
    files: Sequence[str]
    page: str
    companions: Sequence[str] = ()
    edits: bool = False
    icon: str = ""
    titles: Mapping[str, str] = field(default_factory=dict, hash=False)
    default: bool = False
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = checked_labels(self)
        object.__setattr__(self, "files", checked_patterns(where, "files", self.files))
        object.__setattr__(
            self, "companions", checked_patterns(where, "companions", self.companions)
        )
        if not self.files:
            raise PluginDefinitionError(f'{where} opens no files: files=["*.cif"]')
        _checked_page(where, self.page)
        for flag in ("edits", "default"):
            if not isinstance(getattr(self, flag), bool):
                raise PluginDefinitionError(f"{where}: {flag} is True or False")


@dataclass(frozen=True)
class ViewBytes:
    """Bytes a data function returns with their type, or a part of something larger.

    ``return ViewBytes(png, "image/png")``. A page takes 64 MiB at once, so a function over a
    large file gives the part its ``request`` asks for: ``ViewBytes(rows,
    "application/octet-stream", start=offset, size=total)``. The page has ``start`` and ``size``
    beside the bytes, and asks for the next part.

    Attributes:
        content: The bytes.
        media_type: What they are, such as ``image/png``.
        start: Where they start in the whole.
        size: The size of the whole, when they are a part of it.
    """

    content: bytes
    media_type: str = "application/octet-stream"
    _: KW_ONLY
    start: int = 0
    size: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.content, bytes | bytearray | memoryview):
            raise TypeError(f"ViewBytes takes bytes, not {type(self.content).__name__}")
        object.__setattr__(self, "content", bytes(self.content))
        if not re.fullmatch(r"[\w.+-]+/[\w.+-]+(;[ -~]*)?", self.media_type):
            raise ValueError(f"{self.media_type!r} is not a media type such as image/png")
        end = self.start + len(self.content)
        if self.start < 0 or (self.size is not None and end > self.size):
            raise ValueError("start and size are of the whole, and the bytes lie inside it")


@dataclass(frozen=True)
class DataSpec:
    """A function declared with :func:`view_data`."""

    name: str
    function: Callable[..., Any]

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.function(*args, **kwargs)

    @property
    def description(self) -> str:
        """The first paragraph of the function's docstring."""

        return " ".join((self.function.__doc__ or "").strip().split("\n\n")[0].split())


def view_data(name: str) -> Callable[[Callable[..., Any]], DataSpec]:
    """Declare a function a page reads by ``name``: ``async def study(request: dict, host:
    PluginHost)``.

    ``request`` holds what the page asked with. What it returns goes to the page: plain data,
    bytes, or :class:`ViewBytes`. A :class:`~clio.mentions.Mention` is answered by two of them. A page can follow it, and then gets a new value when something
    it read through ``host`` is another: a record, call, task or artifact, or the open file. It
    reads and does not change anything, so it needs no capability and never asks. What a page
    changes, it changes with one of the plugin's tools.
    """

    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise PluginDefinitionError(
            f"view_data({name!r}): a name is letters, digits, _ and -, starting with a letter, "
            'at most 64: @view_data("study")'
        )

    def wrap(function: Callable[..., Any]) -> DataSpec:
        shown = f"view_data({name!r})"
        needs = f"{shown} takes async def {name}(request: dict, host: PluginHost)"
        if not inspect.iscoroutinefunction(function):
            raise PluginDefinitionError(needs)
        try:
            host = host_parameter(function)
        except ValueError as exc:
            raise PluginDefinitionError(f"{shown}: {exc}") from exc
        others = [key for key in inspect.signature(function).parameters if key != host]
        if not host or len(others) != 1:
            raise PluginDefinitionError(needs)
        return DataSpec(name=name, function=function)

    return wrap


def checked_labels(view: Any) -> str:
    """Check the id, titles and icon of a tab, a viewer or a mention. Gives what an error about
    it starts with."""

    where = f"{type(view).__name__}({view.id!r})"
    if not isinstance(view.id, str) or not _ID.fullmatch(view.id):
        raise PluginDefinitionError(
            f"{where}: an id is lowercase letters, digits and -, at most 32"
        )
    if not isinstance(view.titles, Mapping):
        raise PluginDefinitionError(f'{where}: titles maps languages to text: {{"es": "..."}}')
    for text in (view.title, *view.titles.values()):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 40:
            raise PluginDefinitionError(f"{where} needs a title of 1 to 40 characters")
    if not isinstance(view.icon, str):
        raise PluginDefinitionError(f"{where}: icon is the name of an icon")
    return where


#: Addresses with a meaning of their own in CLIO, in A2UI or in a browser.
_TAKEN = frozenset(
    "about artifact blob data file ftp http https javascript mailto memory plugin-asset resource "
    "session tel ui workspace-file ws wss".split()
)


def scheme_problem(scheme: object) -> str:
    """What is wrong with a scheme of a plugin's own addresses; empty when nothing is."""

    if not isinstance(scheme, str) or not re.fullmatch(r"[a-z][a-z0-9-]{1,31}", scheme):
        return "is lowercase letters, digits and -, at most 32, such as bench"
    return "has a meaning of its own" if scheme in _TAKEN else ""


def checked_schemes(where: str, key: str, given: Sequence[str]) -> tuple[str, ...]:
    """``given`` once each, when they can be schemes of a plugin's addresses."""

    if isinstance(given, str):
        raise PluginDefinitionError(f'{where}: {key} is a list, such as ["bench"]')
    for scheme in given:
        if problem := scheme_problem(scheme):
            raise PluginDefinitionError(f"{where}: {key}: the scheme {scheme!r} {problem}")
    return tuple(dict.fromkeys(given))


def _checked_page(where: str, page: str) -> None:
    if not isinstance(page, str) or not page.lower().endswith((".html", ".htm")):
        raise PluginDefinitionError(
            f"{where}: page is an HTML file of the plugin, such as views/crystal.html; got {page!r}"
        )
    if problem := path_problem(page):
        raise PluginDefinitionError(
            f"{where}: page {page!r} {problem}.",
            problem=PluginProblem.plugin_path_outside,
            fix="Write it from the plugin's folder, such as views/crystal.html.",
        )


def checked_patterns(where: str, key: str, given: Sequence[str]) -> tuple[str, ...]:
    if isinstance(given, str) or not all(
        isinstance(text, str) and text.strip() and len(text) <= 100 and not set("/\\") & set(text)
        for text in given
    ):
        raise PluginDefinitionError(
            f'{where}: {key} lists patterns over a file\'s name, such as ["*.cif"], with no '
            f"folder; got {given!r}"
        )
    return tuple(dict.fromkeys(given))


__all__ = ["DataSpec", "Tab", "Viewer", "scheme_problem", "view_data"]
