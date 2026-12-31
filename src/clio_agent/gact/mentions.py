"""What plugins add to what ``@`` can name (``mentions`` of a plugin's class).

A mention with ``files`` is about places inside files of those types: ``@run.h5::/entry/data``.
It is there for every plugin that is accepted and applies to the conversation, as its viewers
are, so a file is looked into the same way before a conversation has a plugin. One without is a
kind of its own, a group in the menu, and is there where the conversation's agent carries the
plugin.

Both are answered by data functions of the plugin (:class:`~clio_agent.gact.views.data.DataRun`):
they read, change nothing, and never have the person asked anything. ``find`` runs while the
person types; what it cannot list is a row of ``degradations`` beside the rows, which the menu
shows. ``describe`` runs once, when the message is accepted, and what it says is kept with the
message (:mod:`clio_agent.gact.context_references`).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from clio_agent.gact.context_reference_domain import ContextReferenceError
from clio_agent.gact.context_reference_file_io import file_media_type
from clio_agent.gact.context_reference_result import reference_result
from clio_agent.tools.request_locale import localized

if TYPE_CHECKING:
    from clio_agent.gact.views.data import DataRun
    from clio_agent.plugin_host import ServerHost
    from clio_agent.plugins.records import MentionRecord, PluginRecord

__all__ = [
    "PLACE_SEPARATOR",
    "PLUGIN_ITEM",
    "Described",
    "MentionRow",
    "describe_item",
    "describe_place",
    "find_items",
    "find_places",
    "mention_rows",
    "split_place",
]

logger = logging.getLogger(__name__)

#: The reference kind of a thing a plugin named: ``ref_id`` is ``<plugin>/<mention>/<item>``.
PLUGIN_ITEM = "plugin_item"
#: Between a file and a place in it: a single ``:`` would clash with a Windows drive.
PLACE_SEPARATOR = "::"
#: A list is waited for this long, and what is picked a little longer: the message waits for it.
FIND_SECONDS = 10.0
DESCRIBE_SECONDS = 20.0
#: The most rows of one list: what is typed narrows it down.
MAX_FOUND = 1000
#: The most the agent is told of one picked thing.
MAX_DESCRIBED = 4000
_MAX_REASON = 300


class MentionReason(StrEnum):
    """Why a mention gave no list or no description."""

    #: Its function raised, or gave back something else than it should.
    mention_failed = "mention_failed"
    mention_timed_out = "mention_timed_out"
    #: The plugin is not in the conversation, or has no such mention.
    mention_unknown = "mention_unknown"


class MentionRow(BaseModel):
    """What the app knows of one mention: a group of its menu, or the files it looks into."""

    model_config = ConfigDict(frozen=True)

    #: ``<plugin>/<mention>``.
    id: str
    plugin: str
    plugin_title: str
    title: str
    titles: dict[str, str]
    icon: str
    files: list[str]


class Found(BaseModel):
    """One row of what ``find`` gave."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=2000)
    title: str = Field(default="", max_length=400)
    detail: str = Field(default="", max_length=400)
    inside: bool = False


class Described(BaseModel):
    """What ``describe`` gave: what the agent reads about the picked thing."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    title: str = Field(default="", max_length=400)
    #: A file of the workspace the agent is given with it.
    file: str = ""


_FOUND = TypeAdapter(list[Found])


class _Failed(Exception):  # noqa: N818 - its message is what the person reads
    def __init__(self, reason: MentionReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class _Mention:
    """One mention, and where it runs."""

    app: Any
    workspace_id: str
    session_id: str
    record: PluginRecord
    part: MentionRecord

    @property
    def id(self) -> str:
        return f"{self.record.id}/{self.part.id}"

    @property
    def title(self) -> str:
        return localized(self.part.titles, self.part.title)

    @property
    def plugin_title(self) -> str:
        from clio_agent.gact.views.catalog import plugin_title  # noqa: PLC0415 - loads with a view

        return plugin_title(self.record)

    def host(self, function: str, file: Path | None) -> ServerHost:
        """The host its function runs with. It reads stores."""
        from clio_agent.gact.views.data import plugin_declaration  # noqa: PLC0415
        from clio_agent.plugin_host import HostAccess, OpenedFile, host_for  # noqa: PLC0415

        root = Path(self.record.root)
        return host_for(
            self.record.id,
            None,
            self.session_id,
            app=self.app,
            access=HostAccess.data,
            workspace=self.workspace_id,
            call="",
            turn="",
            part=function,
            declaration=plugin_declaration(root),
            marketplace=self.record.marketplace,
            root=root,
            file=OpenedFile({file.name: file}, file_media_type(file)) if file else None,
            asks=False,
        )

    def run(
        self, function: str, request: Mapping[str, Any], seconds: float, file: Path | None
    ) -> DataRun:
        from clio_agent.gact.views.data import DataRun  # noqa: PLC0415

        return DataRun(lambda: self.host(function, file), function, request, seconds)

    def failed(self, function: str, exc: Exception) -> _Failed:
        """Why a function gave nothing, in its own words where it has some."""
        logger.warning("mention failed mention=%s function=%s", self.id, function, exc_info=exc)
        if isinstance(exc, _Failed):
            return exc
        if isinstance(exc, TimeoutError):
            return _Failed(MentionReason.mention_timed_out, "it took too long")
        said = " ".join(str(exc).split()) or type(exc).__name__
        return _Failed(MentionReason.mention_failed, said[:_MAX_REASON])


def split_place(root: Path, ref_id: str) -> tuple[str, str]:
    """``data/run.h5::/entry/data`` as the file and the place in it; no place in a file whose
    own name has ``::``."""

    file, separator, place = ref_id.partition(PLACE_SEPARATOR)
    if not separator or not place or (root / ref_id).is_file():
        return ref_id, ""
    return file, place


# -- which there are ------------------------------------------------------------------------


def _all(app: Any, workspace_id: str, session_id: str) -> list[_Mention]:
    """Those of files, then the kinds of the conversation's own plugins."""

    from clio_agent.gact.views.catalog import applied_plugins, carried_plugins  # noqa: PLC0415

    files = applied_plugins(app, workspace_id, session_id)
    carried = carried_plugins(app, session_id) if session_id else []
    return [
        _Mention(app, workspace_id, session_id, record, part)
        for records, places in ((files, True), (carried, False))
        for record in records
        for part in record.mentions
        if bool(part.files) is places
    ]


