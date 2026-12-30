"""Deterministic, local document-to-PDF rendition pipeline."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from clio_agent.gact.artifacts.cas import ingest_identity, sha256_file
from clio_agent.gact.artifacts.minting import mint_artifact_outcome
from clio_agent.gact.artifacts.records import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactVersion,
    Mechanism,
)
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.documents.confined_tools import run_confined
from clio_agent.gact.documents.latex.paper_artifact import DESIGNATION as PAPER_DESIGNATION
from clio_agent.gact.documents.latex.paper_artifact import mint_paper, paper_name
from clio_agent.gact.documents.latex.rendition import (
    LatexRenditionError,
    build_rendition,
    is_latex,
    sources_current,
)
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime.document_helper_contract import DocumentHelperResult
from clio_agent.runtime.document_stack.process import (
    DocumentError,
    find_native,
    inherit_parent_access,
    mark_machinery_ignored,
    office_convert,
    scratch_root,
)
from clio_agent.runtime.sandbox import SandboxCompositionError

if TYPE_CHECKING:
    from fastapi import FastAPI

#: Where a render's manifest and a rendition's producer keep the characters no font has.
MISSING_CHARACTERS = "missing_characters"

_RENDER_WORKSPACE: ContextVar[Path | None] = ContextVar("document_render_workspace", default=None)
_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


class RenditionError(RuntimeError):
    """A typed document rendition failure."""


class RenditionUnavailableError(RenditionError):
    """No supported local converter is installed, or the managed packages are being prepared.

    ``reason`` is the typed cause: ``managed_packages_preparing`` while the first-launch
    install runs, otherwise ``rendition_unavailable``. ``next_action`` is the plain step for
    the viewer, ``next_action_key`` its stable message key; ``technical`` holds the raw
    cause and the terminal repair, for the details a viewer folds away.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str = "rendition_unavailable",
        next_action: str = "",
        next_action_key: str = "",
        technical: str = "",
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.next_action = next_action
        self.next_action_key = next_action_key
        self.technical = technical


@dataclass(frozen=True)
class ConvertedPdf:
    """What a converter made of one staged source.

    ``missing_characters`` are the characters no font of the computer or of CLIO has. The PDF
    shows a question mark for each, so whoever shows the PDF has to say which they are.
    """

    pdf: Path
    converter: str
    missing_characters: tuple[str, ...] = ()

    @classmethod
    def by_helper(cls, result: DocumentHelperResult) -> ConvertedPdf:
        """The PDF of a run of the documents helper."""
        return cls(result.output, "document-helper", result.missing_characters)


@dataclass(frozen=True)
class PreparedPdf:
    """A complete render manifest whose PDF still matches its recorded checksum."""

    pdf: Path
    pdf_sha256: str
    converter: str
    manifest: Path
    missing_characters: tuple[str, ...] = ()


class RenditionPreparingError(RenditionUnavailableError):
    """Office / document tools are actively preparing in the background."""

    def __init__(self, message: str, *, progress: dict[str, Any]) -> None:
        super().__init__(
            message, reason=str(progress.get("reason") or "managed_packages_preparing")
        )
        self.progress = progress


@dataclass(frozen=True)
class RenditionResult:
    """One derived PDF artifact."""

    record: ArtifactRecord
    version: ArtifactVersion
    converter: str
    workspace_path: Path | None = None


def _workspace_root(app: "FastAPI", workspace_id: str) -> Path:
    workspace = app.state.workspaces.get(workspace_id)
    root = str(getattr(workspace, "root_path", "") or "") if workspace else ""
    if not root:
        raise RenditionError(f"workspace root is unavailable: {workspace_id}")
    return Path(root).expanduser().resolve(strict=False)


