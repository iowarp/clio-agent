"""Document artifact manifests, reviews, renditions, and working copies."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from clio_agent.gact.artifacts.records import ArtifactRecord, ArtifactVersion
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.documents.artifact_bytes import ArtifactBytesError, artifact_bytes_path
from clio_agent.gact.documents.comment_sessions import (
    dispatch_native,
)
from clio_agent.gact.documents.latex.paper_artifact import is_paper, paper_format
from clio_agent.gact.documents.models import (
    ArtifactReview,
    CreateRenditionRequest,
    CreateWorkingCopyRequest,
    DocumentManifest,
    DocumentWorkingCopy,
    ResolveWorkingCopyConflictRequest,
)
from clio_agent.gact.documents.modern_copy import copy_facts
from clio_agent.gact.documents.profiles import document_format
from clio_agent.gact.documents.render_again import render_again
from clio_agent.gact.documents.renditions import (
    RenditionError,
    RenditionPreparingError,
    RenditionResult,
    RenditionUnavailableError,
    find_pdf_rendition,
    lacks_of,
    render_pdf,
)
from clio_agent.gact.documents.store import (
    DocumentStoreError,
    WorkingCopyConflictError,
    WorkingCopyLeaseError,
    get_document_store,
)
from clio_agent.gact.session_input import accept_session_input
from clio_agent.runtime.document_stack.process import watched

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

_T = TypeVar("_T")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def run_while_connected(http: Request, work: Callable[[], _T]) -> _T:
    """Run ``work`` with no time limit; its converter is stopped if the person goes away."""
    stop = threading.Event()

    def run() -> _T:
        with watched(stop.is_set):
            return work()

    task = asyncio.ensure_future(asyncio.to_thread(run))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=1.0)
            if not task.done() and await http.is_disconnected():
                stop.set()
    except asyncio.CancelledError:
        stop.set()
        raise
    return task.result()


async def _render_while_connected(
    http: Request,
    app: FastAPI,
    session_id: str,
    record: ArtifactRecord,
    version: ArtifactVersion,
    *,
    again: bool,
) -> RenditionResult:
    render = render_again if again else render_pdf
    return await run_while_connected(http, lambda: render(app, session_id, record, version))


def preparing_error(exc: RenditionPreparingError) -> HTTPException:
    """The 503 while what converts the document is being prepared."""
    err = _error(
        503,
        "managed_packages_preparing",
        str(exc),
        recoverable=True,
        details=dict(exc.progress),
    )
    err.headers = {"Retry-After": "5"}
    return err


def unavailable_error(exc: RenditionUnavailableError) -> HTTPException:
    """The 501 for a converter that cannot run now, with its typed reason and next step."""
    extra: dict[str, Any] = {
        key: value
        for key, value in (
            ("next_action", exc.next_action),
            ("next_action_key", exc.next_action_key),
            ("technical", exc.technical),
        )
        if value
    }
    return _error(501, "rendition_unavailable", str(exc), reason=exc.reason, **extra)


def _error(
    status_code: int,
    code: str,
    message: str,
    *,
    recoverable: bool | None = None,
    details: dict[str, Any] | None = None,
    **extra: Any,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "error": {
                "error": code,
                "message": message,
                "details": {**(details or {}), **extra},
                "recoverable": status_code < 500 if recoverable is None else recoverable,
            }
        },
    )


async def _artifact(app: FastAPI, artifact_id: str) -> tuple[ArtifactRecord, ArtifactVersion]:
    registry = await asyncio.to_thread(get_registry, app)
    found = registry.get_by_artifact_id(artifact_id)
    if found is None:
        raise _error(404, "not_found", f"artifact not found: {artifact_id}")
    return found


def _artifact_source(
    app: FastAPI,
    record: ArtifactRecord,
    version: ArtifactVersion,
) -> Path:
    try:
        return artifact_bytes_path(app, record, version)
    except ArtifactBytesError as exc:
        raise _error(409, exc.code, str(exc), artifact_id=version.artifact_id) from exc


def _place(app: FastAPI | None, record: ArtifactRecord, version: ArtifactVersion) -> str:
    """Where the version's file lies in its workspace; empty when it is none of its files."""
    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415

    root = _workspace_root(app, record.workspace_id) if app is not None else None
    if root is None or not version.path:
        return ""
    path, root = Path(version.path).resolve(), root.resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else ""


