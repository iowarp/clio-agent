"""``client.artifacts``: the files agents made, their versions, bytes and origin.

An artifact is known by its name within a workspace, and keeps every version. An
:class:`ArtifactVersion` is one of them; its id never means anything else later.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment

_PAGE = 200


class ArtifactVersion(Row):
    """One version of an artifact."""

    artifact_id: str
    workspace_id: str = ""
    name: str = ""
    version: int = 0
    kind: str = ""
    media_type: str = ""
    size_bytes: int | None = None
    sha256: str | None = None
    #: Where the file is, on the server's machine.
    path: str = ""
    created_at: str = ""
    #: What made it: the session, the tool call, or the person who marked it.
    producer: dict[str, Any] = Field(default_factory=dict)


class ArtifactRecord(Row):
    """An artifact and its versions, the oldest first."""

    workspace_id: str = ""
    name: str = ""
    kind: str = ""
    latest_version: int = 0
    #: The id of the latest version.
    head_artifact_id: str = ""
    #: Names given to versions, such as ``latest``, and the version each means.
    aliases: dict[str, int] = Field(default_factory=dict)
    versions: list[ArtifactVersion] = Field(default_factory=list)

    @property
    def latest(self) -> ArtifactVersion | None:
        """The latest version."""

        return next((v for v in self.versions if v.artifact_id == self.head_artifact_id), None)


class Lineage(Row):
    """What an artifact was made from, and what was made from it."""

    root: str = ""
    #: Artifacts, the activities between them, and gaps where nothing was recorded.
    nodes: list[dict[str, Any]] = Field(default_factory=list)
    edges: list[dict[str, Any]] = Field(default_factory=list)
    #: Why the graph stops early, else ``None``.
    truncated: Any = None


class TablePreview(Row):
    """Rows taken evenly from a CSV file, every value as text."""

    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, str | None]] = Field(default_factory=list)
    total_rows: int = 0
    truncated: bool = False


class TableResult(Row):
    """The answer to a table query, column by column."""

    #: Each column's ``name`` and ``type``.
    fields: list[dict[str, str]] = Field(default_factory=list, alias="schema")
    columns: dict[str, list[Any]] = Field(default_factory=dict)
    total_rows: int = Field(default=0, alias="totalRows")
    matched_rows: int = Field(default=0, alias="matchedRows")
    #: The answer has fewer rows than match: page with ``offset``.
    truncated: bool = False

    @property
    def rows(self) -> list[dict[str, Any]]:
        """The same values, row by row."""

        names = list(self.columns)
        return [
            dict(zip(names, row, strict=True)) for row in zip(*self.columns.values(), strict=True)
        ]


class Artifacts(Namespace):
    """The artifacts of the server."""

    def list(
        self,
        *,
        session_id: str | None = None,
        workspace_id: str | None = None,
        include_children: bool = True,
    ) -> list[ArtifactRecord]:
        """Every artifact of a conversation or of a workspace, the newest first.

        ``include_children`` adds what a conversation's subagents made.
        """

        if (session_id is None) == (workspace_id is None):
            raise TypeError("artifacts.list() needs session_id= or workspace_id=, one of them")
        if session_id is not None:
            path = f"/v1/sessions/{segment(session_id)}/artifacts"
            params: dict[str, Any] = {"include_children": include_children}
        else:
            path, params = f"/v1/workspaces/{segment(workspace_id or '')}/artifacts", {}
        rows = self._pages(
            path, "artifacts", answer="next_cursor", ask="before", limit=_PAGE, **params
        )
        return [ArtifactRecord.model_validate(row) for row in rows]

    def get(self, artifact_id: str) -> ArtifactVersion:
        """One version, by its id."""

        body = self._get(f"/v1/artifacts/{segment(artifact_id)}")
        return ArtifactVersion.model_validate(body["resolved"])

    def resolve(self, workspace_id: str, name: str, ref: str = "latest") -> ArtifactVersion:
        """One version, by the artifact's name.

        ``ref`` is ``latest``, ``v2``, or a name given to a version. An unknown one is a
        ``NotFoundError`` whose ``.details["available"]`` lists the known ones.
        """

        path = f"/v1/workspaces/{segment(workspace_id)}/artifacts/{segment(name)}"
        return ArtifactVersion.model_validate(self._get(path, ref=ref)["resolved"])

    def read_bytes(self, artifact_id: str) -> bytes:
        """The bytes of a version, checked against what was recorded for it."""

        path = f"/v1/artifacts/{segment(artifact_id)}/bytes"
        return self._client._request("GET", path, timeout=LONG_REQUEST_S).content

    def save(self, artifact: str | ArtifactVersion, to: str | os.PathLike[str]) -> Path:
        """Download a version to a folder (under its own name) or to a file path."""

        from clio_agent.client.results import Artifact  # noqa: PLC0415 - results loads us

        version = artifact if isinstance(artifact, ArtifactVersion) else self.get(artifact)
        return Artifact(
            path=version.path,
            artifact_id=version.artifact_id,
            version=version.version,
            name=version.name,
            _client=self._client,
        ).save(to)

    def lineage(
        self,
        artifact_id: str,
        *,
        direction: Literal["both", "upstream", "downstream"] = "both",
        depth: int = 3,
    ) -> Lineage:
        """What a version was made from and what was made from it, ``depth`` steps (at
        most 12) away."""

        path = f"/v1/artifacts/{segment(artifact_id)}/lineage"
        return Lineage.model_validate(self._get(path, direction=direction, depth=depth))

    # -- tables ---------------------------------------------------------- #

    def table_preview(
        self, artifact_id: str, columns: Sequence[str], *, limit: int | None = None
    ) -> TablePreview:
        """Two to six columns of a CSV file, in rows spread evenly over it. :meth:`query_table` reads other formats,
        gives values their types, and names a table's columns."""

        path = f"/v1/artifacts/{segment(artifact_id)}/table-preview"
        return TablePreview.model_validate(self._get(path, columns=",".join(columns), limit=limit))

    def query_table(
        self,
        artifact_id: str,
        *,
        columns: Sequence[str] | None = None,
        where: Sequence[Mapping[str, Any]] | None = None,
        sort: Sequence[str] | None = None,
        aggregate: Mapping[str, Any] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> TableResult:
        """Read a table on the server, without downloading it.

        Args:
            artifact_id: The version to read.
            columns: The columns wanted. Without them, all.
            where: Conditions that must all hold: ``{"column": "flow", "op": "range",
                "value": [100, None]}``. ``op`` is ``eq``, ``in``, ``range``,
                ``contains`` or ``isnull``.
            sort: Column names; ``"-flow"`` puts the largest first.
            aggregate: ``{"groupBy": ["site"], "metrics": [{"column": "flow", "fn":
                "mean"}]}``, with ``mean``, ``min``, ``max``, ``count``, ``sum`` or
                ``median``. It needs ``columns``.
            limit: At most this many rows; the server has a limit of its own.
            offset: Skip this many rows. Without it, a table with more rows than fit is
                sampled evenly from start to end.
        """

        body = given(
            columns=list(columns) if columns is not None else None,
            filter=[dict(condition) for condition in where] if where else None,
            sort=[{"column": name.removeprefix("-"), "desc": name[:1] == "-"} for name in sort]
            if sort
            else None,
            aggregate=dict(aggregate) if aggregate else None,
            limit=limit,
            offset=offset,
        )
        path = f"/v1/artifacts/{segment(artifact_id)}/table-query"
        return TableResult.model_validate(self._send("POST", path, body, timeout=LONG_REQUEST_S))


__all__ = [
    "ArtifactRecord",
    "ArtifactVersion",
    "Artifacts",
    "Lineage",
    "TablePreview",
    "TableResult",
]
