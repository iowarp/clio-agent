"""Deterministic, local document-to-PDF rendition pipeline."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import shutil
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from clio.runtime import Runtime
from clio_agent.gact.artifacts.cas import ingest_identity, sha256_file
from clio_agent.gact.artifacts.minting import mint_artifact_outcome
from clio_agent.gact.artifacts.records import (
    ArtifactKind,
    ArtifactRecord,
    ArtifactVersion,
    Mechanism,
)
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.gact.documents import browser_pdf
from clio_agent.gact.documents.html_render import HtmlRenderError
from clio_agent.gact.documents.latex.paper_artifact import DESIGNATION as PAPER_DESIGNATION
from clio_agent.gact.documents.latex.paper_artifact import mint_paper, paper_name
from clio_agent.gact.documents.latex.rendition import (
    LatexRenditionError,
    build_rendition,
    is_latex,
    sources_current,
)
from clio_agent.gact.documents.print_reads import READ_FILES, ReadFile, unchanged
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import document_helper
from clio_agent.runtime.document_fonts import families_for, missing_scripts
from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
    DocumentHelperResult,
    Omission,
)
from clio_agent.runtime.document_stack.process import (
    DocumentError,
    inherit_parent_access,
    mark_machinery_ignored,
    scratch_root,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

#: Where a render's manifest and a rendition's producer keep the characters no font has.
MISSING_CHARACTERS = "missing_characters"
#: Their scripts, as a person is told of them: ``script``, ``characters`` and ``font``.
MISSING_SCRIPTS = "missing_scripts"
#: The installed fonts of those scripts that lack the characters all the same. A font that is not
#: among them came later, so a new PDF can have what this one does not.
FONTS_TRIED = "fonts_tried"
#: In an answer: whether such a font is on this computer now.
CAN_RENDER_AGAIN = "can_render_again"
#: Where they keep what else of the document is not in its PDF.
OMITTED = "omitted"

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")


class RenditionError(RuntimeError):
    """A typed document rendition failure.

    ``reason`` is why there is no PDF: a :class:`DocumentHelperReason` when the documents helper
    gave it, a reason of the browser's for a Markdown or HTML file, else ``rendition_failed``.
    """

    def __init__(self, message: str, *, reason: str = "rendition_failed") -> None:
        super().__init__(message)
        self.reason = reason


class RenditionUnavailableError(RenditionError):
    """What converts the document is not on this computer, or is being prepared.

    ``reason`` is the typed cause: ``managed_packages_preparing`` while the documents helper is
    prepared and ``browser_runtime_preparing`` while the browser is, otherwise why it is not
    there. ``next_action`` is the plain step for the viewer, ``next_action_key`` its stable
    message key; ``technical`` holds the raw cause and the terminal repair, for the details a
    viewer folds away.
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
        super().__init__(message, reason=reason)
        self.next_action = next_action
        self.next_action_key = next_action_key
        self.technical = technical


@dataclass(frozen=True)
class ConvertedPdf:
    """What a converter made of one staged source.

    ``missing_characters`` are the characters no font of the computer or of CLIO has. The PDF
    shows a question mark for each, so whoever shows the PDF has to say which they are.
    ``omitted`` is what else the document has and the PDF does not. ``read`` are the files it read
    beside the document: ``None`` for a format that has all of itself in its file.
    """

    pdf: Path
    converter: str
    missing_characters: tuple[str, ...] = ()
    omitted: tuple[Omission, ...] = ()
    read: tuple[ReadFile, ...] | None = None

    @classmethod
    def by_helper(cls, result: DocumentHelperResult) -> ConvertedPdf:
        """The PDF of a run of the documents helper."""
        return cls(result.output, result.converter, result.missing_characters, result.omitted)

    def facts(self) -> dict[str, Any]:
        """What the PDF does not show and what it was made of, as a manifest and a producer keep it."""
        return {
            MISSING_CHARACTERS: list(self.missing_characters),
            FONTS_TRIED: list(families_for(self.missing_characters)),
            OMITTED: [entry.to_json() for entry in self.omitted],
            **({} if self.read is None else {READ_FILES: [one.to_json() for one in self.read]}),
        }


