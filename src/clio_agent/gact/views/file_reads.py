"""``clio/file/read``: the bytes of the file a view has open, of its companions and artifacts.

``GET .../openings/{opening}/file`` answers one range as a raw body, so a file of any size is
read in pieces and never held whole. ``ETag`` is the file's version, which changes when its
content does, and ``Content-Range`` its size. The app names the file as the page did, by what
it is to the opening, and never by a path.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Response
from pydantic import RootModel

from clio_agent.gact.views.contract import ArtifactSource, OpenedFile, WorkspaceFileSource
from clio_agent.gact.views.page_source import PageSourceError
from clio_agent.gact.views.protocol import (
    MAX_TRANSFER_BYTES,
    ArtifactFile,
    CompanionFile,
    FileTarget,
    ViewErrorReason,
    ViewProtocolError,
    read_model,
)

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView

__all__ = [
    "artifact_file",
    "file_path",
    "folder_file",
    "opened_paths",
    "read_file",
    "still_holds",
]

_RANGE = re.compile(r"bytes=(\d{1,18})-(\d{1,18})")


class _Target(RootModel[FileTarget]):
    """The file a query names."""


@dataclass(frozen=True)
class _Found:
    """What a target names, and where its bytes are."""

    facts: OpenedFile
    path: Path


def _gone(what: str) -> ViewProtocolError:
    return ViewProtocolError(ViewErrorReason.not_found, f"There is no {what} here.")


def artifact_file(app: Any, workspace_id: str, artifact: str) -> str:
    """The workspace path of the file a version of an artifact is of, while the file still holds
    that version; empty when it does not, or there is none."""
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    found = get_registry(app).get_by_artifact_id(artifact)
    if found is None or found[0].workspace_id != workspace_id or not found[1].path:
        return ""
    root = Path(str(app.state.workspaces.get(workspace_id).root_path)).resolve()
    path = Path(found[1].path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return ""
    return path.relative_to(root).as_posix() if still_holds(path, found[1].sha256 or "") else ""


def folder_file(app: Any, view: OpenView) -> str:
    """The workspace path of the open file, whose companions are beside it; empty for a file that
    is in no folder of the workspace, such as an earlier version of one."""
    if isinstance(view.file, WorkspaceFileSource):
        return view.file.path
    if isinstance(view.file, ArtifactSource):
        return artifact_file(app, view.opening.workspace_id, view.file.id)
    return ""


def _beside(app: Any, view: OpenView, name: str) -> Path:
    """A file of the open file's folder, as CLIO shows it to the person."""
    from clio_agent.gact.routes.workspace_file_read import (  # noqa: PLC0415
        readable_workspace_file,
    )

    folder = folder_file(app, view).rpartition("/")[0]
    path = f"{folder}/{name}" if folder else name
    try:
        return readable_workspace_file(app, view.opening.workspace_id, path, whole_file=False)
    except HTTPException as exc:
        raise _gone(f"file {name}") from exc


def file_path(app: Any, view: OpenView) -> Path:
    """Where the open file is.

    Raises:
        ViewProtocolError: ``not_found``.
    """
    source, opened = view.file, view.opening.file
    if source is None or opened is None:
        raise _gone("open file")
    if isinstance(source, WorkspaceFileSource):
        return _beside(app, view, opened.name)
    if isinstance(source, ArtifactSource):
        return _artifact(app, view, source.id).path
    store = getattr(app.state, "resource_store", None)
    record = store.get(view.opening.workspace_id, source.id) if store is not None else None
    if store is None or record is None:
        raise _gone(f"file {opened.name}")
    return Path(store.content_path(record))


def opened_paths(app: Any, view: OpenView) -> Mapping[str, Path]:
    """The open file and its companions by the names the page has, the open one first."""
    from clio_agent.gact.views.openings import file_facts  # noqa: PLC0415 - it needs this

    if view.opening.file is None:
        return {}
    if not folder_file(app, view):
        return {view.opening.file.name: file_path(app, view)}
    opened, companions = file_facts(app, view)
    beside = {row.name: _beside(app, view, row.name) for row in companions}
    return {opened.name: file_path(app, view), **beside}


@lru_cache(maxsize=512)
def _kept(path: Path, changed: int, size: int, digest: str) -> bool:
    """Whether a file still has the content that was recorded, worked out once for each state."""
    del changed, size
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def still_holds(path: Path, digest: str) -> bool:
    """Whether a file has the content of ``digest``, a sha256."""
    held = path.stat()
    return bool(digest) and _kept(path, held.st_mtime_ns, held.st_size, digest)