def mention_rows(app: Any, workspace_id: str, session_id: str) -> list[MentionRow]:
    """What plugins add to ``@`` in a conversation, or in a workspace with none."""

    return [
        MentionRow(
            id=found.id,
            plugin=found.record.id,
            plugin_title=found.plugin_title,
            title=found.title,
            titles=dict(found.part.titles),
            icon=found.part.icon,
            files=list(found.part.files),
        )
        for found in _all(app, workspace_id, session_id)
    ]


def _of_file(app: Any, workspace_id: str, session_id: str, name: str) -> _Mention | None:
    """The mention that looks into files of this name: CLIO's own plugins come first."""

    from clio_agent.gact.views.selection import matches_file_pattern  # noqa: PLC0415

    for found in _all(app, workspace_id, session_id):
        if any(matches_file_pattern(pattern, name) for pattern in found.part.files):
            return found
    return None


def _of_id(app: Any, workspace_id: str, session_id: str, wanted: str) -> _Mention | None:
    rows = _all(app, workspace_id, session_id)
    return next((found for found in rows if not found.part.files and found.id == wanted), None)


# -- while the person types -----------------------------------------------------------------


async def _found(
    mention: _Mention, text: str, file: Path | None, row: Callable[[Found], dict[str, Any]]
) -> dict[str, Any]:
    """The rows for ``text``, or why there are none: never an error of the server's."""

    function = mention.part.find
    try:
        value = await mention.run(function, {"text": text}, FIND_SECONDS, file).answered()
        found = await asyncio.to_thread(_checked_rows, function, value)
    except Exception as exc:
        failed = mention.failed(function, exc)
        problem = {
            "reason": failed.reason.value,
            "workspace_id": mention.workspace_id,
            "detail": str(failed),
            "mention": mention.id,
            "plugin_title": mention.plugin_title,
        }
        return {"references": [], "degradations": [problem]}
    return {"references": [row(item) for item in found[:MAX_FOUND]], "degradations": []}


def _checked_rows(function: str, value: Any) -> list[Found]:
    try:
        return _FOUND.validate_python(value)
    except ValidationError as exc:
        raise _Failed(
            MentionReason.mention_failed,
            f"{function} gives a list of rows with id, title, detail and inside: {_first(exc)}",
        ) from exc


def _first(exc: ValidationError) -> str:
    error = exc.errors()[0]
    where = ".".join(map(str, error["loc"]))
    return f"{where}: {error['msg']}" if where else error["msg"]


async def find_items(
    app: Any, workspace_id: str, session_id: str, mention_id: str, text: str
) -> dict[str, Any]:
    """The things of the kind ``mention_id`` that fit ``text``."""

    mention = await asyncio.to_thread(_of_id, app, workspace_id, session_id, mention_id)
    if mention is None:
        problem = {
            "reason": MentionReason.mention_unknown.value,
            "workspace_id": workspace_id,
            "detail": "no plugin of this conversation has it",
            "mention": mention_id,
            "plugin_title": mention_id.partition("/")[0],
        }
        return {"references": [], "degradations": [problem]}

    def row(item: Found) -> dict[str, Any]:
        return reference_result(
            kind=PLUGIN_ITEM,
            ref_id=f"{mention.id}/{item.id}",
            label=item.title or item.id,
            detail=item.detail,
            media_type="text/plain",
            revision="",
            navigation={
                "mention": mention.id,
                "item": item.id,
                "group": mention.title,
                "icon": mention.part.icon,
            },
        )

    return await _found(mention, text, None, row)