@dataclass(frozen=True)
class PreparedPdf:
    """A complete render manifest whose PDF still matches its recorded checksum.

    ``facts`` is what the manifest keeps of it, as :meth:`ConvertedPdf.facts` has it;
    :func:`lacks_of` makes an answer of that.
    """

    pdf: Path
    pdf_sha256: str
    converter: str
    manifest: Path
    facts: Mapping[str, Any]


class RenditionPreparingError(RenditionUnavailableError):
    """What converts the document is being prepared: ``runtime`` is ready in a while."""

    def __init__(self, message: str, *, progress: dict[str, Any], runtime: Runtime) -> None:
        super().__init__(
            message, reason=str(progress.get("reason") or "managed_packages_preparing")
        )
        self.progress = progress
        self.runtime = runtime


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


def copy_with_time(source: Path, target: Path) -> None:
    """Copy a file and the time it was changed, which is the time in its PDF."""
    shutil.copyfile(win_extended_path(source), win_extended_path(target))
    changed = os.stat(win_extended_path(source))
    os.utime(win_extended_path(target), ns=(changed.st_atime_ns, changed.st_mtime_ns))


def source_copy(
    workspace_root: Path,
    version: ArtifactVersion,
    temporary_root: Path,
    name: str,
) -> Path:
    """Copy the version's own bytes into ``temporary_root``, under the file's name."""
    if version.sha256:
        from clio_agent.gact.artifacts.cas import CASStore

        candidate = CASStore(workspace_root).blob_path(version.sha256)
        if os.path.isfile(win_extended_path(candidate)):
            if sha256_file(candidate) != version.sha256:
                raise RenditionError("artifact bytes failed their immutable hash check")
            target = temporary_root / Path(name).name
            copy_with_time(candidate, target)
            return target
    if version.path:
        candidate = Path(version.path)
        if os.path.isfile(win_extended_path(candidate)):
            target = temporary_root / Path(name).name
            copy_with_time(candidate, target)
            if version.sha256 and sha256_file(target) != version.sha256:
                raise RenditionError("artifact bytes failed their immutable hash check")
            return target
    raise RenditionError("artifact bytes are unavailable")


def _require(runtime: Runtime, ready: Callable[[], bool]) -> None:
    """Return when ``runtime`` can be used, preparing it when it cannot.

    A request is not held through a download: it is answered with how far the preparation is,
    and asked again.

    Raises:
        RenditionPreparingError: It is being prepared.
        RenditionUnavailableError: It could not be prepared.
    """
    from clio_agent.runtime import managed_runtimes  # noqa: PLC0415
    from clio_agent.runtime.package_preparation import (  # noqa: PLC0415
        PREPARING_ACTION,
        PREPARING_ACTION_KEY,
        REPAIR_ACTION,
        REPAIR_ACTION_KEY,
        repair_technical,
    )

    if ready():
        return
    managed = managed_runtimes.RUNTIMES[runtime]
    running = managed.prepare()
    concurrent.futures.wait([running], timeout=2.0)
    if running.done():
        outcome = running.result()
        if ready():
            return
        raise RenditionUnavailableError(
            "This document can't be previewed right now: its converter could not be set up.",
            reason=str(outcome["reason"]),
            next_action=REPAIR_ACTION,
            next_action_key=REPAIR_ACTION_KEY,
            technical=repair_technical(str(outcome.get("message") or outcome["reason"])),
        )
    busy = managed.preparing()
    raise RenditionPreparingError(
        busy["message"],
        progress={
            "phase": busy["progress_text"],
            **busy,
            "next_action": PREPARING_ACTION,
            "next_action_key": PREPARING_ACTION_KEY,
        },
        runtime=runtime,
    )


def _convert_to_pdf(
    source: Path,
    output_dir: Path,
    *,
    original: Path | None = None,
    workspace: Path | None = None,
    then: Callable[[Any], Awaitable[None]] | None = None,
) -> ConvertedPdf:
    """Convert a staged copy of ``original``, whose links lead to files of ``workspace``.

    ``then`` is given the browser's page of a Markdown or HTML file after it is printed.
    """
    suffix = source.suffix.lower()
    if suffix == ".pdf":
        return ConvertedPdf(source, "identity")
    if suffix in {".tex", ".ltx"}:
        # LaTeX renders through the one project build (latex.rendition), never here.
        raise RenditionError("LaTeX sources render through the project build")
    if suffix in browser_pdf.SUFFIXES:
        return _print_to_pdf(source, output_dir, original, workspace, then)
    try:
        _require(Runtime.documents, document_helper.ready)
        # The staged source is in ``output_dir``: the helper writes in a folder of its own.
        run = document_helper.convert(source, output_dir / "converted")
    except DocumentHelperError as exc:
        if exc.reason is DocumentHelperReason.HELPER_MISSING:
            raise RenditionUnavailableError(str(exc), reason=exc.reason.value) from exc
        raise RenditionError(str(exc), reason=exc.reason.value) from exc
    return ConvertedPdf.by_helper(run.result)