def _artifact(app: Any, view: OpenView, artifact: str) -> _Found:
    """One version of an artifact of the opening's workspace, checked against its hash."""
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.artifacts.wire import mime_for  # noqa: PLC0415
    from clio_agent.gact.routes.artifacts import _serve_bytes  # noqa: PLC0415

    found = get_registry(app).get_by_artifact_id(artifact)
    if found is None or found[0].workspace_id != view.opening.workspace_id:
        raise _gone(f"artifact {artifact}")
    record, version = found
    try:
        # The one place that knows where an artifact's bytes are; only the reader differs.
        path = _serve_bytes(app, record, version, consume=lambda path, *_: Path(path))
    except HTTPException as exc:
        raise _gone(f"copy of {record.name} that can be read") from exc
    held = path.stat()
    if version.sha256 and not still_holds(path, version.sha256):
        raise ViewProtocolError(
            ViewErrorReason.file_changed, f"{record.name} changed since this version was kept."
        )
    return _Found(
        OpenedFile(
            name=record.name.replace("\\", "/").rpartition("/")[2],
            media_type=mime_for(version, record.name, app=app, workspace_id=record.workspace_id),
            size=held.st_size,
            version=version.artifact_id,
        ),
        path,
    )


def _located(app: Any, view: OpenView, target: FileTarget) -> _Found:
    from clio_agent.gact.views.openings import on_disk  # noqa: PLC0415 - it needs this

    opened = view.opening.file
    if isinstance(target, ArtifactFile):
        return _artifact(app, view, target.uri.removeprefix("artifact:"))
    if isinstance(target, CompanionFile):
        # Only what the viewer declares: a page must not list the folder by guessing names.
        path = opened_paths(app, view).get(target.name)
        if path is None or opened is None or target.name == opened.name:
            raise _gone(f"companion {target.name}")
        return _Found(on_disk(path), path)
    if isinstance(view.file, ArtifactSource):
        return _artifact(app, view, view.file.id)
    path = file_path(app, view)
    if opened is None or isinstance(view.file, WorkspaceFileSource):
        return _Found(on_disk(path), path)
    return _Found(opened, path)


def _read(app: Any, view: OpenView, target: FileTarget, span: str, version: str) -> Response:
    match = _RANGE.fullmatch(span)
    start, end = (int(part) for part in match.groups()) if match else (1, 0)
    if end < start:
        raise ViewProtocolError(ViewErrorReason.invalid_request, "Range is bytes=<first>-<last>.")
    if end - start >= MAX_TRANSFER_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large, f"One read is at most {MAX_TRANSFER_BYTES} bytes."
        )
    try:
        found = _located(app, view, target)
        with found.path.open("rb") as stream:
            stream.seek(start)
            data = stream.read(end - start + 1)
    except OSError as exc:
        raise _gone("such file") from exc
    facts = found.facts
    if version and version != facts.version:
        raise ViewProtocolError(
            ViewErrorReason.file_changed, f"{facts.name} has changed since it was read."
        )
    held = f"{start}-{start + len(data) - 1}" if data else "*"
    return Response(
        data,
        status_code=206,
        media_type="application/octet-stream",
        headers={
            "Content-Range": f"bytes {held}/{facts.size}",
            "ETag": f'"{facts.version}"',
            "X-Clio-Media-Type": facts.media_type,
            "Cache-Control": "no-store",
        },
    )


async def read_file(
    app: Any, view: OpenView, target: Mapping[str, str], *, span: str, version: str
) -> Response:
    """Answer one range of one file of the view.

    Args:
        app: The app.
        view: The opening.
        target: The fields of a ``FileTarget``.
        span: The request's ``Range``.
        version: Its ``If-Match`` without the quotes, empty for any version.

    Raises:
        ViewProtocolError: ``invalid_request``, ``too_large``, ``not_found`` or
            ``file_changed``.
    """
    from clio_agent.gact.artifacts.references import (  # noqa: PLC0415
        ReferenceResolutionError,
        resolve_reference,
    )

    named = read_model(_Target, "file", dict(target)).root
    if isinstance(named, ArtifactFile):
        workspace = view.opening.workspace_id
        try:
            row = await resolve_reference(app, named.uri, session_workspace_id=workspace)
        except ReferenceResolutionError as exc:
            raise _gone(f"artifact {named.uri}") from exc
        named = ArtifactFile(kind="artifact", uri=f"artifact:{row['artifact_id']}")
    try:
        return await asyncio.to_thread(_read, app, view, named, span, version)
    except PageSourceError as exc:
        raise _gone("such file") from exc
