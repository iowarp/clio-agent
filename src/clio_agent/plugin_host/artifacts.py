"""``host.artifacts``: the artifacts of the workspace, over the artifact registry."""

from __future__ import annotations

import csv
import hashlib
import io
import mimetypes
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio._host_records import ARTIFACT_PREFIX, CALL_PREFIX
from clio._host_rules import check_table
from clio.host import ArtifactVersion, HostError, HostReason
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.plugin_host._call_results import locate
from clio_agent.plugin_host._scope import HostScope

#: Joins a call's id and what a plugin noted of it, in the id of that note.
NOTE = "#plugin:"


def _made(record: Any, version: Any) -> ArtifactVersion:
    producer = version.producer or {}
    return ArtifactVersion(
        id=version.artifact_id,
        version=version.version,
        name=record.name,
        path=version.path or "",
        kind=str(getattr(version.kind, "value", version.kind)),
        role=str(producer.get("role") or producer.get("designation") or ""),
        media_type=mimetypes.guess_type(version.path or record.name)[0] or "",
        sha256=str(version.evidence.sha256 or ""),
        conversation=str(producer.get("session_id") or ""),
        created_at=version.created_at,
    )


def _locate(scope: HostScope, ref: str) -> tuple[Any, Any]:
    """``(record, version)`` of a reference, an id, a name or a path in the workspace."""

    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    registry = get_registry(scope.app)
    name, _, number = ref.removeprefix(ARTIFACT_PREFIX).lstrip("/").rpartition("@")
    if not name or not number.isdecimal():
        name, number = ref.removeprefix(ARTIFACT_PREFIX), ""
    record = None
    if (found := registry.get_by_artifact_id(name.lstrip("/"))) is not None:
        record = found[0]
    elif (record := registry.get(scope.workspace_id, name)) is None:
        by_path = registry.find_version_by_path(scope.workspace_id, str(scope.workspace / name))
        record = by_path[0] if by_path is not None else None
    if record is not None and record.workspace_id == scope.workspace_id:
        for version in sorted(record.versions, key=lambda row: row.version, reverse=True):
            if not number or version.version == int(number):
                return record, version
    raise HostError(HostReason.artifact_unknown, f"{ref!r} is no artifact of this workspace")


def found_artifact(scope: HostScope, ref: str) -> ArtifactVersion:
    """:meth:`clio.host.Artifacts.get`."""

    return _made(*_locate(scope, ref))


