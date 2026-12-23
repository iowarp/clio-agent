"""``client.sources``: the data attached to a workspace.

A source is a folder, a bucket, a repository or a cloud drive that a workspace's agents can
read through their connected-data tools. Attaching one copies nothing: ``link`` shows its
files in the workspace, and ``download`` copies them there. ``remove`` never deletes data at
the source.
"""

from __future__ import annotations

import builtins
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.secret import Secret

Provider = Literal["local", "sftp", "google_drive", "globus", "github", "obsidian", "ndp", "s3"]
SourceMode = Literal["read_only", "working_copy", "write_enabled"]
_PAGE = 200


class SourceOperation(Row):
    """A link or a download, and how far it is."""

    id: str = ""
    #: The task it is, for ``client.tasks.wait``.
    task_handle: str = ""
    #: ``link`` is ``indexing`` and ``download`` is ``materialize``.
    kind: str = ""
    #: ``queued``, ``running``, ``completed``, ``failed``, ``cancelled`` or ``interrupted``.
    state: str = ""
    error: str = ""
    bytes_done: int = 0
    bytes_total: int = 0


class Source(Row):
    """Data attached to a workspace."""

    id: str
    provider: str = ""
    label: str = ""
    root: str = ""
    mode: str = "read_only"
    workspace_id: str = ""
    connected: bool = True
    #: Its account is signed in, or it needs none.
    authenticated: bool = False
    #: Its files show in the workspace.
    linked: bool = False
    #: ``not_materialized`` until it is downloaded.
    materialization: str = ""
    #: Where the download is, on the server's machine.
    local_path: str | None = None
    #: The work :meth:`Sources.link` started; absent otherwise.
    indexing_operation: SourceOperation | None = None


class SourceEntry(Row):
    """A file or folder of a source."""

    #: Relative to the source's root.
    path: str
    kind: str = "file"
    size: int | None = None
    sha256: str | None = None