def _print_to_pdf(
    source: Path,
    output_dir: Path,
    original: Path | None,
    workspace: Path | None,
    then: Callable[[Any], Awaitable[None]] | None,
) -> ConvertedPdf:
    from clio_agent.gact.browser import install  # noqa: PLC0415
    from clio_agent.gact.browser.settings import BrowserError  # noqa: PLC0415

    pdf = output_dir / f"{source.stem}.pdf"
    try:
        _require(Runtime.chromium, install.ready)
        printed = browser_pdf.print_pdf(
            source, pdf, original=original, workspace=workspace, then=then
        )
    except BrowserError as exc:
        raise RenditionUnavailableError(exc.message, reason=exc.reason) from exc
    except HtmlRenderError as exc:
        raise RenditionError(str(exc), reason=exc.code) from exc
    return ConvertedPdf(
        pdf, browser_pdf.converter_of(source.name), omitted=printed.omitted, read=printed.read
    )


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
            or (browser_pdf.names_files(record.name) and not unchanged(producer))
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
    *,
    renewed: PreparedPdf | None = None,
) -> RenditionResult:
    """Render an immutable source version to a derived immutable PDF artifact.

    ``renewed`` is a PDF made again of the same bytes: it becomes the newest version of the
    rendition, where a kept one is otherwise used again.
    """
    try:
        return _render_pdf(app, session_id, record, version, renewed)
    except (OSError, DocumentError) as exc:
        raise RenditionError(str(exc)) from exc


def lacks_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """What the PDF of a render's manifest or a rendition's producer does not show.

    One made before this was kept lacks nothing that is known.
    """
    kept = kept_lacks(record)
    lacks: dict[str, Any] = {key: kept[key] for key in (MISSING_CHARACTERS, OMITTED)}
    # Worked out from the characters, so that a PDF made before has it too.
    lacks[MISSING_SCRIPTS] = [asdict(found) for found in missing_scripts(lacks[MISSING_CHARACTERS])]
    lacks[CAN_RENDER_AGAIN] = can_render_again(record)
    return lacks


def kept_lacks(record: Mapping[str, Any]) -> dict[str, list[Any]]:
    """What a render's manifest or a rendition's producer keeps of what its PDF lacks."""
    values = {key: record.get(key) for key in (MISSING_CHARACTERS, FONTS_TRIED, OMITTED)}
    return {key: list(value) if isinstance(value, list) else [] for key, value in values.items()}


def _reads(record: Mapping[str, Any]) -> dict[str, Any]:
    return {READ_FILES: record[READ_FILES]} if READ_FILES in record else {}


def unseen_characters(record: Mapping[str, Any]) -> str:
    """The characters the PDF shows a question mark for, as one string."""
    return "".join(str(character) for character in kept_lacks(record)[MISSING_CHARACTERS])


def can_render_again(record: Mapping[str, Any]) -> bool:
    """Whether this computer has got a font since for a script the kept PDF lacks."""
    kept = kept_lacks(record)
    return bool(set(families_for(kept[MISSING_CHARACTERS])) - set(kept[FONTS_TRIED]))


def _prepared_pdf(workspace_root: Path, version: ArtifactVersion) -> PreparedPdf | None:
    """Reuse a successful agent render only when both immutable checksums still match."""
    if not version.sha256:
        return None
    return find_prepared_pdf(
        workspace_root, version.sha256, source=Path(version.path) if version.path else None
    )


def _still_so(manifest: Mapping[str, Any], source: Path | None) -> bool:
    """Whether the kept PDF shows what a new one of ``source`` would.

    The same Markdown or HTML in another folder has other files beside it.
    """
    kept = str(manifest.get("source") or "")
    if not browser_pdf.names_files(kept or str(source or "")):
        return True
    return source is not None and Path(kept) == source and unchanged(manifest)