def _source_path(
    workspace_root: Path,
    version: ArtifactVersion,
    temporary_root: Path,
    name: str,
) -> Path:
    if version.sha256:
        from clio_agent.gact.artifacts.cas import CASStore

        candidate = CASStore(workspace_root).blob_path(version.sha256)
        if os.path.isfile(win_extended_path(candidate)):
            if sha256_file(candidate) != version.sha256:
                raise RenditionError("artifact bytes failed their immutable hash check")
            target = temporary_root / Path(name).name
            shutil.copyfile(win_extended_path(candidate), win_extended_path(target))
            return target
    if version.path:
        candidate = Path(version.path)
        if os.path.isfile(win_extended_path(candidate)):
            target = temporary_root / Path(name).name
            shutil.copyfile(win_extended_path(candidate), win_extended_path(target))
            if version.sha256 and sha256_file(target) != version.sha256:
                raise RenditionError("artifact bytes failed their immutable hash check")
            return target
    raise RenditionError("artifact bytes are unavailable")


def _find_executable(*names: str) -> str | None:
    for name in names:
        found = find_native(name)
        if found:
            return found
    return None


def _run(command: list[str], *, cwd: Path, office: bool = False) -> None:
    try:
        run_confined(
            command,
            cwd=cwd,
            workspace_root=_RENDER_WORKSPACE.get(),
            office=office,
        )
    except (DocumentError, SandboxCompositionError) as exc:
        raise RenditionError(str(exc)) from exc


def _convert_to_pdf(source: Path, output_dir: Path) -> ConvertedPdf:
    suffix = source.suffix.lower()
    if suffix == ".pdf":
        return ConvertedPdf(source, "identity")
    if suffix in {".tex", ".ltx"}:
        # LaTeX renders through the one project build (latex.rendition), never here.
        raise RenditionError("LaTeX sources render through the project build")
    if suffix in {".md", ".markdown", ".html", ".htm"}:
        pandoc = _find_executable("pandoc")
        if pandoc is not None:
            output = output_dir / f"{source.stem}.pdf"
            command = [pandoc, str(source), "--output", str(output)]
            typst = _find_executable("typst")
            if typst is not None:
                typst_font = os.environ.get("CLIO_DOCUMENT_TYPST_FONT", "").strip()
                if not typst_font:
                    typst_font = "Arial" if os.name == "nt" else "DejaVu Serif"
                command.extend(["--pdf-engine", typst, "--variable", f"mainfont={typst_font}"])
            _run(command, cwd=source.parent)
            if not output.is_file():
                raise RenditionError("pandoc completed without producing a PDF")
            return ConvertedPdf(output, "pandoc+typst" if typst is not None else "pandoc")
    from clio_agent.runtime.document_office import (
        office_profile_templates,
        office_runtime_root,
        prepare_office_runtime,
    )
    from clio_agent.runtime.document_stack.office import executable as office_executable
    from clio_agent.runtime.document_stack.process import find_native
    from clio_agent.runtime.managed_packages_bg import prepare
    from clio_agent.runtime.package_preparation import (
        PREPARING_ACTION,
        PREPARING_ACTION_KEY,
        REPAIR_ACTION,
        REPAIR_ACTION_KEY,
        preparing_result,
        repair_technical,
        starting_result,
    )

    def office_unavailable(exc: DocumentError) -> RenditionUnavailableError:
        return RenditionUnavailableError(
            "This document can't be previewed right now: the Office renderer could not be set up.",
            next_action=REPAIR_ACTION,
            next_action_key=REPAIR_ACTION_KEY,
            technical=repair_technical(str(exc)),
        )

    preparing_step = {"next_action": PREPARING_ACTION, "next_action_key": PREPARING_ACTION_KEY}
    if (busy := preparing_result()) is not None:
        raise RenditionPreparingError(busy["message"], progress={**busy, **preparing_step})
    managed_root = office_runtime_root()
    try:
        # A bad CLIO_DOCUMENT_SOFFICE override raises here, before setup runs.
        office_missing = office_executable(managed_root) is None and find_native("soffice") is None
    except DocumentError as exc:
        raise office_unavailable(exc) from exc
    if office_missing:
        # Office is not yet installed; start non-blocking background preparation instead of
        # making the document request sit silently through a 60 s download and seed.
        running = prepare()
        concurrent.futures.wait([running], timeout=2.0)
        if not running.done():
            busy = preparing_result() or starting_result()
            raise RenditionPreparingError(busy["message"], progress={**busy, **preparing_step})
    try:
        soffice = prepare_office_runtime()
    except DocumentError as exc:
        raise office_unavailable(exc) from exc
    try:
        pdf = office_convert(
            source,
            output_dir,
            "pdf",
            execute=lambda command, cwd: _run(command, cwd=cwd, office=True),
            executable_path=soffice,
            workspace=_RENDER_WORKSPACE.get(),
            profile_templates=office_profile_templates(),
        )
        return ConvertedPdf(pdf, "libreoffice")
    except DocumentError as exc:
        raise RenditionError(str(exc)) from exc