class Sources(Namespace):
    """The data sources of a workspace."""

    def list(self, workspace_id: str) -> list[Source]:
        """Every source of a workspace, those disconnected included."""

        body = self._get(_sources(workspace_id))
        return [Source.model_validate(row) for row in body.get("sources") or []]

    def add(
        self,
        workspace_id: str,
        provider: Provider,
        root: str,
        *,
        label: str | None = None,
        mode: SourceMode = "read_only",
        configuration: Mapping[str, Any] | None = None,
        credentials: Mapping[str, str | Secret] | None = None,
    ) -> Source:
        """Attach a source.

        Args:
            workspace_id: The workspace.
            provider: What it is.
            root: Where it is, as its provider names it: a folder, ``s3://bucket/path``,
                a repository's address, a remote folder.
            label: What people and agents see. Without it, the end of ``root``.
            mode: ``read_only``, ``working_copy`` or ``write_enabled``.
            configuration: The provider's own settings, such as ``{"s3_region":
                "us-east-1"}`` or ``{"github_ref": "v2.1"}``.
            credentials: For ``s3``: ``access_key_id`` and ``secret_access_key``. For
                ``sftp``: ``password``, or ``private_key`` with a ``passphrase``. The
                other providers use a sign-in (``client.auth``).

        Raises:
            ConflictError: The source cannot be read or used; the message says why.
        """

        body: dict[str, Any] = given(
            provider=provider,
            root=root,
            label=label or root.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1] or provider,
            mode=mode,
            configuration=dict(configuration) if configuration else None,
        )
        if credentials:
            if provider not in ("s3", "sftp"):
                raise TypeError(
                    f"a {provider} source takes no credentials=: sign in once with client.auth"
                )
            body[f"{provider}_credentials"] = dict(credentials)
        answer = self._send("POST", _sources(workspace_id), body, timeout=LONG_REQUEST_S)
        return Source.model_validate(answer)

    def add_folder(
        self,
        workspace_id: str,
        folder: str | os.PathLike[str],
        *,
        label: str | None = None,
        mode: SourceMode = "read_only",
    ) -> Source:
        """Attach a folder of the server's machine. One that exists here is sent as its
        full path."""

        path = Path(folder).expanduser()
        root = str(path.resolve()) if path.is_dir() else os.fspath(folder)
        return self.add(workspace_id, "local", root, label=label, mode=mode)

    def browse(
        self, workspace_id: str, source_id: str, folder: str = "", *, search: str = ""
    ) -> builtins.list[SourceEntry]:
        """What is in a folder of the source, or every name with ``search`` in it."""

        found: builtins.list[SourceEntry] = []
        offset: int | None = 0
        while offset is not None:
            body = self._send(
                "POST",
                f"{_source(workspace_id, source_id)}/browse",
                {"folder": folder, "query": search, "offset": offset, "limit": _PAGE},
                timeout=LONG_REQUEST_S,
            )
            found.extend(SourceEntry.model_validate(row) for row in body.get("entries") or [])
            offset = body.get("next_offset")
        return found

    def link(
        self,
        workspace_id: str,
        source_id: str,
        *,
        session_id: str,
        access: Literal["read_only", "publish_later", "write_through"] | None = None,
    ) -> Source:
        """Show the source's files in the workspace, or read its list of files again.

        The server does it as work of a conversation of the workspace, ``session_id``:
        wait for ``.indexing_operation.task_handle`` with ``client.tasks.wait``.
        ``write_through`` means that an agent's edits change the originals.
        """

        body = given(session_id=session_id, access=access)
        if access == "write_through":
            body["confirm_remote"] = True
        path = f"{_source(workspace_id, source_id)}/link"
        return Source.model_validate(self._send("POST", path, body, timeout=LONG_REQUEST_S))

    def unlink(self, workspace_id: str, source_id: str) -> Source:
        """Take its files out of the workspace again. A download stays."""

        return self._do(workspace_id, source_id, "unlink")

    def download(
        self,
        workspace_id: str,
        source_id: str,
        *,
        session_id: str,
        paths: Sequence[str] | None = None,
        access: Literal["read_only", "editable"] | None = None,
    ) -> SourceOperation:
        """Copy the source, or these paths of it, to the server's machine.

        The server does it as work of a conversation of the workspace, ``session_id``:
        wait for ``.task_handle`` with ``client.tasks.wait``. The source's ``local_path`` then
        says where the copy is.
        """

        body = given(
            session_id=session_id, paths=list(paths) if paths is not None else None, access=access
        )
        path = f"{_source(workspace_id, source_id)}/transfer"
        return SourceOperation.model_validate(
            self._send("POST", path, body, timeout=LONG_REQUEST_S)
        )

    def operations(self, workspace_id: str, source_id: str) -> builtins.list[SourceOperation]:
        """The links and downloads of a source, the oldest first."""

        body = self._get(f"{_source(workspace_id, source_id)}/operations")
        return [SourceOperation.model_validate(row) for row in body.get("operations") or []]

    def disconnect(self, workspace_id: str, source_id: str) -> Source:
        """Stop using the source, and keep its settings and what was downloaded."""

        return self._do(workspace_id, source_id, "disconnect")

    def reconnect(self, workspace_id: str, source_id: str) -> Source:
        """Use a disconnected source again."""

        return self._do(workspace_id, source_id, "reconnect")

    def remove(self, workspace_id: str, source_id: str) -> None:
        """Forget the source. The data it names is not touched."""

        self._send("DELETE", _source(workspace_id, source_id))

    def _do(self, workspace_id: str, source_id: str, action: str) -> Source:
        path = f"{_source(workspace_id, source_id)}/{action}"
        return Source.model_validate(self._send("POST", path, timeout=LONG_REQUEST_S))


def _sources(workspace_id: str) -> str:
    return f"/v1/workspaces/{segment(workspace_id)}/sources"


def _source(workspace_id: str, source_id: str) -> str:
    return f"{_sources(workspace_id)}/{segment(source_id)}"


__all__ = ["Source", "SourceEntry", "SourceMode", "SourceOperation", "Sources"]