async def find_places(
    app: Any, workspace_id: str, session_id: str, query: str, open_file: Callable[[str], Path]
) -> dict[str, Any] | None:
    """The places a mention such as ``run.h5::/entry/da`` is about; ``None``: no plugin here
    looks into such a file, or it is no such mention.

    Args:
        app: The app.
        workspace_id: The workspace the file is in.
        session_id: The conversation it is typed in; empty for none yet.
        query: What was typed after ``@``.
        open_file: Gives the path of a file of the workspace, or raises that it may not be read.
    """

    file_id, separator, text = query.partition(PLACE_SEPARATOR)
    if not separator or not file_id:
        return None
    name = file_id.rpartition("/")[2]
    mention = await asyncio.to_thread(_of_file, app, workspace_id, session_id, name)
    if mention is None:
        return None
    path = await asyncio.to_thread(open_file, file_id)

    def row(item: Found) -> dict[str, Any]:
        return reference_result(
            kind="workspace_file",
            ref_id=f"{file_id}{PLACE_SEPARATOR}{item.id}",
            label=f"{path.name} › {item.id}",
            detail=item.detail,
            revision="",
            media_type=file_media_type(path),
            navigation={
                "path": file_id,
                "locator": item.id,
                **({"title": item.title} if item.title else {}),
                **({"inside": "true"} if item.inside else {}),
            },
        )

    return await _found(mention, text, path, row)


# -- when the message is accepted -----------------------------------------------------------


def _describe(
    mention: _Mention, item: str, file: Path | None, refuse: Callable[[str], ContextReferenceError]
) -> Described:
    function = mention.part.describe
    run = mention.run(function, {"id": item}, DESCRIBE_SECONDS, file)
    try:
        value = contextvars.Context().run(run.value)  # a data function runs in no turn
        try:
            said = Described.model_validate(value)
        except ValidationError as exc:
            raise _Failed(
                MentionReason.mention_failed,
                f"{function} gives text, title and file: {_first(exc)}",
            ) from exc
    except Exception as exc:
        failed = mention.failed(function, exc)
        raise refuse(f"{mention.plugin_title} could not describe it: {failed}") from exc
    if len(said.text) > MAX_DESCRIBED:
        said = said.model_copy(update={"text": f"{said.text[: MAX_DESCRIBED - 1]}…"})
    return said


def _refusal(kind: str, ref_id: str) -> Callable[[str], ContextReferenceError]:
    def refuse(message: str) -> ContextReferenceError:
        return ContextReferenceError(
            status_code=422,
            error="context_ref_invalid",
            message=f"@{ref_id.rpartition('/')[2] if kind == PLUGIN_ITEM else ref_id}: {message}",
            details={"ref_kind": kind, "ref_id": ref_id},
            recoverable=True,
        )

    return refuse


def describe_place(
    app: Any, workspace_id: str, session_id: str, path: Path, ref_id: str, place: str
) -> str:
    """What the agent reads about ``place`` in the file ``path``. Not for an event loop's thread.

    Raises:
        ContextReferenceError: There is no such place, or no plugin here that looks into it.
    """

    refuse = _refusal("workspace_file", ref_id)
    mention = _of_file(app, workspace_id, session_id, path.name)
    if mention is None:
        raise refuse(f"no plugin of this conversation looks into a file such as {path.name}")
    return _describe(mention, place, path, refuse).text


@dataclass(frozen=True)
class DescribedItem:
    """A picked thing of a plugin's own kind, for the record of the message."""

    mention: str
    plugin: str
    plugin_title: str
    #: What the plugin calls the kind.
    group: str
    icon: str
    item: str
    said: Described


def describe_item(app: Any, workspace_id: str, session_id: str, ref_id: str) -> DescribedItem:
    """What ``ref_id`` (``<plugin>/<mention>/<item>``) is. Not for an event loop's thread.

    Raises:
        ContextReferenceError: The conversation does not have the plugin, or it has no such thing.
    """

    refuse = _refusal(PLUGIN_ITEM, ref_id)
    plugin, _, rest = ref_id.partition("/")
    name, _, item = rest.partition("/")
    mention = _of_id(app, workspace_id, session_id, f"{plugin}/{name}")
    if mention is None or not item:
        raise refuse(f"this conversation has no plugin {plugin!r} that adds {name!r} to @")
    return DescribedItem(
        mention=mention.id,
        plugin=plugin,
        plugin_title=mention.plugin_title,
        group=mention.part.title,
        icon=mention.part.icon,
        item=item,
        said=_describe(mention, item, None, refuse),
    )