def find_pdf_rendition(
    app: "FastAPI", record: ArtifactRecord, version: ArtifactVersion
) -> RenditionResult | None:
    """Find a retained PDF bound to this exact source version and checksum."""
    registry = get_registry(app)
    workspace_root = _workspace_root(app, record.workspace_id)
    designation = "document-rendition"
    name = f"{record.name}.v{version.version}.pdf"
    if is_latex(record.name) and version.path:
        # A LaTeX source's PDF is its paper: one record for the project, a version per build.
        designation = PAPER_DESIGNATION
        name = paper_name(workspace_root, Path(version.path))
    candidate = registry.get(record.workspace_id, name)
    if candidate is None:
        return None
    from clio_agent.gact.artifacts.cas import CASStore

    for derived in reversed(candidate.versions):
        producer = derived.producer
        if (
            producer.get("designation") != designation
            or producer.get("source_artifact_id") != version.artifact_id
            or producer.get("source_sha256") != version.sha256
            or not sources_current(version, producer)
        ):
            continue
        retained = CASStore(workspace_root).blob_path(derived.sha256) if derived.sha256 else None
        if retained is None or not os.path.isfile(win_extended_path(retained)):
            retained = Path(derived.path) if derived.path else None
        if (
            retained is not None
            and os.path.isfile(win_extended_path(retained))
            and derived.sha256
            and sha256_file(retained) == derived.sha256
        ):
            return RenditionResult(candidate, derived, str(producer.get("converter", "")))
    return None


def render_pdf(
    app: "FastAPI",
    session_id: str,
    record: ArtifactRecord,
    version: ArtifactVersion,
) -> RenditionResult:
    """Render an immutable source version to a derived immutable PDF artifact."""
    try:
        return _render_pdf(app, session_id, record, version)
    except (OSError, DocumentError) as exc:
        raise RenditionError(str(exc)) from exc


def missing_characters(record: Mapping[str, Any]) -> tuple[str, ...]:
    """The characters no font has, of a render's manifest or a rendition's producer.

    One made before they were kept has none, as has one whose converter does not report them.
    """
    kept = record.get(MISSING_CHARACTERS)
    return tuple(str(character) for character in kept) if isinstance(kept, list) else ()


def _prepared_pdf(workspace_root: Path, version: ArtifactVersion) -> PreparedPdf | None:
    """Reuse a successful agent render only when both immutable checksums still match."""
    if not version.sha256:
        return None
    return find_prepared_pdf(workspace_root, version.sha256)


def find_prepared_pdf(workspace_root: Path, source_sha256: str) -> PreparedPdf | None:
    """The newest complete render of ``source_sha256`` in the workspace's prepared output.

    Agent document renders and workspace file previews both write here; a match needs both
    immutable checksums to hold, so a changed source or a damaged PDF is never served.
    """
    if not source_sha256:
        return None
    output = (scratch_root(workspace_root, create=False) / "output").resolve()
    if not output.is_relative_to(workspace_root):
        raise RenditionError("Prepared document output escapes the active workspace")
    # Only the helper's immediate run manifests are considered, never a recursive
    # workspace search or an arbitrary same-name PDF beside the editable source.
    candidates: list[tuple[float, Path]] = []
    for candidate in output.glob("*/manifest.json"):
        try:
            candidates.append((candidate.stat().st_mtime, candidate))
        except OSError:
            continue
    for _mtime, candidate in sorted(candidates, reverse=True):
        try:
            manifest_path = candidate.resolve(strict=True)
            if not manifest_path.is_relative_to(output) or manifest_path.stat().st_size > 1_048_576:
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (
                not isinstance(manifest, dict)
                or manifest.get("action") != "render"
                or manifest.get("status") != "complete"
                or manifest.get("source_sha256") != source_sha256
                or not isinstance(manifest.get("pdf"), str)
                or not manifest.get("pdf_sha256")
            ):
                continue
            pdf = Path(manifest["pdf"]).resolve(strict=True)
            if (
                not pdf.is_relative_to(manifest_path.parent)
                or pdf.suffix.lower() != ".pdf"
                or not pdf.is_file()
                or sha256_file(pdf) != manifest["pdf_sha256"]
            ):
                continue
            converter = str(manifest.get("converter") or "libreoffice (prepared document)")
            return PreparedPdf(
                pdf,
                manifest["pdf_sha256"],
                converter,
                manifest_path,
                missing_characters(manifest),
            )
        except (OSError, ValueError, TypeError) as exc:
            _LOGGER.debug("Ignoring unavailable prepared PDF manifest %s: %s", candidate, exc)
    return None