def find_prepared_pdf(
    workspace_root: Path, source_sha256: str, *, source: Path | None = None, pdf_sha256: str = ""
) -> PreparedPdf | None:
    """The newest complete render of ``source_sha256`` in the workspace's prepared output.

    Agent document renders and workspace file previews both write here; a match needs both
    immutable checksums to hold, so a changed source or a damaged PDF is never served. Nor is one
    whose files beside it have changed, unless it is asked for by itself.

    Args:
        workspace_root: Whose output is looked through.
        source_sha256: The bytes of the document.
        source: Where it lies.
        pdf_sha256: This one PDF of it, as an answer named it.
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
                or manifest.get("cell_range")  # a part of a sheet, not the document
                or not isinstance(manifest.get("pdf"), str)
                or not manifest.get("pdf_sha256")
                or not (
                    manifest["pdf_sha256"] == pdf_sha256
                    if pdf_sha256
                    else _still_so(manifest, source)
                )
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
            return PreparedPdf(
                pdf,
                manifest["pdf_sha256"],
                str(manifest.get("converter") or "prepared document"),
                manifest_path,
                {**kept_lacks(manifest), **_reads(manifest)},
            )
        except (OSError, ValueError, TypeError) as exc:
            _LOGGER.debug("Ignoring unavailable prepared PDF manifest %s: %s", candidate, exc)
    return None


def convert_staged(
    workspace_root: Path,
    stage: Callable[[Path], Path],
    publish: Callable[[Path, ConvertedPdf], _T],
    *,
    original: Path | None = None,
    workspace: Path | None = None,
) -> _T:
    """Convert one staged source to PDF in a disposable workspace-local run.

    ``stage`` copies the immutable source bytes into the run directory and returns that
    copy; ``publish(source, converted)`` keeps the result before the run is
    removed. ``original`` is where the source lies, in ``workspace`` when that is not
    ``workspace_root``: a Markdown or HTML file names its pictures from there.
    """
    # Each conversion owns a disposable run under workspace-local .tmp.
    with tempfile.TemporaryDirectory(prefix="render-", dir=scratch_root(workspace_root)) as raw:
        temporary_root = Path(raw)
        # The host stages immutable bytes, then a different Windows sandbox user
        # runs the converter. Python's private temporary ACL would exclude it.
        inherit_parent_access(temporary_root)
        source = stage(temporary_root)
        try:
            converted = _convert_to_pdf(
                source, temporary_root, original=original, workspace=workspace or workspace_root
            )
        except (DocumentError, OSError) as exc:
            raise RenditionError(str(exc)) from exc
        return publish(source, converted)


def _render_pdf(
    app: "FastAPI",
    session_id: str,
    record: ArtifactRecord,
    version: ArtifactVersion,
    renewed: PreparedPdf | None,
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
    existing = None if renewed else find_pdf_rendition(app, record, version)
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
    prepared = None if is_latex(record.name) else renewed or _prepared_pdf(workspace_root, version)
    if is_latex(record.name):
        try:
            converter, latex_producer = build_rendition(
                version, workspace_root=workspace_root, target=target
            )
        except LatexRenditionError as exc:
            raise RenditionError(str(exc)) from exc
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
        converter, facts = prepared.converter, dict(prepared.facts)
    else:

        def stage(temporary_root: Path) -> Path:
            return source_copy(workspace_root, version, temporary_root, record.name)

        def publish(source: Path, converted: ConvertedPdf) -> ConvertedPdf:
            if version.sha256 and sha256_file(source) != version.sha256:
                raise RenditionError("source changed during PDF conversion")
            _copy_preview(converted.pdf, target)
            return converted

        converted = convert_staged(
            workspace_root,
            stage,
            publish,
            original=Path(version.path) if version.path else None,
        )
        converter, facts = converted.converter, converted.facts()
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
            **facts,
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
    "CAN_RENDER_AGAIN",
    "FONTS_TRIED",
    "MISSING_CHARACTERS",
    "OMITTED",
    "ConvertedPdf",
    "PreparedPdf",
    "RenditionError",
    "RenditionPreparingError",
    "RenditionResult",
    "RenditionUnavailableError",
    "can_render_again",
    "convert_staged",
    "copy_with_time",
    "find_prepared_pdf",
    "kept_lacks",
    "lacks_of",
    "render_pdf",
    "source_copy",
    "unseen_characters",
]
