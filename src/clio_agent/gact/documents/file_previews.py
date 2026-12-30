"""Preview any workspace file as PDF without a conversation.

Artifacts belong to a conversation: minting one records ``artifact.created`` in that
session's event log, and renditions and comments are artifact versions. A person who opens
an Office file from the file tree before starting a conversation still needs to see it, so
a workspace file preview mints nothing. It renders into the workspace's prepared-document
output (``.tmp/clio-documents/output``), the same place agent document renders land, keyed
by the source's SHA-256. A later conversation's rendition of the same bytes reuses that PDF
instead of converting again, and an agent render of the same bytes serves the preview.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.gact.artifacts.cas import sha256_file
from clio_agent.gact.documents.comment_targets import resolve_workspace_file
from clio_agent.gact.documents.latex.rendition import is_latex
from clio_agent.gact.documents.profiles import document_format
from clio_agent.gact.documents.renditions import (
    MISSING_CHARACTERS,
    ConvertedPdf,
    PreparedPdf,
    RenditionError,
    convert_staged,
    find_prepared_pdf,
)
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime.document_stack.process import scratch_root

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = [
    "FilePreview",
    "FilePreviewError",
    "preview_file",
    "preview_pdf",
]

_PRODUCER = "workspace-file-preview"
_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class FilePreviewError(RuntimeError):
    """The file cannot be previewed; ``code`` is typed and ``status`` its HTTP status."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class FilePreview:
    """A PDF preview of one workspace file's exact bytes."""

    workspace_id: str
    path: str
    name: str
    profile: str
    source_sha256: str
    source_bytes: int
    pdf: Path
    pdf_sha256: str
    pdf_bytes: int
    converter: str
    reused: bool
    missing_characters: tuple[str, ...] = ()

    def to_json(self) -> dict[str, object]:
        """The response body, with the URL that serves the PDF."""
        return {
            "workspace_id": self.workspace_id,
            "path": self.path,
            "name": self.name,
            "profile": self.profile,
            "source_sha256": self.source_sha256,
            "source_bytes": self.source_bytes,
            "mime_type": "application/pdf",
            "converter": self.converter,
            "pdf_sha256": self.pdf_sha256,
            "pdf_bytes": self.pdf_bytes,
            "content_url": (
                f"/v1/workspaces/{self.workspace_id}/file-previews/{self.source_sha256}/pdf"
            ),
            "reused": self.reused,
            MISSING_CHARACTERS: list(self.missing_characters),
        }


def _lock(root: Path, source_sha256: str) -> threading.Lock:
    # Two viewers opening the same bytes wait for one conversion instead of running two.
    with _LOCKS_GUARD:
        return _LOCKS.setdefault((str(root), source_sha256), threading.Lock())


def _resolve(app: "FastAPI", workspace_id: str, path: str) -> tuple[Path, Path]:
    from clio_agent.gact.documents.comment_targets import CommentTargetError  # noqa: PLC0415

    try:
        return resolve_workspace_file(app, workspace_id, path)
    except CommentTargetError as exc:
        raise FilePreviewError(exc.status, exc.code, str(exc)) from exc


def _publish(
    root: Path, source: Path, staged: Path, converted: ConvertedPdf, sha: str
) -> PreparedPdf:
    if sha256_file(staged) != sha:
        raise RenditionError("source changed during PDF conversion")
    output = scratch_root(root) / "output"
    output.mkdir(parents=True, exist_ok=True)
    run_dir = output / f"preview-{uuid.uuid4().hex}"
    run_dir.mkdir()
    pdf = run_dir / f"{source.stem}.pdf"
    shutil.copyfile(win_extended_path(converted.pdf), win_extended_path(pdf))
    pdf_sha256 = sha256_file(pdf)
    manifest = {
        "schema": "clio.document-preparation.v1",
        "action": "render",
        "status": "complete",
        "producer": _PRODUCER,
        "source": str(source),
        "source_sha256": sha,
        "source_bytes": staged.stat().st_size,
        "pdf": str(pdf),
        "pdf_sha256": pdf_sha256,
        "converter": converted.converter,
        MISSING_CHARACTERS: list(converted.missing_characters),
        "visual_review": "not performed",
        "run_directory": str(run_dir),
        "manifest": str(run_dir / "manifest.json"),
    }
    # The manifest appears whole or not at all, so a reader never sees a partial render.
    partial = run_dir / "manifest.json.partial"
    partial.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(partial, run_dir / "manifest.json")
    return PreparedPdf(
        pdf,
        pdf_sha256,
        converted.converter,
        run_dir / "manifest.json",
        converted.missing_characters,
    )


