"""``client.workspaces``: a workspace's files, and what its agents may reach beyond them.

:class:`Workspaces` is :class:`~clio_agent.client.client.WorkspacesAPI` (create, list, get,
update, delete) with files and grants. A grant adds one thing to a workspace: a folder
outside it that its agents may write, or a host its sandboxed commands may connect to.
"""

from __future__ import annotations

import builtins
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from clio_agent.client.api._base import CannotChange, Row, segment
from clio_agent.client.api.policies import Policies, Rule
from clio_agent.client.client import WorkspacesAPI


class WorkspaceFile(Row):
    """A file or folder of a workspace."""

    #: Relative to the workspace's folder.
    path: str
    #: ``file`` or ``dir``.
    type: str = "file"
    size: int | None = None
    media_type: str = ""
    modified: str = ""


class FileList(list[WorkspaceFile]):
    """Files of a workspace. ``truncated`` says the server stopped before the last one."""

    def __init__(self, files: Iterator[WorkspaceFile] | list[WorkspaceFile], truncated: bool):
        super().__init__(files)
        self.truncated = truncated


@dataclass(frozen=True)
class Grants:
    """What a workspace's agents were given beyond the workspace."""

    #: Folders outside the workspace they may write.
    folders: list[str] = field(default_factory=list)
    #: The workspace's own ``allow`` rules, for hosts and for tools.
    rules: list[Rule] = field(default_factory=list)

    @property
    def hosts(self) -> list[str]:
        """The hosts its sandboxed commands may reach."""

        return [rule.host_pattern for rule in self.rules if rule.kind == "domain"]


class Workspaces(WorkspacesAPI):
    """The server's workspaces."""

    def files(
        self, workspace_id: str, folder: str | None = None, *, hidden: bool = True
    ) -> FileList:
        """The files of a workspace.

        Args:
            workspace_id: The workspace.
            folder: Only what is directly in this folder (``""`` is the workspace's
                own), however much that is. Without it, everything below the workspace,
                up to the server's limit: check ``.truncated``.
            hidden: Include names that begin with a dot.
        """

        path = f"/v1/workspaces/{segment(workspace_id)}/files"
        params: dict[str, Any] = {"include_hidden": "true" if hidden else "false"}
        if folder is None:
            body = self._client._request("GET", path, params=params).json()
            rows = [WorkspaceFile.model_validate(row) for row in body.get("entries") or []]
            return FileList(rows, bool(body.get("truncated")))
        found: builtins.list[WorkspaceFile] = []
        params["directory"] = folder
        while True:
            body = self._client._request("GET", path, params=params).json()
            found.extend(WorkspaceFile.model_validate(row) for row in body.get("entries") or [])
            following = body.get("next_offset")
            if following is None:
                return FileList(found, bool(body.get("truncated")))
            params["offset"] = following

    def read_file(self, workspace_id: str, path: str) -> bytes:
        """The bytes of a file, by its path in the workspace.

        Raises:
            ClioAPIError: There is no such file, it is outside the workspace, or it is
                larger than the server reads.
        """

        route = f"/v1/workspaces/{segment(workspace_id)}/files/read"
        return self._client._request("GET", route, params={"path": path}).content

    # -- grants ---------------------------------------------------------- #

    def grants(self, workspace_id: str) -> Grants:
        """What the workspace was given."""

        config = self.get(workspace_id).config
        rules = Policies(self._client).list(workspace=workspace_id)
        return Grants(
            folders=[str(folder) for folder in config.get("granted_write_roots") or []],
            rules=[rule for rule in rules if rule.action == "allow"],
        )

    def grant(
        self, workspace_id: str, *, folder: str | None = None, host: str | None = None
    ) -> None:
        """Let the workspace's agents write ``folder``, or connect to ``host``.

        It applies at once, to every conversation of the workspace, and stays until
        :meth:`revoke`. ``folder`` is a path on the server's machine. To allow a tool,
        add a rule with ``client.policies.add``.
        """

        kind, pattern = _granted(folder, host)
        self._client._request(
            "POST",
            f"/v1/workspaces/{segment(workspace_id)}/grants",
            json={"kind": kind, "pattern": pattern},
        )

    def revoke(
        self, workspace_id: str, *, folder: str | None = None, host: str | None = None
    ) -> None:
        """Take a grant back.

        Raises:
            CannotChange: The workspace has no such grant.
        """

        kind, pattern = _granted(folder, host)
        if kind == "fs_root":
            body = self._client._request(
                "DELETE",
                f"/v1/workspaces/{segment(workspace_id)}/grants",
                params={"kind": kind, "pattern": pattern},
            ).json()
            if not (body.get("grant") or {}).get("revoked"):
                raise CannotChange(f"workspace {workspace_id} was not given the folder {pattern}")
            return
        rules = [r for r in self.grants(workspace_id).rules if r.host_pattern == pattern.lower()]
        if not rules:
            raise CannotChange(f"workspace {workspace_id} was not given the host {pattern}")
        for rule in rules:
            Policies(self._client).remove(rule)


def _granted(folder: str | None, host: str | None) -> tuple[str, str]:
    if folder and not host:
        return "fs_root", str(folder)
    if host and not folder:
        return "domain", host
    raise TypeError("a grant is one thing: folder=<path> or host=<name>")


__all__ = ["FileList", "Grants", "WorkspaceFile", "Workspaces"]