def _manifest(
    record: ArtifactRecord, version: ArtifactVersion, app: FastAPI | None = None
) -> DocumentManifest:
    source: Path | None = None
    if app is not None and not is_paper(version):
        try:
            source = artifact_bytes_path(app, record, version)
        except ArtifactBytesError:
            source = None
    format_row = (
        paper_format() if is_paper(version) else document_format(record.name, source=source)
    )
    rendition = (
        find_pdf_rendition(app, record, version) if app and format_row.rendition_formats else None
    )
    return DocumentManifest(
        artifact_id=version.artifact_id,
        workspace_id=record.workspace_id,
        name=record.name,
        version=version.version,
        sha256=version.sha256 or "",
        mime_type=format_row.mime_type,
        profile=format_row.profile,
        content_url=f"/v1/artifacts/{version.artifact_id}/document/content",
        anchors=list(format_row.anchors),
        native_open=format_row.native_open,
        rendition_formats=list(format_row.rendition_formats),
        pdf_rendition_artifact_id=rendition.version.artifact_id if rendition else "",
        path=_place(app, record, version),
        **lacks_of(version.producer),
        **copy_facts(app, record.workspace_id, version),
        provenance={
            "custody": version.custody.value,
            "mechanism": version.mechanism.value,
            "kind": version.kind.value,
            "created_at": version.created_at,
            "prior_version": version.prior_version,
            "prior_sha256": version.prior_sha256,
            "producer": version.producer,
        },
    )


def _dispatch_checkpoint(
    app: FastAPI,
    deps: "GactDeps",
    working_copy: DocumentWorkingCopy,
    reviews: list[ArtifactReview],
) -> None:
    dispatch_native(app, deps, reviews)
    runner = getattr(app.state, "turn_runner", None)
    if runner is None or not runner.busy(working_copy.session_id):
        return
    text = (
        f"The user saved {working_copy.artifact_name} as immutable version "
        f"{working_copy.head_version} ({working_copy.head_artifact_id}). Continue against "
        "this newest version; do not overwrite it from a stale base."
    )
    accept_session_input(
        app,
        working_copy.session_id,
        text,
        steer_message_id=f"document-save:{working_copy.id}:{working_copy.head_version}",
        metadata={
            "document_working_copy_id": working_copy.id,
            "coalesce_key": f"document-save:{working_copy.id}",
        },
    )