def _preview_cache_root(workspace_id: str, resolved_root: Path, *, create: bool = False) -> Path:
    """Keep preview scratch outside Git worktrees so previews never dirty git status."""
    from clio_agent.gact.routes.workspace_file_scope import (  # noqa: PLC0415
        extract_scoped_session_id,
    )

    session_id = extract_scoped_session_id(workspace_id)
    if session_id is None:
        return resolved_root
    from clio_agent.paths import user_cache_dir  # noqa: PLC0415

    safe_sid = "".join(c if c.isalnum() or c in "._-" else "_" for c in session_id)
    target = user_cache_dir() / "code-previews" / safe_sid
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def preview_file(app: "FastAPI", workspace_id: str, path: str) -> FilePreview:
    """Render ``path`` in ``workspace_id`` to PDF, reusing an existing render of its bytes.

    Raises:
        FilePreviewError: the file is missing, outside the workspace, or not previewable.
        RenditionUnavailableError: no converter can run now (typed ``reason``).
        RenditionError: the conversion failed.
    """
    root, absolute = _resolve(app, workspace_id, path)
    cache_root = _preview_cache_root(workspace_id, root, create=True)
    name = absolute.name
    row = document_format(name, source=absolute)
    if "pdf" not in row.rendition_formats:
        raise FilePreviewError(
            415, "rendition_unsupported", f"{row.profile} files have no PDF preview"
        )
    if is_latex(name):
        # A LaTeX build is a paper version minted into the conversation that asked for it.
        raise FilePreviewError(
            422,
            "rendition_requires_conversation",
            "LaTeX projects build their PDF inside a conversation",
        )
    sha = sha256_file(absolute)
    with _lock(cache_root, sha):
        prepared = find_prepared_pdf(cache_root, sha)
        reused = prepared is not None
        if prepared is None:

            def stage(temporary_root: Path) -> Path:
                staged = temporary_root / name
                shutil.copyfile(win_extended_path(absolute), win_extended_path(staged))
                return staged

            prepared = convert_staged(
                cache_root,
                stage,
                lambda staged, converted: _publish(cache_root, absolute, staged, converted, sha),
            )
    relative = absolute.relative_to(root).as_posix()
    return FilePreview(
        workspace_id=workspace_id,
        path=relative,
        name=name,
        profile=row.profile,
        source_sha256=sha,
        source_bytes=absolute.stat().st_size,
        pdf=prepared.pdf,
        pdf_sha256=prepared.pdf_sha256,
        pdf_bytes=prepared.pdf.stat().st_size,
        converter=prepared.converter,
        reused=reused,
        missing_characters=prepared.missing_characters,
    )


def preview_pdf(app: "FastAPI", workspace_id: str, source_sha256: str) -> PreparedPdf:
    """The verified PDF preview of the bytes ``source_sha256`` in ``workspace_id``."""
    from fastapi import HTTPException  # noqa: PLC0415

    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415
    from clio_agent.gact.routes.workspace_file_scope import (  # noqa: PLC0415
        http_error_parts,
        is_session_file_scope,
        resolve_workspace_file_scope,
    )

    if len(source_sha256) != 64 or any(c not in "0123456789abcdef" for c in source_sha256):
        raise FilePreviewError(422, "invalid_sha256", "source_sha256 is not a SHA-256 hex digest")
    if is_session_file_scope(workspace_id):
        try:
            root: Path | None = resolve_workspace_file_scope(app, workspace_id).root
        except HTTPException as exc:
            status, code, msg = http_error_parts(exc)
            raise FilePreviewError(status, code, msg) from exc
    else:
        root = _workspace_root(app, workspace_id)
    if root is None:
        raise FilePreviewError(404, "workspace_not_found", f"workspace not found: {workspace_id}")
    cache_root = _preview_cache_root(workspace_id, Path(root).resolve())
    prepared = find_prepared_pdf(cache_root, source_sha256)
    if prepared is None:
        raise FilePreviewError(404, "preview_not_found", "no preview of these bytes exists")
    return prepared
