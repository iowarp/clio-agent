"""A new PDF of an unchanged document, asked for once the computer has a font it lacked.

A rendition is kept, because comments point at its pages, so a font installed later changes
nothing by itself. The answers about a kept PDF say when a new one would have more
(``can_render_again``), and the person decides. The new PDF is then the newest version of the same
rendition, the earlier one stays in its history, and the comments on the document are re-anchored
to its pages as they are to a new version of a document
(:func:`~clio_agent.gact.documents.comment_threads.carry_to_rendition`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.gact.artifacts.minting import _workspace_root
from clio_agent.gact.artifacts.records import ArtifactRecord, ArtifactVersion
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.documents.comment_sessions import CommentSessionError, version_threads
from clio_agent.gact.documents.comment_threads import carry_to_rendition
from clio_agent.gact.documents.file_previews import conversion_lock, publish
from clio_agent.gact.documents.renditions import (
    PreparedPdf,
    RenditionError,
    RenditionResult,
    can_render_again,
    convert_staged,
    find_pdf_rendition,
    find_prepared_pdf,
    render_pdf,
    source_copy,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["keep_earlier", "render_again", "renew_file"]


def render_again(
    app: "FastAPI", session_id: str, record: ArtifactRecord, version: ArtifactVersion
) -> RenditionResult:
    """Render ``version`` anew when its kept PDF can be bettered, else answer the kept one.

    Raises:
        RenditionUnavailableError: no converter can run now (typed ``reason``).
        RenditionError: the conversion failed; the kept PDF and its comments are as before.
    """
    kept = find_pdf_rendition(app, record, version)
    root = _workspace_root(app, record.workspace_id)
    sha = version.sha256
    if kept is None or root is None or not sha or not can_render_again(kept.version.producer):
        return render_pdf(app, session_id, record, version)
    root = root.resolve()
    original = Path(version.path) if version.path else Path(record.name)
    with conversion_lock(root, sha):
        prepared = find_prepared_pdf(root, sha, source=original)
        if prepared is None or can_render_again(prepared.facts):
            prepared = convert_staged(
                root,
                lambda folder: source_copy(root, version, folder, record.name),
                lambda staged, converted: publish(root, original, staged, converted, sha),
                original=original if version.path else None,
            )
    return _renew(app, session_id, record, version, prepared)


def keep_earlier(app: "FastAPI", workspace_id: str, path: Path, sha256: str) -> None:
    """Keep the preview a workspace file's comments were made on as the file's rendition.

    Called before the preview is made again: re-anchoring reads what the person saw.
    """
    found = _version_at(app, workspace_id, path, sha256)
    if found is not None and version_threads(app, found[0], found[1].artifact_id):
        render_pdf(app, "", *found)


def renew_file(
    app: "FastAPI", workspace_id: str, path: Path, sha256: str, prepared: PreparedPdf
) -> None:
    """Give a workspace file that has a rendition the PDF its preview has now."""
    found = _version_at(app, workspace_id, path, sha256)
    if found is not None and find_pdf_rendition(app, *found) is not None:
        _renew(app, "", *found, prepared)


def _version_at(
    app: "FastAPI", workspace_id: str, path: Path, sha256: str
) -> tuple[ArtifactRecord, ArtifactVersion] | None:
    found = get_registry(app).find_version_by_path(workspace_id, str(path))
    return found if found is not None and found[1].sha256 == sha256 else None


def _renew(
    app: "FastAPI",
    session_id: str,
    record: ArtifactRecord,
    version: ArtifactVersion,
    prepared: PreparedPdf,
) -> RenditionResult:
    def render() -> RenditionResult:
        return render_pdf(app, session_id, record, version, renewed=prepared)

    try:
        return carry_to_rendition(app, record, version, session_id, render)
    except CommentSessionError as exc:
        raise RenditionError(str(exc), reason=exc.code) from exc