def register_document_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the additive document-artifact protocol surface."""

    store = get_document_store(app)

    def checkpoint_callback(
        working_copy: DocumentWorkingCopy,
        reviews: list[ArtifactReview],
    ) -> None:
        runner = getattr(app.state, "turn_runner", None)
        if runner is None:
            return
        _dispatch_checkpoint(app, deps, working_copy, reviews)

    store.set_checkpoint_callback(checkpoint_callback)

    @app.get("/v1/artifacts/{artifact_id}/document", response_model=DocumentManifest)
    async def get_document_manifest(artifact_id: str) -> DocumentManifest:
        record, version = await _artifact(app, artifact_id)
        # A PDF that lacks characters is compared with the fonts there are now.
        return await asyncio.to_thread(_manifest, record, version, app)

    @app.get("/v1/artifacts/{artifact_id}/document/content")
    async def get_document_content(artifact_id: str) -> FileResponse:
        record, version = await _artifact(app, artifact_id)
        source = await asyncio.to_thread(_artifact_source, app, record, version)
        row = paper_format() if is_paper(version) else document_format(record.name, source=source)
        headers = {
            "ETag": f'"sha256:{version.sha256}"' if version.sha256 else "",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(Path(record.name).name)}",
        }
        if row.profile == "html-static":
            headers["Content-Security-Policy"] = (
                "sandbox; default-src 'none'; img-src data: blob:; "
                "style-src 'unsafe-inline'; font-src data:"
            )
        return FileResponse(source, media_type=row.mime_type, headers=headers)

    @app.post("/v1/artifacts/{artifact_id}/renditions")
    async def create_rendition(
        artifact_id: str,
        request: CreateRenditionRequest,
        session_id: str,
        http: Request,
    ) -> dict[str, Any]:
        session = app.state.sessions.get(session_id)
        if session is None:
            raise _error(404, "not_found", f"session not found: {session_id}")
        record, version = await _artifact(app, artifact_id)
        if record.workspace_id != session.workspace_id:
            raise _error(403, "artifact_workspace_mismatch", "artifact is outside this session")
        try:
            result = await _render_while_connected(
                http, app, session_id, record, version, again=request.again
            )
        except RenditionPreparingError as exc:
            raise preparing_error(exc) from exc
        except RenditionUnavailableError as exc:
            raise unavailable_error(exc) from exc
        except RenditionError as exc:
            raise _error(422, "rendition_failed", str(exc), reason=exc.reason) from exc
        made = await asyncio.to_thread(_manifest, result.record, result.version)
        return {
            "source_artifact_id": artifact_id,
            "converter": result.converter,
            "artifact": made.model_dump(mode="json"),
        }

    @app.post(
        "/v1/artifacts/{artifact_id}/working-copies",
        response_model=DocumentWorkingCopy,
    )
    async def create_working_copy(
        artifact_id: str,
        request: CreateWorkingCopyRequest,
    ) -> DocumentWorkingCopy:
        session = app.state.sessions.get(request.session_id)
        if session is None:
            raise _error(404, "not_found", f"session not found: {request.session_id}")
        record, version = await _artifact(app, artifact_id)
        if record.workspace_id != session.workspace_id:
            raise _error(403, "artifact_workspace_mismatch", "artifact is outside this session")
        try:
            return await asyncio.to_thread(
                store.create_working_copy,
                session_id=request.session_id,
                workspace_id=record.workspace_id,
                record=record,
                version=version,
                writable=request.writable,
                auto_checkpoint=request.auto_checkpoint,
            )
        except WorkingCopyLeaseError as exc:
            raise _error(409, "working_copy_lease_conflict", str(exc)) from exc
        except DocumentStoreError as exc:
            raise _error(422, "working_copy_failed", str(exc)) from exc

    @app.get(
        "/v1/document-working-copies/{working_copy_id}",
        response_model=DocumentWorkingCopy,
    )
    async def get_working_copy(working_copy_id: str) -> DocumentWorkingCopy:
        row = await asyncio.to_thread(store.get_working_copy, working_copy_id)
        if row is None:
            raise _error(404, "not_found", "working copy not found")
        return row

    @app.delete(
        "/v1/document-working-copies/{working_copy_id}",
        response_model=DocumentWorkingCopy,
    )
    async def close_working_copy(working_copy_id: str) -> DocumentWorkingCopy:
        try:
            return await asyncio.to_thread(store.close_working_copy, working_copy_id)
        except KeyError as exc:
            raise _error(404, "not_found", "working copy not found") from exc

    @app.post(
        "/v1/document-working-copies/{working_copy_id}/conflict",
        response_model=DocumentWorkingCopy,
    )
    async def resolve_working_copy_conflict(
        working_copy_id: str,
        request: ResolveWorkingCopyConflictRequest,
    ) -> DocumentWorkingCopy:
        try:
            return await asyncio.to_thread(
                store.resolve_conflict,
                working_copy_id,
                resolution=request.resolution,
                expected_head_artifact_id=request.expected_head_artifact_id,
            )
        except KeyError as exc:
            raise _error(404, "not_found", "working copy not found") from exc
        except WorkingCopyConflictError as exc:
            raise _error(409, "working_copy_conflict_changed", str(exc)) from exc


__all__ = ["register_document_routes"]