def convert_staged(
    workspace_root: Path,
    stage: Callable[[Path], Path],
    publish: Callable[[Path, ConvertedPdf], _T],
) -> _T:
    """Convert one staged source to PDF in a disposable workspace-local run.

    ``stage`` copies the immutable source bytes into the run directory and returns that
    copy; ``publish(source, converted)`` keeps the result before the run is
    removed. The converter runs confined to ``workspace_root``.
    """
    # Each conversion owns a disposable run under workspace-local .tmp.
    with tempfile.TemporaryDirectory(prefix="render-", dir=scratch_root(workspace_root)) as raw:
        temporary_root = Path(raw)
        # The host stages immutable bytes, then a different Windows sandbox user
        # runs the converter. Python's private temporary ACL would exclude it.
        inherit_parent_access(temporary_root)
        source = stage(temporary_root)
        token = _RENDER_WORKSPACE.set(workspace_root)
        try:
            try:
                converted = _convert_to_pdf(source, temporary_root)
            except (DocumentError, OSError) as exc:
                raise RenditionError(str(exc)) from exc
        finally:
            _RENDER_WORKSPACE.reset(token)
        return publish(source, converted)


def _render_pdf(
    app: "FastAPI", session_id: str, record: ArtifactRecord, version: ArtifactVersion
) -> RenditionResult:
    workspace_root = _workspace_root(app, record.workspace_id)
    rendition_root = (
        workspace_root / "artifacts" / "document-previews" / version.artifact_id
    ).resolve()
    if not rendition_root.is_relative_to(workspace_root):
        raise RenditionError("PDF preview output escapes the active workspace")
    rendition_root.mkdir(parents=True, exist_ok=True)
    mark_machinery_ignored(rendition_root.parent)
    target = rendition_root / f"{Path(record.name).stem}.pdf"
    if not target.resolve().is_relative_to(workspace_root):
        raise RenditionError("PDF preview output escapes the active workspace")
    existing = find_pdf_rendition(app, record, version)
    if existing is not None:
        retained_hash = existing.version.sha256 or ""
        if not retained_hash:
            raise RenditionError("Retained PDF preview has no immutable checksum")
        if not os.path.isfile(win_extended_path(target)) or sha256_file(target) != retained_hash:
            from clio_agent.gact.artifacts.cas import CASStore

            retained = CASStore(workspace_root).blob_path(retained_hash)
            if not os.path.isfile(win_extended_path(retained)):
                retained = Path(existing.version.path)
            _copy_preview(retained, target, retained_hash)
        return RenditionResult(
            existing.record, existing.version, existing.converter, workspace_path=target
        )
    prepared = None if is_latex(record.name) else _prepared_pdf(workspace_root, version)
    if is_latex(record.name):
        token = _RENDER_WORKSPACE.set(workspace_root)
        try:
            converter, latex_producer = build_rendition(
                version, workspace_root=workspace_root, target=target
            )
        except LatexRenditionError as exc:
            raise RenditionError(str(exc)) from exc
        finally:
            _RENDER_WORKSPACE.reset(token)
        try:
            paper, minted = mint_paper(
                app,
                session_id,
                entry_record=record,
                entry_version=version,
                workspace_root=workspace_root,
                target=target,
                converter=converter,
                build=latex_producer,
            )
        except RuntimeError as exc:
            raise RenditionError(str(exc)) from exc
        return RenditionResult(
            record=paper, version=minted.version, converter=converter, workspace_path=target
        )
    if prepared is not None:
        _copy_preview(prepared.pdf, target, prepared.pdf_sha256)
        converter, missing = prepared.converter, prepared.missing_characters
    else:

        def stage(temporary_root: Path) -> Path:
            return _source_path(workspace_root, version, temporary_root, record.name)

        def publish(source: Path, converted: ConvertedPdf) -> ConvertedPdf:
            if version.sha256 and sha256_file(source) != version.sha256:
                raise RenditionError("source changed during PDF conversion")
            _copy_preview(converted.pdf, target)
            return converted

        converted = convert_staged(workspace_root, stage, publish)
        converter, missing = converted.converter, converted.missing_characters
    ingested = ingest_identity(target, workspace_root=workspace_root)
    output_name = f"{record.name}.v{version.version}.pdf"
    call_id = f"document-rendition:{version.artifact_id}:{ingested.evidence.sha256}"
    outcome = mint_artifact_outcome(
        app,
        session_id,
        name=output_name,
        workspace_id=record.workspace_id,
        evidence=ingested.evidence,
        kind=ArtifactKind.REPORT,
        mechanism=Mechanism.HARNESS,
        producer={
            "designation": "document-rendition",
            "call_id": call_id,
            "source_artifact_id": version.artifact_id,
            "source_sha256": version.sha256,
            "converter": converter,
            MISSING_CHARACTERS: list(missing),
        },
        custody=ingested.custody,
        path=str(target),
        annotation=f"PDF rendition of {record.name} v{version.version}",
        turn_id=f"document-rendition:{version.artifact_id}",
        not_ingested_size=ingested.not_ingested_size,
    )
    if outcome is None:
        raise RenditionError("artifact mint returned no outcome")
    rendered_record = app.state.artifact_registry.get(record.workspace_id, output_name)
    if rendered_record is None:
        raise RenditionError("rendered artifact record was not indexed")
    from clio_agent.gact.artifacts.transform_types import EdgeEvidence, EdgeRole, ProvEdge
    from clio_agent.gact.artifacts.transforms import record_transform

    record_transform(
        app,
        session_id,
        tool_name="Render PDF preview",
        args={"source_artifact_id": version.artifact_id, "converter": converter},
        call_id=call_id,
        ok=True,
        result=None,
        minted=[outcome.version],
        workspace_id=record.workspace_id,
        turn_id=f"document-rendition:{version.artifact_id}",
        used_edges=[
            ProvEdge(
                role=EdgeRole.USED,
                evidence=EdgeEvidence.HASH_PAIR if version.sha256 else EdgeEvidence.SCHEMA_ARG,
                artifact_id=version.artifact_id,
                sha256=version.sha256,
                name=record.name,
                version=version.version,
                path=version.path,
            )
        ],
    )
    return RenditionResult(
        record=rendered_record,
        version=outcome.version,
        converter=converter,
        workspace_path=target,
    )


def _copy_preview(source: Path, target: Path, expected_sha256: str = "") -> None:
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(win_extended_path(source), win_extended_path(temporary))
        if expected_sha256 and sha256_file(temporary) != expected_sha256:
            raise RenditionError("retained preview changed while restoring its workspace copy")
        os.replace(win_extended_path(temporary), win_extended_path(target))
    except OSError as exc:
        raise RenditionError(f"Could not save the workspace PDF preview: {exc}") from exc
    finally:
        Path(win_extended_path(temporary)).unlink(missing_ok=True)


__all__ = [
    "MISSING_CHARACTERS",
    "ConvertedPdf",
    "PreparedPdf",
    "RenditionError",
    "RenditionPreparingError",
    "RenditionResult",
    "RenditionUnavailableError",
    "convert_staged",
    "find_prepared_pdf",
    "missing_characters",
    "render_pdf",
]
