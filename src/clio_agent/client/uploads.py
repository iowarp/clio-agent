"""The files and images a script gives a run, as the parts of its message.

* A file the server can already read, because it is in the session's workspace, is
  referenced (a ``context_ref`` part).
* Any other file on this machine is uploaded in resumable chunks and attached (a
  ``resource_ref`` part), which is what makes files work against a remote server.
* An image is sent in the message itself (an ``image`` part).
"""

from __future__ import annotations

import base64
import logging
import mimetypes
import os
import time
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from clio_agent.client.errors import ClioAPIError, ClioConnectionError, ConflictError, UploadFailed

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")

FileArg = str | os.PathLike[str]

_CHUNK_BYTES = 8 * 1024 * 1024  # the server's default cap; a lower one is learned from its refusal
_RESUME_ATTEMPTS = 5
_READY_TIMEOUT_S = 60.0


def message_parts(
    client: ClioClient,
    text: str,
    *,
    files: Sequence[FileArg] | None = None,
    images: Sequence[FileArg] | None = None,
    workspace_id: str = "",
    workspace_root: str = "",
) -> list[dict[str, Any]]:
    """The prompt as message parts, uploading what the server cannot see.

    A relative path is looked for in the workspace first and then in the current folder.
    One that is in neither is sent as a workspace path, and the server answers for it
    (on a remote server it may well be there).

    Raises:
        FileNotFoundError: An absolute path outside the workspace that does not exist here.
        UploadFailed: The server could not make an uploaded file ready.
        ClioAPIError: The server refused an upload; the error is its own.
    """

    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    shared = client._in_process or client.options.is_local
    for given in _as_list(files, "files"):
        path = os.path.expanduser(os.fspath(given))
        reference, outside = _locate(path, workspace_root, shared=shared)
        if reference is not None:
            parts.append({"type": "context_ref", "ref_kind": "workspace_file", "ref_id": reference})
        else:
            parts.append(upload_file(client, workspace_id, outside))
    parts.extend(image_part(image) for image in _as_list(images, "images"))
    return parts


def _as_list(given: Sequence[FileArg] | None, name: str) -> list[FileArg]:
    if isinstance(given, str | os.PathLike):
        raise TypeError(f"{name} takes a list of paths; write {name}=[{os.fspath(given)!r}]")
    return list(given or [])


def _locate(path: str, root: str, *, shared: bool) -> tuple[str | None, str]:
    """``(workspace reference, "")`` for a file the server can read in the workspace, else
    ``(None, file to upload)``."""

    if shared and root:
        candidate = os.path.realpath(os.path.join(root, path))
        inside = _relative_to(candidate, os.path.realpath(root))
        found = os.path.exists(candidate)
        if inside is not None and (found or os.path.isabs(path)):
            return inside, ""
        if found:  # it is named in the workspace and lives outside it
            return None, candidate
    if os.path.exists(path):
        return None, path
    if os.path.isabs(path):
        return (_relative_to(path, root) if root else None), path
    return path.replace(os.sep, "/"), ""


def _relative_to(path: str, root: str) -> str | None:
    """``path`` under ``root`` with forward slashes, or ``None`` when it is not under it."""

    try:
        relative = os.path.relpath(path, root)
    except ValueError:  # another drive
        return None
    outside = relative == os.pardir or relative.startswith(os.pardir + os.sep)
    return None if outside or os.path.isabs(relative) else relative.replace(os.sep, "/")


def image_part(image: FileArg) -> dict[str, Any]:
    """An image file, or an ``http(s)`` / ``data:`` URL, as a message part."""

    text = os.fspath(image)
    if text.startswith(("https://", "http://", "data:")):
        return {"type": "image", "url": text}
    path = os.path.expanduser(text)
    media_type = mimetypes.guess_type(path)[0] or ""
    if not media_type.startswith("image/"):
        raise ValueError(f"images takes image files; {text} is not one. Pass it in files=[...].")
    with open(path, "rb") as source:
        data = base64.b64encode(source.read()).decode("ascii")
    return {
        "type": "image",
        "data": data,
        "media_type": media_type,
        "name": os.path.basename(path),
    }


def upload_file(client: ClioClient, workspace_id: str, path: str) -> dict[str, Any]:
    """Upload ``path`` to the workspace and return the part that attaches it."""

    if os.path.isdir(path):
        raise IsADirectoryError(
            f"files takes files; {path} is a folder. List its files, or run with "
            "workspace= set to it."
        )
    size = os.path.getsize(path)
    name = os.path.basename(path)
    created = client.resources.create(
        workspace_id,
        name=name,
        size=size,
        media_type=mimetypes.guess_type(path)[0] or "",
        upload_id=uuid.uuid4().hex,
    )
    resource_id = str(created["id"])
    if size:
        _send(client, workspace_id, resource_id, path, size)
    ready = _await_ready(client, workspace_id, resource_id, path)
    return {
        "type": "resource_ref",
        "resource_id": resource_id,
        "resource_revision": str(ready.get("revision") or 1),
        "name": name,
    }


def _send(client: ClioClient, workspace_id: str, resource_id: str, path: str, size: int) -> None:
    """Send the file's bytes, resuming at the server's offset after a dropped request."""

    offset, chunk, attempts = 0, _CHUNK_BYTES, _RESUME_ATTEMPTS
    with open(path, "rb") as source:
        while offset < size:
            source.seek(offset)
            data = source.read(chunk)
            if not data:
                raise UploadFailed(path, "uploading", f"{path} got shorter while it was uploaded.")
            try:
                offset = client.resources.append(workspace_id, resource_id, offset, data)
            except ClioConnectionError as exc:
                if attempts <= 0:
                    raise
                attempts -= 1
                logger.warning("upload of %s interrupted (%s); resuming", path, exc)
                offset = client.resources.offset(workspace_id, resource_id)
            except ConflictError as exc:
                if exc.error != "upload_conflict" or attempts <= 0:
                    raise
                attempts -= 1  # a chunk whose reply was lost had arrived
                offset = client.resources.offset(workspace_id, resource_id)
            except ClioAPIError as exc:
                cap = int(exc.details.get("max_chunk_bytes") or 0)
                if exc.error != "upload_chunk_too_large" or not 0 < cap < chunk:
                    raise
                chunk = cap


def _await_ready(
    client: ClioClient, workspace_id: str, resource_id: str, path: str
) -> dict[str, Any]:
    deadline = time.monotonic() + _READY_TIMEOUT_S
    while True:
        record = client.resources.get(workspace_id, resource_id)
        state = str(record.get("state") or "")
        if state == "ready":
            return record
        if state != "uploading":
            why = str(record.get("failure") or "no reason given")
            raise UploadFailed(path, state, f"The server refused {path} ({state}): {why}")
        if time.monotonic() > deadline:
            raise UploadFailed(
                path, state, f"{path} was sent, but the server did not make it ready in time."
            )
        time.sleep(0.2)


__all__ = ["FileArg", "image_part", "message_parts", "upload_file"]