class HostArtifacts:
    """:class:`clio.host.Artifacts` over the registry."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def register(
        self, path: str, *, role: str = "", produced_by: str = ""
    ) -> ArtifactVersion:
        """:meth:`clio.host.Artifacts.register`."""

        def write() -> ArtifactVersion:
            target = self._own_file(path)
            if not target.is_file():
                raise HostError(HostReason.artifact_unknown, f"there is no file {path}")
            call = produced_by or self._scope.call
            if produced_by:
                locate(self._scope, produced_by)
            return self._keep(target, role=role, call=call)

        return await join_off_loop(write)

    async def create(self, name: str, content: str | bytes, *, kind: str = "") -> ArtifactVersion:
        """:meth:`clio.host.Artifacts.create`."""

        from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
        from clio_agent.tools.file_policy import FilePolicyError  # noqa: PLC0415
        from clio_agent.tools.fs_replace import replace_file  # noqa: PLC0415

        def write() -> ArtifactVersion:
            self._scope.require_conversation()
            folder = self._scope.workspace.resolve()
            target = (folder / name).resolve()
            if not name or not target.is_relative_to(folder):
                raise HostError(HostReason.path_outside, f"{name} is outside the workspace")
            self._kind(target, kind)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with tool_workspace_context(folder):
                    replace_file(
                        str(target), content.encode() if isinstance(content, str) else content
                    )
            except FilePolicyError as exc:
                raise HostError(
                    HostReason.file_unavailable, f"{exc.message} {exc.next_action}"
                ) from exc
            return self._keep(target, kind=kind, call=self._scope.call)

        return await join_off_loop(write)

    async def create_table(self, name: str, rows: Sequence[Mapping[str, Any]]) -> ArtifactVersion:
        """:meth:`clio.host.Artifacts.create_table`."""

        def written() -> bytes:
            found = [dict(row) for row in rows]
            if name.lower().endswith(".csv"):
                text = io.StringIO(newline="")
                writer = csv.DictWriter(
                    text, list(dict.fromkeys(key for row in found for key in row))
                )
                writer.writeheader()
                writer.writerows(found)
                return text.getvalue().encode()
            import pyarrow.parquet as arrow_parquet  # noqa: PLC0415

            from clio_agent.gact.data_sources import rows_table  # noqa: PLC0415

            out = io.BytesIO()
            arrow_parquet.write_table(rows_table(found), out)
            return out.getvalue()

        check_table(name, rows)
        return await self.create(name, await run_off_loop(written), kind="dataset")

    async def transform(
        self, inputs: Sequence[str], outputs: Sequence[str], *, call: str = ""
    ) -> None:
        """:meth:`clio.host.Artifacts.transform`."""

        def write() -> None:
            used = [_locate(self._scope, ref) for ref in inputs]
            made = [_locate(self._scope, ref) for ref in outputs]
            ref = call or self._scope.call
            if not ref:
                raise HostError(
                    HostReason.call_unknown, "say which call made them: call='call:...'"
                )
            self._note(ref, used, made)

        await join_off_loop(write)

    async def get(self, ref: str) -> ArtifactVersion:
        """:meth:`clio.host.Artifacts.get`."""

        return await run_off_loop(found_artifact, self._scope, ref)

    async def query(
        self, *, kind: str = "", path: str = "", conversation: str = ""
    ) -> tuple[ArtifactVersion, ...]:
        """:meth:`clio.host.Artifacts.query`."""

        def read() -> tuple[ArtifactVersion, ...]:
            from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

            if path:
                try:
                    records = [_locate(self._scope, str(self._scope.workspace / path))[0]]
                except HostError:
                    return ()
            else:
                records = get_registry(self._scope.app).list_for_workspace(self._scope.workspace_id)
            rows = []
            for record in records:
                versions = sorted(record.versions, key=lambda row: row.version)
                rows += [
                    _made(record, version) for version in (versions if path else versions[-1:])
                ]
            return tuple(
                row
                for row in sorted(rows, key=lambda row: row.created_at)
                if (not kind or row.kind == kind)
                and (not conversation or row.conversation == conversation)
            )

        return await run_off_loop(read)

    async def read(self, ref: str) -> bytes:
        """:meth:`clio.host.Artifacts.read`."""

        def read() -> bytes:
            from clio_agent.gact.artifacts.cas import cas_max_file_bytes  # noqa: PLC0415
            from clio_agent.gact.artifacts.export import _version_bytes  # noqa: PLC0415

            _, version = _locate(self._scope, ref)
            data = _version_bytes(
                self._scope.app, self._scope.workspace, version, max_bytes=cas_max_file_bytes()
            )
            if data is None:
                raise HostError(HostReason.artifact_unknown, f"the bytes of {ref} cannot be read")
            recorded = version.evidence.sha256
            if recorded and hashlib.sha256(data).hexdigest() != recorded:
                raise HostError(HostReason.artifact_unknown, f"{ref} changed since it was kept")
            return data

        return await run_off_loop(read)

    # ---- writing --------------------------------------------------------------------

    def _own_file(self, path: str) -> Path:
        """``path`` in a folder this plugin may name a file of."""

        from clio_agent import paths  # noqa: PLC0415
        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415
        from clio_agent.runtime.sandbox_roots import granted_write_roots  # noqa: PLC0415
        from clio_agent.runtime.session_scratch import session_scratch_dir  # noqa: PLC0415

        root = self._scope.workspace
        target = (root / path).resolve()
        folders = [
            root,
            paths.workspace_state_dir(root),
            *granted_write_roots(str(root)),
            plugin_data_dir(self._scope.plugin),
            session_scratch_dir(self._scope.require_conversation()),
        ]
        if not any(folder and target.is_relative_to(folder.resolve()) for folder in folders):
            raise HostError(HostReason.path_outside, f"{path} is outside the workspace")
        return target

    @staticmethod
    def _kind(target: Path, kind: str) -> Any:
        from clio_agent.gact.artifacts.designation import kind_for_path  # noqa: PLC0415
        from clio_agent.gact.artifacts.proposals import validate_kind  # noqa: PLC0415

        try:
            return validate_kind(kind) if kind else kind_for_path(target)
        except ValueError as exc:
            raise HostError(HostReason.invalid, str(exc)) from exc

    def _keep(
        self, target: Path, *, role: str = "", kind: str = "", call: str = ""
    ) -> ArtifactVersion:
        from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
            artifact_name_for_path,
            mint_artifact_outcome,
        )
        from clio_agent.gact.artifacts.records import Mechanism  # noqa: PLC0415
        from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
        from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415

        scope = self._scope
        root = scope.workspace.resolve()
        known = get_registry(scope.app).find_version_by_path(scope.workspace_id, str(target))
        # A path is one artifact, whoever named it first; two files may share a base name.
        name = (
            known[0].name
            if known is not None
            else target.relative_to(root).as_posix()
            if target.is_relative_to(root)
            else artifact_name_for_path(target)
        )
        ingested = ingest_artifact_identity(scope.app, target, workspace_root=root)
        outcome = mint_artifact_outcome(
            scope.app,
            scope.session_id,
            name=name,
            workspace_id=scope.workspace_id,
            evidence=ingested.evidence,
            kind=self._kind(target, kind),
            mechanism=Mechanism.HARNESS,
            producer={
                "session_id": scope.session_id,
                "tool": f"plugin:{scope.plugin}",
                "turn_id": scope.turn,
                **({"role": role} if role else {}),
                **({"call_id": call.rpartition("/")[2]} if call else {}),
            },
            custody=ingested.custody,
            path=str(target),
            ingested=ingested,
            turn_id=scope.turn,
            not_ingested_size=ingested.not_ingested_size,
        )
        if outcome is None:
            raise HostError(HostReason.invalid, f"{target.name} could not be kept as an artifact")
        record = get_registry(scope.app).get(scope.workspace_id, name)
        if call:
            self._note(call, [], [(record, outcome.version)])
        return _made(record, outcome.version)

    def _note(
        self, call: str, used: Sequence[tuple[Any, Any]], made: Sequence[tuple[Any, Any]]
    ) -> None:
        """Record that a call read and made these, beside what CLIO records of it itself.

        CLIO keeps one transform for a call, and writes it when the call ends. This is
        another, named after the call, so neither takes the place of the other.
        """

        from clio_agent.gact.artifacts.transform_types import (  # noqa: PLC0415
            EdgeEvidence,
            EdgeRole,
            ProvEdge,
        )
        from clio_agent.gact.artifacts.transforms import record_transform  # noqa: PLC0415

        conversation, _, name = call.removeprefix(CALL_PREFIX).rpartition("/")
        record_transform(
            self._scope.app,
            conversation or self._scope.require_conversation(),
            tool_name=f"plugin:{self._scope.plugin}",
            args={},
            call_id=f"{name}{NOTE}{uuid4().hex[:12]}",
            ok=True,
            result=None,
            minted=[version for _, version in made],
            workspace_id=self._scope.workspace_id,
            turn_id=self._scope.turn,
            used_edges=[
                ProvEdge(
                    role=EdgeRole.USED,
                    evidence=EdgeEvidence.ASSERTION,
                    artifact_id=version.artifact_id,
                    sha256=version.evidence.sha256,
                    name=record.name,
                    version=version.version,
                    path=version.path,
                )
                for record, version in used
            ],
        )


__all__ = ["NOTE", "HostArtifacts", "found_artifact"]
